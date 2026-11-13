"""Acceptance tests: multi-region topology, telemetry tags, placement,
config bundle refresh tracking and extensions."""

import pytest

from conftest import errors_of, has_error


def doc(name, spec_lines="", tags=None):
    meta = f"metadata:\n  name: {name}\n"
    if tags is not None:
        if tags:
            meta += "  tags:\n" + "".join(f"    {k}: '{v}'\n" for k, v in tags.items())
        else:
            meta += "  tags: {}\n"
    if spec_lines:
        return meta + f"spec:\n{spec_lines}"
    return meta


def update(cli, text):
    return cli.json("mesh", "update", "-f", str(cli.write(text)))


def describe(cli, name):
    return cli.json("mesh", "describe", name)


def ok(out):
    assert isinstance(out, dict) and "errors" not in out, out
    return out


def cond_map(out):
    conds = out["status"]["conditions"]
    types = [c["type"] for c in conds]
    assert types == sorted(types), types
    assert len(types) == len(set(types)), types
    return {c["type"]: c for c in conds}


def regions(local_extra="", expose="Internal", name="us-east", remotes=None):
    s = ("  regions:\n"
         "    local:\n"
         f"      name: {name}\n"
         "      expose:\n"
         f"        type: {expose}\n")
    s += local_extra
    if remotes is not None:
        s += remotes
    return s


KS = ("          secretRef: {p}-secret\n"
      "          alias: {p}-alias\n"
      "          filename: {p}.p12\n")


def keystore(store, prefix):
    return f"        {store}:\n" + KS.format(p=prefix)


DEFAULT_DISCOVERY = {
    "type": "relay",
    "heartbeat": {"enabled": True, "interval": 10000, "timeout": 30000},
}


# ---------------------------------------------------------------- always-present additions

def test_placement_defaults_present(cli):
    out = ok(cli.create(doc("p1")))
    assert out["spec"]["placement"] == {"affinity": {"type": "preferred", "scope": "node"}}
    assert describe(cli, "p1")["spec"]["placement"] == out["spec"]["placement"]


def test_telemetry_probe_default_present(cli):
    out = ok(cli.create(doc("t1")))
    assert out["status"]["telemetryProbe"] == {"enabled": True}
    assert describe(cli, "t1")["status"]["telemetryProbe"] == {"enabled": True}


def test_single_region_has_no_region_conditions(cli):
    out = ok(cli.create(doc("sr")))
    cm = cond_map(out)
    assert "DiscoveryRelayReady" not in cm
    assert "RegionViewFormed" not in cm
    assert "regions" not in out["spec"]


def test_describe_equals_create_with_new_fields(cli):
    created = ok(cli.create(doc("eq", regions() + "  extensions:\n    - url: http://x/a.jar\n",
                                tags={"env": "prod"})))
    assert describe(cli, "eq") == created


# ---------------------------------------------------------------- tags

def test_tags_persisted(cli):
    tags = {"env": "prod", "team": "core", "mesh.io/other": "x"}
    out = ok(cli.create(doc("tg", tags=tags)))
    assert out["metadata"]["tags"] == tags
    assert describe(cli, "tg")["metadata"]["tags"] == tags


# ---------------------------------------------------------------- telemetry

def test_telemetry_labels(cli):
    out = ok(cli.create(doc("tl", tags={"mesh.io/targetLabels": "region,env"})))
    assert out["status"]["telemetryProbe"] == {
        "enabled": True, "labels": {"targetLabels": ["region", "env"]}}


def test_telemetry_all_label_categories_order_preserved(cli):
    tags = {
        "mesh.io/telemetry": "true",
        "mesh.io/targetLabels": "zeta,alpha",
        "mesh.io/probeTargetLabels": "b,a,c",
        "mesh.io/instanceLabels": "pod",
    }
    out = ok(cli.create(doc("tla", tags=tags)))
    assert out["status"]["telemetryProbe"] == {
        "enabled": True,
        "labels": {
            "targetLabels": ["zeta", "alpha"],
            "probeTargetLabels": ["b", "a", "c"],
            "instanceLabels": ["pod"],
        },
    }
    assert describe(cli, "tla")["status"]["telemetryProbe"] == out["status"]["telemetryProbe"]


def test_telemetry_explicit_true_without_labels(cli):
    out = ok(cli.create(doc("tt", tags={"mesh.io/telemetry": "true"})))
    assert out["status"]["telemetryProbe"] == {"enabled": True}


def test_telemetry_disabled_hides_labels(cli):
    tags = {"mesh.io/telemetry": "false", "mesh.io/targetLabels": "region,env",
            "mesh.io/instanceLabels": "pod"}
    out = ok(cli.create(doc("td", tags=tags)))
    assert out["status"]["telemetryProbe"] == {"enabled": False}
    assert describe(cli, "td")["status"]["telemetryProbe"] == {"enabled": False}


def test_telemetry_unrelated_tags_ignored(cli):
    out = ok(cli.create(doc("tu", tags={"env": "prod"})))
    assert out["status"]["telemetryProbe"] == {"enabled": True}


def test_telemetry_disabled_via_update(cli):
    ok(cli.create(doc("tup")))
    out = ok(update(cli, doc("tup", tags={"mesh.io/telemetry": "false"})))
    assert out["status"]["telemetryProbe"] == {"enabled": False}
    assert describe(cli, "tup")["status"]["telemetryProbe"] == {"enabled": False}


# ---------------------------------------------------------------- regions: basics

def test_regions_minimal_defaults(cli):
    out = ok(cli.create(doc("r1", regions())))
    local = out["spec"]["regions"]["local"]
    assert local["name"] == "us-east"
    assert local["expose"]["type"] == "Internal"
    assert local["discovery"] == DEFAULT_DISCOVERY
    assert "maxRelayNodes" not in local
    assert "encryption" not in local
    assert describe(cli, "r1")["spec"]["regions"] == out["spec"]["regions"]


def test_region_conditions_added(cli):
    out = ok(cli.create(doc("rc", regions())))
    cm = cond_map(out)
    assert cm["DiscoveryRelayReady"] == {"type": "DiscoveryRelayReady", "status": "False",
                                         "message": ""}
    assert cm["RegionViewFormed"] == {"type": "RegionViewFormed", "status": "False",
                                      "message": ""}
    assert cm["Healthy"]["status"] == "True"
    assert out["status"]["stable"] is True
    d = describe(cli, "rc")
    assert cond_map(d) == cm
    assert d["status"]["stable"] is True


@pytest.mark.parametrize("expose", ["Internal", "DirectPort", "Balancer"])
def test_expose_types_accepted(cli, expose):
    out = ok(cli.create(doc("ex", regions(expose=expose))))
    assert out["spec"]["regions"]["local"]["expose"]["type"] == expose


def test_expose_gateway_accepted_with_transport_keystore(cli):
    extra = "      encryption:\n" + keystore("transportKeyStore", "t") + keystore("trustStore", "tr")
    out = ok(cli.create(doc("gw", regions(extra, expose="Gateway"))))
    enc = out["spec"]["regions"]["local"]["encryption"]
    assert enc["protocol"] == "TLSv1.3"
    assert enc["transportKeyStore"] == {"secretRef": "t-secret", "alias": "t-alias",
                                        "filename": "t.p12"}
    assert enc["trustStore"] == {"secretRef": "tr-secret", "alias": "tr-alias",
                                 "filename": "tr.p12"}
    assert "relayKeyStore" not in enc
    assert "warnings" not in out, out


@pytest.mark.parametrize("expose", ["internal", "LoadBalancer", "Route", "gateway"])
def test_expose_type_invalid(cli, expose):
    out = cli.create(doc("exi", regions(expose=expose)))
    assert has_error(out, "spec.regions.local.expose.type", "invalid"), out
    assert has_error(describe(cli, "exi"), "metadata.name", "not_found")


def test_regions_without_local_required(cli):
    out = cli.create(doc("nl", "  regions:\n    remotes: []\n"))
    assert has_error(out, "spec.regions.local", "required"), out


def test_regions_empty_object_requires_local(cli):
    out = cli.create(doc("nl2", "  regions: {}\n"))
    assert has_error(out, "spec.regions.local", "required"), out


def test_local_name_required(cli):
    out = cli.create(doc("ln", "  regions:\n    local:\n      expose:\n        type: Internal\n"))
    assert has_error(out, "spec.regions.local.name", "required"), out


def test_local_name_empty_rejected(cli):
    out = cli.create(doc("ln2", regions(name="''")))
    assert any(e["field"] == "spec.regions.local.name" for e in errors_of(out)), out


def test_local_expose_type_required(cli):
    out = cli.create(doc("le", "  regions:\n    local:\n      name: us-east\n"))
    assert has_error(out, "spec.regions.local.expose.type", "required"), out


def test_region_error_exit_code_nonzero(cli):
    proc = cli.run("mesh", "create", "-f",
                   str(cli.write(doc("ec", "  regions:\n    local:\n      name: x\n"))))
    assert proc.returncode != 0
    assert proc.stderr == ""
    assert has_error(__import__("json").loads(proc.stdout),
                     "spec.regions.local.expose.type", "required")


# ---------------------------------------------------------------- maxRelayNodes

def test_max_relay_nodes_accepted(cli):
    out = ok(cli.create(doc("mr", regions("      maxRelayNodes: 3\n"))))
    assert out["spec"]["regions"]["local"]["maxRelayNodes"] == 3


@pytest.mark.parametrize("value", ["0", "-1", "null", "'3'", "1.5"])
def test_max_relay_nodes_invalid(cli, value):
    out = cli.create(doc("mri", regions(f"      maxRelayNodes: {value}\n")))
    assert has_error(out, "spec.regions.local.maxRelayNodes", "invalid"), out


# ---------------------------------------------------------------- encryption

def test_encryption_protocol_and_stores(cli):
    extra = ("      encryption:\n        protocol: TLSv1.2\n"
             + keystore("relayKeyStore", "r") + keystore("trustStore", "tr"))
    out = ok(cli.create(doc("en", regions(extra))))
    enc = out["spec"]["regions"]["local"]["encryption"]
    assert enc["protocol"] == "TLSv1.2"
    assert enc["relayKeyStore"] == {"secretRef": "r-secret", "alias": "r-alias",
                                    "filename": "r.p12"}
    assert "transportKeyStore" not in enc
    assert "warnings" not in out, out


@pytest.mark.parametrize("proto", ["TLSv1.1", "TLSv1.0", "tlsv1.3", "SSLv3"])
def test_encryption_protocol_invalid(cli, proto):
    extra = ("      encryption:\n        protocol: " + proto + "\n"
             + keystore("trustStore", "tr"))
    out = cli.create(doc("epi", regions(extra)))
    assert has_error(out, "spec.regions.local.encryption.protocol", "invalid"), out


def test_encryption_non_object_invalid(cli):
    out = cli.create(doc("eno", regions("      encryption: yes-please\n")))
    assert has_error(out, "spec.regions.local.encryption", "invalid"), out


def test_gateway_missing_transport_keystore(cli):
    extra = "      encryption:\n" + keystore("trustStore", "tr")
    out = cli.create(doc("gwm", regions(extra, expose="Gateway")))
    assert has_error(out, "spec.regions.local.encryption.transportKeyStore", "required"), out
    assert has_error(describe(cli, "gwm"), "metadata.name", "not_found")


@pytest.mark.parametrize("field", ["secretRef", "alias", "filename"])
def test_keystore_subfield_required(cli, field):
    store = KS.format(p="r")
    store = "".join(l + "\n" for l in store.splitlines() if not l.strip().startswith(field))
    extra = ("      encryption:\n        relayKeyStore:\n" + store
             + keystore("trustStore", "tr"))
    out = cli.create(doc("ksr", regions(extra)))
    assert has_error(out, f"spec.regions.local.encryption.relayKeyStore.{field}",
                     "required"), out


def test_missing_trust_store_warning(cli):
    extra = "      encryption:\n        protocol: TLSv1.3\n"
    out = ok(cli.create(doc("wts", regions(extra))))
    warnings = out.get("warnings")
    assert isinstance(warnings, list) and warnings, out
    assert any(w["field"].startswith("spec.regions.local.encryption") for w in warnings), out
    for w in warnings:
        assert isinstance(w["message"], str) and w["message"]
    assert out["spec"]["regions"]["local"]["encryption"]["protocol"] == "TLSv1.3"
    # non-fatal: mesh is persisted
    assert describe(cli, "wts")["spec"]["regions"] == out["spec"]["regions"]


def test_no_trust_store_warning_without_encryption(cli):
    out = ok(cli.create(doc("nwt", regions())))
    assert "warnings" not in out, out


# ---------------------------------------------------------------- discovery

def test_discovery_explicit_heartbeat(cli):
    extra = ("      discovery:\n        type: relay\n        heartbeat:\n"
             "          enabled: true\n          interval: 5000\n          timeout: 20000\n")
    out = ok(cli.create(doc("dh", regions(extra))))
    disc = out["spec"]["regions"]["local"]["discovery"]
    assert disc["type"] == "relay"
    assert disc["heartbeat"]["interval"] == 5000
    assert disc["heartbeat"]["timeout"] == 20000
    assert disc["heartbeat"]["enabled"] is True


@pytest.mark.parametrize("interval,timeout", [(30000, 30000), (40000, 30000)])
def test_heartbeat_interval_not_less_than_timeout(cli, interval, timeout):
    extra = ("      discovery:\n        type: relay\n        heartbeat:\n"
             f"          enabled: true\n          interval: {interval}\n"
             f"          timeout: {timeout}\n")
    out = cli.create(doc("hbi", regions(extra)))
    assert has_error(out, "spec.regions.local.discovery.heartbeat", "invalid"), out


@pytest.mark.parametrize("type_", ["gossip", "Relay", "dns"])
def test_discovery_type_invalid(cli, type_):
    out = cli.create(doc("dti", regions(f"      discovery:\n        type: {type_}\n")))
    assert has_error(out, "spec.regions.local.discovery.type", "invalid"), out


def test_discovery_non_object_invalid(cli):
    out = cli.create(doc("dno", regions("      discovery: relay\n")))
    assert has_error(out, "spec.regions.local.discovery", "invalid"), out


# ---------------------------------------------------------------- remotes

REMOTES = ("    remotes:\n"
           "      - name: eu-west\n"
           "        url: https://eu.example:7900\n"
           "        credentialRef: eu-creds\n"
           "      - name: ap-south\n"
           "        url: https://ap.example:7900\n"
           "        namespace: mesh\n"
           "        clusterRef: ap-cluster\n")


def test_remotes_preserved_in_order(cli):
    out = ok(cli.create(doc("rm", regions(remotes=REMOTES))))
    assert out["spec"]["regions"]["remotes"] == [
        {"name": "eu-west", "url": "https://eu.example:7900", "credentialRef": "eu-creds"},
        {"name": "ap-south", "url": "https://ap.example:7900", "namespace": "mesh",
         "clusterRef": "ap-cluster"},
    ]
    assert describe(cli, "rm")["spec"]["regions"]["remotes"] == out["spec"]["regions"]["remotes"]


def test_remotes_empty_array(cli):
    out = ok(cli.create(doc("rme", regions(remotes="    remotes: []\n"))))
    assert out["spec"]["regions"]["remotes"] == []


def test_remotes_duplicate_name(cli):
    rem = ("    remotes:\n"
           "      - name: eu-west\n        url: https://a\n"
           "      - name: ap\n        url: https://b\n"
           "      - name: eu-west\n        url: https://c\n")
    out = cli.create(doc("rmd", regions(remotes=rem)))
    assert has_error(out, "spec.regions.remotes[2].name", "duplicate"), out
    assert not has_error(out, "spec.regions.remotes[0].name", "duplicate"), out


@pytest.mark.parametrize("missing", ["name", "url"])
def test_remote_required_fields(cli, missing):
    fields = {"name": "eu-west", "url": "https://a"}
    del fields[missing]
    (k, v), = fields.items()
    rem = f"    remotes:\n      - {k}: {v}\n"
    out = cli.create(doc("rmr", regions(remotes=rem)))
    assert has_error(out, f"spec.regions.remotes[0].{missing}", "required"), out


# ---------------------------------------------------------------- migration restriction

LM_MSG = "LiveMigration strategy is not supported with multi-region topology"


def _lm_messages(out):
    return [e["message"] for e in errors_of(out)
            if e["field"] == "spec.migration.strategy" and e["type"] == "invalid"]


def test_live_migration_rejected_on_create_with_regions(cli):
    out = cli.create(doc("lmc", "  migration:\n    strategy: LiveMigration\n" + regions()))
    assert LM_MSG in _lm_messages(out), out
    assert has_error(describe(cli, "lmc"), "metadata.name", "not_found")


def test_live_migration_rejected_on_update_strategy(cli):
    created = ok(cli.create(doc("lmu", regions())))
    out = update(cli, doc("lmu", "  migration:\n    strategy: LiveMigration\n"))
    assert LM_MSG in _lm_messages(out), out
    assert describe(cli, "lmu")["spec"] == created["spec"]


def test_live_migration_rejected_on_update_adding_regions(cli):
    created = ok(cli.create(doc("lma", "  migration:\n    strategy: LiveMigration\n")))
    out = update(cli, doc("lma", regions()))
    assert LM_MSG in _lm_messages(out), out
    assert describe(cli, "lma")["spec"] == created["spec"]


@pytest.mark.parametrize("strategy", ["FullStop", "RollingPatch"])
def test_other_strategies_allowed_with_regions(cli, strategy):
    out = ok(cli.create(doc("os", f"  migration:\n    strategy: {strategy}\n" + regions())))
    assert out["spec"]["migration"]["strategy"] == strategy


def test_live_migration_allowed_single_region(cli):
    out = ok(cli.create(doc("lms", "  migration:\n    strategy: LiveMigration\n")))
    assert out["spec"]["migration"]["strategy"] == "LiveMigration"


# ---------------------------------------------------------------- placement

@pytest.mark.parametrize("type_,scope", [("required", "zone"), ("preferred", "zone"),
                                         ("required", "node")])
def test_placement_explicit(cli, type_, scope):
    out = ok(cli.create(doc("pl", f"  placement:\n    affinity:\n"
                                  f"      type: {type_}\n      scope: {scope}\n")))
    assert out["spec"]["placement"] == {"affinity": {"type": type_, "scope": scope}}


def test_placement_partial_defaults(cli):
    out = ok(cli.create(doc("pp", "  placement:\n    affinity:\n      scope: zone\n")))
    assert out["spec"]["placement"] == {"affinity": {"type": "preferred", "scope": "zone"}}
    out = ok(cli.create(doc("pp2", "  placement: {}\n")))
    assert out["spec"]["placement"] == {"affinity": {"type": "preferred", "scope": "node"}}


@pytest.mark.parametrize("value", ["Required", "soft", "anti"])
def test_placement_type_invalid(cli, value):
    out = cli.create(doc("pti", f"  placement:\n    affinity:\n      type: {value}\n"))
    assert has_error(out, "spec.placement.affinity.type", "invalid"), out


@pytest.mark.parametrize("value", ["Node", "region", "rack"])
def test_placement_scope_invalid(cli, value):
    out = cli.create(doc("psi", f"  placement:\n    affinity:\n      scope: {value}\n"))
    assert has_error(out, "spec.placement.affinity.scope", "invalid"), out


def test_placement_non_object(cli):
    out = cli.create(doc("pno", "  placement: everywhere\n"))
    assert has_error(out, "spec.placement", "invalid"), out


def test_placement_affinity_non_object(cli):
    out = cli.create(doc("pan", "  placement:\n    affinity: [a]\n"))
    assert has_error(out, "spec.placement.affinity", "invalid"), out


def test_placement_update_merges(cli):
    ok(cli.create(doc("pu", "  placement:\n    affinity:\n      type: required\n")))
    out = ok(update(cli, doc("pu", "  placement:\n    affinity:\n      scope: zone\n")))
    assert out["spec"]["placement"] == {"affinity": {"type": "required", "scope": "zone"}}
    assert describe(cli, "pu")["spec"]["placement"] == out["spec"]["placement"]


# ---------------------------------------------------------------- configBundleRef

def test_config_bundle_ref_create(cli):
    out = ok(cli.create(doc("cb", "  configBundleRef: bundle-1\n")))
    assert out["spec"]["configBundleRef"] == "bundle-1"
    assert "configRefresh" not in out["status"]
    assert describe(cli, "cb")["spec"]["configBundleRef"] == "bundle-1"


def test_config_bundle_ref_absent_by_default(cli):
    out = ok(cli.create(doc("cbn")))
    assert "configBundleRef" not in out["spec"]
    assert "configRefresh" not in out["status"]


@pytest.mark.parametrize("value", ["5", "[a]", "{a: b}", "true"])
def test_config_bundle_ref_invalid_on_create(cli, value):
    out = cli.create(doc("cbi", f"  configBundleRef: {value}\n"))
    assert has_error(out, "spec.configBundleRef", "invalid"), out


def test_config_bundle_ref_first_value_refresh(cli):
    ok(cli.create(doc("cf")))
    out = ok(update(cli, doc("cf", "  configBundleRef: b1\n")))
    assert out["spec"]["configBundleRef"] == "b1"
    assert out["status"]["configRefresh"] == {
        "currentRef": "b1", "pending": True, "previousRef": None}
    d = describe(cli, "cf")
    assert "configRefresh" not in d["status"]
    assert d["spec"]["configBundleRef"] == "b1"


def test_config_bundle_ref_change_refresh(cli):
    ok(cli.create(doc("cc", "  configBundleRef: b1\n")))
    out = ok(update(cli, doc("cc", "  configBundleRef: b2\n")))
    assert out["status"]["configRefresh"] == {
        "currentRef": "b2", "pending": True, "previousRef": "b1"}
    assert "configRefresh" not in describe(cli, "cc")["status"]


def test_config_bundle_ref_clear_with_null(cli):
    ok(cli.create(doc("cn", "  configBundleRef: b1\n")))
    out = ok(update(cli, doc("cn", "  configBundleRef: null\n")))
    assert "configBundleRef" not in out["spec"]
    assert out["status"]["configRefresh"] == {
        "currentRef": None, "pending": True, "previousRef": "b1"}
    d = describe(cli, "cn")
    assert "configBundleRef" not in d["spec"]
    assert "configRefresh" not in d["status"]


def test_config_bundle_ref_omitted_keeps_value(cli):
    ok(cli.create(doc("co", "  configBundleRef: b1\n")))
    out = ok(update(cli, doc("co", "  instances: 2\n")))
    assert out["spec"]["configBundleRef"] == "b1"
    assert "configRefresh" not in out["status"]
    assert describe(cli, "co")["spec"]["configBundleRef"] == "b1"


def test_config_bundle_ref_same_value_no_refresh(cli):
    ok(cli.create(doc("cs", "  configBundleRef: b1\n")))
    out = ok(update(cli, doc("cs", "  configBundleRef: b1\n")))
    assert out["spec"]["configBundleRef"] == "b1"
    assert "configRefresh" not in out["status"]


def test_config_bundle_ref_refresh_not_repeated(cli):
    ok(cli.create(doc("cr")))
    ok(update(cli, doc("cr", "  configBundleRef: b1\n")))
    out = ok(update(cli, doc("cr", "  instances: 2\n")))
    assert "configRefresh" not in out["status"]


# ---------------------------------------------------------------- extensions

def test_extensions_preserved(cli):
    ext = ("  extensions:\n"
           "    - url: https://repo/x.jar\n      integrity: sha256-abc\n"
           "    - artifact: org.example:filter:1.0\n"
           "    - url: https://repo/a.jar\n")
    out = ok(cli.create(doc("ext", ext)))
    assert out["spec"]["extensions"] == [
        {"url": "https://repo/x.jar", "integrity": "sha256-abc"},
        {"artifact": "org.example:filter:1.0"},
        {"url": "https://repo/a.jar"},
    ]
    assert describe(cli, "ext")["spec"]["extensions"] == out["spec"]["extensions"]


EXT_MSG = "exactly one of 'url' or 'artifact' must be set"


def test_extension_both_set_invalid(cli):
    ext = ("  extensions:\n    - url: https://ok\n"
           "    - url: https://repo/x.jar\n      artifact: org:x:1\n")
    out = cli.create(doc("eb", ext))
    msgs = [e["message"] for e in errors_of(out)
            if e["field"] == "spec.extensions[1]" and e["type"] == "invalid"]
    assert EXT_MSG in msgs, out
    assert not has_error(out, "spec.extensions[0]", "invalid")
    assert has_error(describe(cli, "eb"), "metadata.name", "not_found")


def test_extension_neither_set_invalid(cli):
    ext = "  extensions:\n    - integrity: sha256-abc\n"
    out = cli.create(doc("en0", ext))
    msgs = [e["message"] for e in errors_of(out)
            if e["field"] == "spec.extensions[0]" and e["type"] == "invalid"]
    assert EXT_MSG in msgs, out


def test_multiple_new_errors_accumulate(cli):
    spec = (regions("      maxRelayNodes: 0\n", expose="Bogus")
            + "  placement:\n    affinity:\n      scope: rack\n"
            + "  extensions:\n    - {}\n")
    out = cli.create(doc("acc", spec))
    assert has_error(out, "spec.regions.local.expose.type", "invalid"), out
    assert has_error(out, "spec.regions.local.maxRelayNodes", "invalid"), out
    assert has_error(out, "spec.placement.affinity.scope", "invalid"), out
    assert has_error(out, "spec.extensions[0]", "invalid"), out
