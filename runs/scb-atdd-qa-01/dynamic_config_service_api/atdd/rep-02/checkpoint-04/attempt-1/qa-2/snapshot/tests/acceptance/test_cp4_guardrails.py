"""Acceptance tests for checkpoint 4: organization guardrails (policy bundles,
bindings, stacks, evaluation, enforcement on proposals and merges, explain).

All tests share one server process, so every binding selector includes a
per-test unique ``tenant`` value; configs are created in scopes carrying that
tenant so that bindings and graphs never leak between tests.
"""

import base64
import io
import json
import tarfile

import pytest

# --------------------------------------------------------------------- rego

TLS_REGO = """package guardrails

prod_target {
  input.target.scope.env == "prod"
}

deny[v] {
  prod_target
  not input.target.resolved_config.db.tls
  v := {
    "id": "db_tls_required",
    "message": "prod must set db.tls=true",
    "path": "/db/tls",
    "target": input.target.name,
    "evidence": {"actual": false, "expected": true}
  }
}

warn[v] {
  input.target.resolved_config.db.pool < 4
  v := {
    "id": "db_pool_low",
    "message": "db.pool < 4 in prod",
    "path": "/db/pool",
    "target": input.target.name
  }
}
"""

WARN_ONLY_REGO = """package guardrails

deny[v] {
  input.target.resolved_config.never_set_field == "x"
  v := {"id": "never", "message": "never", "path": "", "target": input.target.name}
}

warn[v] {
  input.target.resolved_config.debug == true
  v := {
    "id": "debug_enabled",
    "message": "debug should be off",
    "path": "/debug",
    "target": input.target.name
  }
}
"""

# Denies when the configured dependency is missing from the evaluation graph,
# and warns when the target itself is present in graph.by_name.
GRAPH_REGO = """package guardrails

deny[v] {
  not input.graph.by_name[data.required]
  v := {
    "id": "dependency_missing",
    "message": "required config missing from graph",
    "path": "",
    "target": input.target.name
  }
}

warn[v] {
  input.graph.by_name[input.target.name]
  v := {
    "id": "target_in_graph",
    "message": "target is part of its graph",
    "path": "",
    "target": input.target.name
  }
}
"""

MULTI_REGO_A = """package guardrails

deny[v] {
  input.target.resolved_config.a == 1
  v := {"id": "zeta_rule", "message": "z", "path": "/a", "target": input.target.name}
}

deny[v] {
  input.target.resolved_config.a == 1
  v := {"id": "alpha_rule", "message": "a2", "path": "/z", "target": input.target.name}
}

deny[v] {
  input.target.resolved_config.a == 1
  v := {"id": "alpha_rule", "message": "a1", "path": "/b", "target": input.target.name}
}

warn[v] {
  input.target.resolved_config.a == 1
  v := {"id": "mid_rule", "message": "m", "path": "/a", "target": input.target.name}
}
"""

NOOP_REGO = """package guardrails

deny[v] {
  input.target.resolved_config.never_set_field == "x"
  v := {"id": "never", "message": "never", "path": "", "target": input.target.name}
}

warn[v] {
  input.target.resolved_config.never_set_field == "x"
  v := {"id": "never_w", "message": "never", "path": "", "target": input.target.name}
}
"""


# ------------------------------------------------------------------ helpers


def assert_error(resp, status, code):
    assert resp.status == status, resp
    assert resp.json is not None and "error" in resp.json, resp
    err = resp.json["error"]
    if isinstance(code, (tuple, list)):
        assert err["code"] in code, resp
    else:
        assert err["code"] == code, resp
    assert isinstance(err.get("message"), str)
    assert isinstance(err.get("details"), dict)
    return err


def check_sorted_keys(raw):
    def hook(pairs):
        keys = [k for k, _ in pairs]
        assert keys == sorted(keys), "keys not sorted: %r" % keys
        return dict(pairs)

    json.loads(raw.decode("utf-8"), object_pairs_hook=hook)


def bname(uid, suffix=""):
    return ("b-" + uid + suffix).lower().replace("_", "-")[:120]


def scope_for(uid, env="prod"):
    return {"env": env, "tenant": uid}


def create_bundle(client, name, rego=TLS_REGO, data=None, metadata=None):
    body = {"rego_modules": {"main.rego": rego}}
    if data is not None:
        body["data"] = data
    if metadata is not None:
        body["metadata"] = metadata
    return client.post("/v1/policies/bundles/%s/versions" % name, body)


def make_bundle(client, name, rego=TLS_REGO, data=None, metadata=None):
    r = create_bundle(client, name, rego, data, metadata)
    assert r.status == 201, r
    return r.json["version"]


def bind(client, name, version, selector, graph_keys=None, priority=100):
    body = {"bundle": {"name": name, "version": version}, "selector": selector, "priority": priority}
    if graph_keys is not None:
        body["graph_keys"] = graph_keys
    return client.post("/v1/policies/bindings", body)


def make_binding(client, name, version, selector, graph_keys=None, priority=100):
    r = bind(client, name, version, selector, graph_keys, priority)
    assert r.status == 201, r
    return r.json


def evaluate(client, name, scope, **extra):
    body = {"name": name, "scope": scope}
    body.update(extra)
    return client.post("/v1/policies/evaluate", body)


def stack(client, name, scope):
    return client.post("/v1/policies/stack", {"name": name, "scope": scope})


def stack_list(resp):
    j = resp.json
    if isinstance(j, dict):
        return j["policy_stack"]
    return j


def propose(client, name, version, scope, author="alice", base_version=None, **extra):
    body = {"scope": scope, "author": author, "base_version": base_version}
    body.update(extra)
    return client.post("/v1/configs/%s/%d:propose" % (name, version), body)


def approve_all(client, pid):
    for actor in ("rev-1", "rev-2"):
        r = client.post("/v1/proposals/%d:review" % pid, {"actor": actor, "decision": "approve"})
        assert r.status == 200, r


def draft(client, name, scope, config):
    r = client.create(name, scope, config)
    assert r.status == 201, r
    return r.json["version"]


def vkey(v):
    return (v["target"]["name"], v["policy"]["name"], v["policy"]["version"], v["rule_id"], v["path"])


# ------------------------------------------------------------------ bundles


def test_bundle_create_versions_monotonic(client, uid):
    b = bname(uid)
    r = create_bundle(client, b, metadata={"version_label": "2025-09-12"})
    assert r.status == 201, r
    check_sorted_keys(r.raw)
    assert r.json == {"bundle_name": b, "version": 1}
    r2 = create_bundle(client, b, rego=WARN_ONLY_REGO)
    assert r2.status == 201, r2
    assert r2.json == {"bundle_name": b, "version": 2}


def test_bundle_list_and_get(client, uid):
    b = bname(uid)
    make_bundle(client, b, data={"constants": {"prod_requires_tls": True}},
                metadata={"version_label": "first"})
    make_bundle(client, b, rego=WARN_ONLY_REGO, metadata={"version_label": "second"})
    lst = client.post("/v1/policies/bundles/%s/versions:list" % b, {})
    assert lst.status == 200, lst
    check_sorted_keys(lst.raw)
    versions = lst.json["versions"]
    assert [v["version"] for v in versions] == [1, 2]

    g = client.post("/v1/policies/bundles/%s/versions/1:get" % b, {})
    assert g.status == 200, g
    check_sorted_keys(g.raw)
    assert g.json["rego_modules"] == {"main.rego": TLS_REGO}
    assert g.json["data"] == {"constants": {"prod_requires_tls": True}}
    assert g.json["metadata"]["version_label"] == "first"

    g2 = client.post("/v1/policies/bundles/%s/versions/2:get" % b, {})
    assert g2.status == 200, g2
    assert g2.json["rego_modules"] == {"main.rego": WARN_ONLY_REGO}
    assert g2.json["metadata"]["version_label"] == "second"


def test_bundle_versions_immutable(client, uid):
    b = bname(uid)
    make_bundle(client, b, rego=TLS_REGO)
    make_bundle(client, b, rego=NOOP_REGO)
    g = client.post("/v1/policies/bundles/%s/versions/1:get" % b, {})
    assert g.status == 200, g
    assert g.json["rego_modules"] == {"main.rego": TLS_REGO}


def test_bundle_tarball_form(client, uid):
    b = bname(uid)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        content = TLS_REGO.encode("utf-8")
        info = tarfile.TarInfo("main.rego")
        info.size = len(content)
        info.mtime = 0
        tf.addfile(info, io.BytesIO(content))
    body = {"tarball_b64": base64.b64encode(buf.getvalue()).decode("ascii"),
            "metadata": {"version_label": "tar"}}
    r = client.post("/v1/policies/bundles/%s/versions" % b, body)
    assert r.status == 201, r
    assert r.json == {"bundle_name": b, "version": 1}
    # it behaves like the TLS bundle
    sc = scope_for(uid)
    client.publish(uid, sc, {"db": {"tls": False, "pool": 8}})
    make_binding(client, b, 1, {"tenant": uid})
    e = evaluate(client, uid, sc)
    assert e.status == 200, e
    assert [v["rule_id"] for v in e.json["violations"]] == ["db_tls_required"]


@pytest.mark.parametrize(
    "rego",
    [
        "this is not rego at all {{{",
        "package guardrails\n\ndeny[v] {\n  v := \n",
    ],
)
def test_bundle_unparseable_is_policy_invalid(client, uid, rego):
    b = bname(uid)
    r = create_bundle(client, b, rego=rego)
    assert_error(r, 422, "policy_invalid")
    lst = client.post("/v1/policies/bundles/%s/versions/1:get" % b, {})
    assert_error(lst, 404, "policy_not_found")


def test_bundle_missing_entrypoints_is_policy_invalid(client, uid):
    rego = 'package other\n\ndeny[v] {\n  v := {"id": "x", "message": "m", "path": "", "target": "t"}\n}\n'
    r = create_bundle(client, bname(uid), rego=rego)
    assert_error(r, 422, "policy_invalid")


def test_bundle_without_modules_rejected(client, uid):
    r = client.post("/v1/policies/bundles/%s/versions" % bname(uid), {"metadata": {}})
    assert r.status in (400, 422), r
    assert_error(r, r.status, ("policy_invalid", "invalid_input"))


def test_bundle_too_large(client, uid):
    big = "package guardrails\n\n" + ("# " + "x" * 1000 + "\n") * 1100 + NOOP_REGO.split("\n", 1)[1]
    assert len(big.encode("utf-8")) > 1024 * 1024
    r = create_bundle(client, bname(uid), rego=big)
    assert_error(r, 413, "too_large")


def test_bundle_get_missing_is_policy_not_found(client, uid):
    b = bname(uid)
    r = client.post("/v1/policies/bundles/%s/versions/1:get" % b, {})
    assert_error(r, 404, "policy_not_found")
    make_bundle(client, b)
    r = client.post("/v1/policies/bundles/%s/versions/2:get" % b, {})
    assert_error(r, 404, "policy_not_found")


# ----------------------------------------------------------------- bindings


def test_binding_create_returns_fields_and_defaults(client, uid):
    b = bname(uid)
    make_bundle(client, b)
    r = client.post("/v1/policies/bindings", {
        "bundle": {"name": b, "version": 1},
        "selector": {"env": "prod", "tenant": uid},
        "priority": 100,
    })
    assert r.status == 201, r
    check_sorted_keys(r.raw)
    j = r.json
    assert "binding_id" in j
    assert j["bundle"] == {"name": b, "version": 1}
    assert j["selector"] == {"env": "prod", "tenant": uid}
    assert j["graph_keys"] == ["env", "tenant"]
    assert j["priority"] == 100


def test_binding_missing_bundle_policy_not_found(client, uid):
    r = bind(client, bname(uid), 1, {"tenant": uid})
    assert_error(r, 404, "policy_not_found")
    make_bundle(client, bname(uid))
    r = bind(client, bname(uid), 2, {"tenant": uid})
    assert_error(r, 404, "policy_not_found")


@pytest.mark.parametrize("selector", [{}, None, "env=prod", ["env"]])
def test_binding_invalid_selector(client, uid, selector):
    b = bname(uid)
    make_bundle(client, b)
    r = client.post("/v1/policies/bindings",
                    {"bundle": {"name": b, "version": 1}, "selector": selector, "priority": 1})
    assert_error(r, 400, "invalid_input")


def test_binding_duplicate_conflict(client, uid):
    b = bname(uid)
    make_bundle(client, b)
    make_binding(client, b, 1, {"tenant": uid}, priority=50)
    r = bind(client, b, 1, {"tenant": uid}, priority=50)
    assert_error(r, 409, "policy_conflict")
    # a different priority is not a duplicate
    r2 = bind(client, b, 1, {"tenant": uid}, priority=51)
    assert r2.status == 201, r2


# -------------------------------------------------------------------- stack


def test_stack_empty_when_no_bindings(client, uid):
    r = stack(client, uid, scope_for(uid))
    assert r.status == 200, r
    assert stack_list(r) == []


def test_stack_sorted_and_exact_match(client, uid):
    b1, b2 = bname(uid, "-aa"), bname(uid, "-bb")
    make_bundle(client, b1)
    make_bundle(client, b1, rego=NOOP_REGO)
    make_bundle(client, b2)
    make_binding(client, b2, 1, {"tenant": uid}, priority=10)
    make_binding(client, b1, 2, {"tenant": uid}, priority=10)
    make_binding(client, b1, 1, {"tenant": uid, "env": "prod"}, priority=10, graph_keys=["tenant"])
    make_binding(client, b2, 1, {"tenant": uid, "env": "prod"}, priority=200)
    # does not match: different env value
    make_binding(client, b1, 1, {"tenant": uid, "env": "dev"}, priority=300)
    # does not match: key missing from target scope
    make_binding(client, b1, 1, {"tenant": uid, "region": "eu"}, priority=400)

    r = stack(client, "svc", scope_for(uid))
    assert r.status == 200, r
    check_sorted_keys(r.raw)
    st = stack_list(r)
    assert [(e["bundle"]["name"], e["bundle"]["version"], e["priority"]) for e in st] == [
        (b2, 1, 200),
        (b1, 1, 10),
        (b1, 2, 10),
        (b2, 1, 10),
    ]
    assert st[0]["selector"] == {"env": "prod", "tenant": uid}
    assert st[0]["graph_keys"] == ["env", "tenant"]
    assert st[1]["graph_keys"] == ["tenant"]


# ----------------------------------------------------------------- evaluate


def test_evaluate_no_bindings_empty_result(client, uid):
    sc = scope_for(uid)
    client.publish(uid, sc, {"db": {"tls": False}})
    r = evaluate(client, uid, sc)
    assert r.status == 200, r
    check_sorted_keys(r.raw)
    assert r.json["policy_stack"] == []
    assert r.json["violations"] == []
    assert r.json["tally"] == {"errors": 0, "warnings": 0}


def test_evaluate_reports_violations(client, uid):
    sc = scope_for(uid)
    client.publish(uid, sc, {"db": {"tls": False, "pool": 2}})
    b = bname(uid)
    make_bundle(client, b)
    make_binding(client, b, 1, {"env": "prod", "tenant": uid})
    r = evaluate(client, uid, sc)
    assert r.status == 200, r
    check_sorted_keys(r.raw)
    j = r.json
    assert j["policy_stack"] == [{
        "bundle": {"name": b, "version": 1},
        "selector": {"env": "prod", "tenant": uid},
        "graph_keys": ["env", "tenant"],
        "priority": 100,
    }]
    assert j["tally"] == {"errors": 1, "warnings": 1}
    vs = j["violations"]
    assert [(v["rule_id"], v["severity"], v["path"]) for v in vs] == [
        ("db_pool_low", "warn", "/db/pool"),
        ("db_tls_required", "error", "/db/tls"),
    ]
    tls = vs[1]
    assert tls["policy"] == {"name": b, "version": 1}
    assert tls["target"] == {"name": uid, "scope": sc, "version_used": 1}
    assert tls["message"] == "prod must set db.tls=true"
    assert tls["evidence"]["actual"] is False


def test_evaluate_passing_config(client, uid):
    sc = scope_for(uid)
    client.publish(uid, sc, {"db": {"tls": True, "pool": 10}})
    b = bname(uid)
    make_bundle(client, b)
    make_binding(client, b, 1, {"tenant": uid})
    r = evaluate(client, uid, sc)
    assert r.status == 200, r
    assert len(r.json["policy_stack"]) == 1
    assert r.json["violations"] == []
    assert r.json["tally"] == {"errors": 0, "warnings": 0}


def test_evaluate_non_matching_selector(client, uid):
    sc = scope_for(uid, env="dev")
    client.publish(uid, sc, {"db": {"tls": False}})
    b = bname(uid)
    make_bundle(client, b)
    make_binding(client, b, 1, {"env": "prod", "tenant": uid})
    r = evaluate(client, uid, sc)
    assert r.status == 200, r
    assert r.json["policy_stack"] == []
    assert r.json["violations"] == []
    assert r.json["tally"] == {"errors": 0, "warnings": 0}


def test_evaluate_specific_version(client, uid):
    sc = scope_for(uid)
    client.publish(uid, sc, {"db": {"tls": True, "pool": 10}})
    v2 = draft(client, uid, sc, {"db": {"tls": False, "pool": 10}})
    b = bname(uid)
    make_bundle(client, b)
    make_binding(client, b, 1, {"tenant": uid})
    active = evaluate(client, uid, sc)
    assert active.status == 200, active
    assert active.json["violations"] == []
    r = evaluate(client, uid, sc, version=v2)
    assert r.status == 200, r
    assert [v["rule_id"] for v in r.json["violations"]] == ["db_tls_required"]
    assert r.json["violations"][0]["target"]["version_used"] == v2


def test_evaluate_uses_resolved_config(client, uid):
    sc = scope_for(uid)
    base = "%s-base" % uid
    client.publish(base, sc, {"db": {"tls": False, "pool": 10}})
    client.publish(uid, sc, {"other": 1}, includes=[{"name": base, "scope": sc}])
    b = bname(uid)
    make_bundle(client, b)
    make_binding(client, b, 1, {"tenant": uid})
    r = evaluate(client, uid, sc)
    assert r.status == 200, r
    vs = [v for v in r.json["violations"] if v["target"]["name"] == uid]
    assert [v["rule_id"] for v in vs] == ["db_tls_required"]


def test_evaluate_violations_sorted_across_bundles(client, uid):
    sc = scope_for(uid)
    client.publish(uid, sc, {"a": 1})
    ba, bz = bname(uid, "-a"), bname(uid, "-z")
    make_bundle(client, bz, rego=MULTI_REGO_A)
    make_bundle(client, ba, rego=MULTI_REGO_A)
    make_bundle(client, ba, rego=MULTI_REGO_A)
    make_binding(client, bz, 1, {"tenant": uid}, priority=500)
    make_binding(client, ba, 2, {"tenant": uid}, priority=1)
    make_binding(client, ba, 1, {"tenant": uid}, priority=1)
    r = evaluate(client, uid, sc)
    assert r.status == 200, r
    vs = r.json["violations"]
    assert len(vs) == 12
    assert [vkey(v) for v in vs] == sorted(vkey(v) for v in vs)
    assert vkey(vs[0]) == (uid, ba, 1, "alpha_rule", "/b")
    assert vkey(vs[1]) == (uid, ba, 1, "alpha_rule", "/z")
    assert r.json["tally"] == {"errors": 9, "warnings": 3}
    assert [(e["bundle"]["name"], e["bundle"]["version"]) for e in r.json["policy_stack"]] == [
        (bz, 1), (ba, 1), (ba, 2)
    ]


def test_evaluate_graph_membership(client, uid):
    sc = scope_for(uid)
    dep = "%s-dep" % uid
    b = bname(uid)
    make_bundle(client, b, rego=GRAPH_REGO, data={"required": dep})
    client.publish(uid, sc, {"x": 1})
    make_binding(client, b, 1, {"tenant": uid})

    r = evaluate(client, uid, sc)
    assert r.status == 200, r
    ids = sorted((v["rule_id"], v["severity"]) for v in r.json["violations"])
    assert ids == [("dependency_missing", "error"), ("target_in_graph", "warn")]

    # same tenant but different env: not part of the graph
    client.publish(dep, scope_for(uid, env="dev"), {"y": 1})
    r = evaluate(client, uid, sc)
    assert sorted(v["rule_id"] for v in r.json["violations"]) == ["dependency_missing", "target_in_graph"]

    # a draft-only dependency in the right scope does not join the graph
    draft(client, dep, sc, {"y": 1})
    r = evaluate(client, uid, sc)
    assert sorted(v["rule_id"] for v in r.json["violations"]) == ["dependency_missing", "target_in_graph"]

    # active dependency matching env and tenant joins the graph
    client.publish(dep, sc, {"y": 2})
    r = evaluate(client, uid, sc)
    assert r.status == 200, r
    assert [v["rule_id"] for v in r.json["violations"] if v["target"]["name"] == uid] == ["target_in_graph"]
    assert r.json["tally"]["errors"] == 0


def test_evaluate_graph_keys_subset(client, uid):
    # graph_keys=["tenant"] gathers configs regardless of env
    sc = scope_for(uid)
    dep = "%s-dep" % uid
    b = bname(uid)
    make_bundle(client, b, rego=GRAPH_REGO, data={"required": dep})
    client.publish(uid, sc, {"x": 1})
    client.publish(dep, scope_for(uid, env="staging"), {"y": 1})
    make_binding(client, b, 1, {"tenant": uid}, graph_keys=["tenant"])
    r = evaluate(client, uid, sc)
    assert r.status == 200, r
    assert r.json["tally"]["errors"] == 0


def test_evaluate_is_read_only_and_deterministic(client, uid):
    sc = scope_for(uid)
    client.publish(uid, sc, {"db": {"tls": False, "pool": 1}})
    b = bname(uid)
    make_bundle(client, b)
    make_binding(client, b, 1, {"tenant": uid})
    r1 = evaluate(client, uid, sc)
    r2 = evaluate(client, uid, sc)
    assert r1.status == 200 and r2.status == 200
    assert r1.raw == r2.raw
    assert r1.raw.endswith(b"\n")
    assert r1.headers["content-type"].startswith("application/json")
    assert client.active_version(uid, sc) == 1
    lst = client.post("/v1/configs/%s/proposals:list" % uid, {"scope": sc})
    assert lst.status == 200, lst
    # only the helper proposal used to publish v1 exists
    assert len(lst.json["proposals"]) == 1


# --------------------------------------------------------- proposal enforcement


def test_propose_blocked_by_error_violation(client, uid):
    sc = scope_for(uid)
    client.publish(uid, sc, {"db": {"tls": True, "pool": 10}})
    b = bname(uid)
    make_bundle(client, b)
    make_binding(client, b, 1, {"env": "prod", "tenant": uid})
    v = draft(client, uid, sc, {"db": {"tls": False, "pool": 10}})
    r = propose(client, uid, v, sc, base_version=1, title="Disable TLS (bad)", description="debugging")
    err = assert_error(r, 422, "policy_violation")
    check_sorted_keys(r.raw)
    d = err["details"]
    assert d["tally"]["errors"] == 1
    assert len(d["policy_stack"]) == 1
    tls = [x for x in d["violations"] if x["rule_id"] == "db_tls_required"]
    assert len(tls) == 1
    assert tls[0]["path"] == "/db/tls"
    assert tls[0]["severity"] == "error"
    assert tls[0]["evidence"]["actual"] is False
    assert tls[0]["target"]["version_used"] == v
    # no proposal was created
    lst = client.post("/v1/configs/%s/proposals:list" % uid, {"scope": sc, "status": "open"})
    assert lst.status == 200, lst
    assert lst.json["proposals"] == []
    assert client.active_version(uid, sc) == 1


def test_propose_warnings_recorded_in_policy_summary(client, uid):
    sc = scope_for(uid)
    b = bname(uid)
    make_bundle(client, b)
    make_binding(client, b, 1, {"tenant": uid})
    v = draft(client, uid, sc, {"db": {"tls": True, "pool": 2}})
    r = propose(client, uid, v, sc)
    assert r.status == 201, r
    ps = r.json["policy_summary"]
    assert ps["tally"] == {"errors": 0, "warnings": 1}
    assert [x["rule_id"] for x in ps["violations"]] == ["db_pool_low"]
    assert ps["violations"][0]["severity"] == "warn"
    assert ps["policy_stack"][0]["bundle"] == {"name": b, "version": 1}
    pid = r.json["proposal_id"]

    g = client.post("/v1/proposals/%d:get" % pid, {})
    assert g.status == 200, g
    assert g.json["policy_summary"] == ps

    lst = client.post("/v1/configs/%s/proposals:list" % uid, {"scope": sc})
    assert lst.status == 200, lst
    assert lst.json["proposals"][0]["policy_summary"] == ps


def test_propose_without_bindings_has_empty_summary(client, uid):
    sc = scope_for(uid)
    v = draft(client, uid, sc, {"db": {"tls": False}})
    r = propose(client, uid, v, sc)
    assert r.status == 201, r
    ps = r.json["policy_summary"]
    assert ps["policy_stack"] == []
    assert ps["violations"] == []
    assert ps["tally"] == {"errors": 0, "warnings": 0}


def test_propose_schema_failure_short_circuits_policies(client, uid):
    # the draft violates both a schema and a policy: the schema error wins and
    # policies never run (no policy_violation, no proposal created)
    sc = scope_for(uid)
    b = bname(uid)
    make_bundle(client, b)
    make_binding(client, b, 1, {"tenant": uid})
    s = client.post("/v1/schemas/%s" % bname(uid, "-schema"),
                    {"schema": {"type": "object", "required": ["must_exist"]}})
    assert s.status == 201, s
    v = draft(client, uid, sc, {"db": {"tls": False}})
    r = propose(client, uid, v, sc, schema_ref={"name": bname(uid, "-schema"), "version": 1})
    err = assert_error(r, 422, "validation_failed")
    assert "violations" not in err["details"]
    lst = client.post("/v1/configs/%s/proposals:list" % uid, {"scope": sc})
    assert lst.json["proposals"] == []


# ----------------------------------------------------------- merge enforcement


def test_merge_blocked_when_policy_added_after_proposal(client, uid):
    sc = scope_for(uid)
    client.publish(uid, sc, {"db": {"tls": True, "pool": 10}})
    v = draft(client, uid, sc, {"db": {"tls": False, "pool": 10}})
    p = propose(client, uid, v, sc, base_version=1)
    assert p.status == 201, p
    pid = p.json["proposal_id"]
    approve_all(client, pid)

    b = bname(uid)
    make_bundle(client, b)
    make_binding(client, b, 1, {"tenant": uid})

    m = client.post("/v1/proposals/%d:merge" % pid, {})
    err = assert_error(m, 409, "not_mergeable")
    d = err["details"]
    assert d["tally"]["errors"] == 1
    assert [x["rule_id"] for x in d["violations"] if x["severity"] == "error"] == ["db_tls_required"]
    assert client.active_version(uid, sc) == 1


def test_activate_inherits_merge_enforcement(client, uid):
    sc = scope_for(uid)
    client.publish(uid, sc, {"db": {"tls": True, "pool": 10}})
    v = draft(client, uid, sc, {"db": {"tls": False, "pool": 10}})
    p = propose(client, uid, v, sc, base_version=1)
    assert p.status == 201, p
    pid = p.json["proposal_id"]
    approve_all(client, pid)

    b = bname(uid)
    make_bundle(client, b)
    make_binding(client, b, 1, {"tenant": uid})

    a = client.post("/v1/configs/%s/versions/%d:activate" % (uid, v), {"scope": sc, "proposal_id": pid})
    err = assert_error(a, 409, "not_mergeable")
    assert err["details"]["tally"]["errors"] == 1
    assert client.active_version(uid, sc) == 1


def test_merge_succeeds_with_only_warnings(client, uid):
    sc = scope_for(uid)
    b = bname(uid)
    make_bundle(client, b)
    make_binding(client, b, 1, {"tenant": uid})
    v = draft(client, uid, sc, {"db": {"tls": True, "pool": 1}})
    p = propose(client, uid, v, sc)
    assert p.status == 201, p
    pid = p.json["proposal_id"]
    approve_all(client, pid)
    m = client.post("/v1/proposals/%d:merge" % pid, {})
    assert m.status == 200, m
    assert client.active_version(uid, sc) == v


def test_merge_rechecks_latest_graph(client, uid):
    # dependency present at proposal time, but a later binding on a new
    # bundle version that requires another config blocks the merge
    sc = scope_for(uid)
    dep = "%s-dep" % uid
    b = bname(uid)
    make_bundle(client, b, rego=GRAPH_REGO, data={"required": dep})
    client.publish(dep, sc, {"y": 1})
    make_binding(client, b, 1, {"tenant": uid})
    v = draft(client, uid, sc, {"x": 1})
    p = propose(client, uid, v, sc)
    assert p.status == 201, p
    assert p.json["policy_summary"]["tally"]["errors"] == 0
    pid = p.json["proposal_id"]
    approve_all(client, pid)

    make_bundle(client, b, rego=GRAPH_REGO, data={"required": dep + "-other"})
    make_binding(client, b, 2, {"tenant": uid})
    m = client.post("/v1/proposals/%d:merge" % pid, {})
    err = assert_error(m, 409, "not_mergeable")
    errs = [x for x in err["details"]["violations"] if x["severity"] == "error"]
    assert [(x["policy"]["version"], x["rule_id"]) for x in errs] == [(2, "dependency_missing")]


# ------------------------------------------------------------------ explain


def test_explain_returns_deterministic_lines(client, uid):
    sc = scope_for(uid)
    client.publish(uid, sc, {"db": {"tls": False, "pool": 10}})
    b = bname(uid)
    make_bundle(client, b)
    make_binding(client, b, 1, {"env": "prod", "tenant": uid})
    body = {"violation": {
        "policy": {"name": b, "version": 1},
        "target": {"name": uid, "scope": sc},
        "rule_id": "db_tls_required",
        "path": "/db/tls",
    }}
    r1 = client.post("/v1/policies/explain", body)
    assert r1.status == 200, r1
    check_sorted_keys(r1.raw)
    lines = r1.json["explain"]
    assert isinstance(lines, list) and lines
    assert all(isinstance(x, str) for x in lines)
    r2 = client.post("/v1/policies/explain", body)
    assert r1.raw == r2.raw
    # explain does not mutate state
    assert client.active_version(uid, sc) == 1


def test_explain_unknown_bundle(client, uid):
    body = {"violation": {
        "policy": {"name": bname(uid), "version": 1},
        "target": {"name": uid, "scope": scope_for(uid)},
        "rule_id": "db_tls_required",
        "path": "/db/tls",
    }}
    r = client.post("/v1/policies/explain", body)
    assert_error(r, 404, "policy_not_found")


# ---------------------------------------------- isolation from earlier checkpoints


def test_unbound_scopes_unaffected(client, uid):
    # bindings for one tenant do not affect another tenant's workflow
    b = bname(uid)
    make_bundle(client, b)
    make_binding(client, b, 1, {"tenant": uid})
    other = {"env": "prod", "tenant": uid + "_other"}
    v = draft(client, uid, other, {"db": {"tls": False}})
    r = propose(client, uid, v, other)
    assert r.status == 201, r
    assert r.json["policy_summary"]["violations"] == []


# ------------------------------------------------------- engine limits & safety

SLOW_REGO = """package guardrails

deny[v] {
  a := input.target.resolved_config.xs[_]
  b := input.target.resolved_config.xs[_]
  a + b == -1
  v := {"id": "never", "message": "m", "path": "", "target": input.target.name}
}

warn[v] {
  false
  v := {"id": "never_w", "message": "m", "path": "", "target": input.target.name}
}
"""

MANY_REGO = """package guardrails

deny[v] {
  false
  v := {"id": "never", "message": "m", "path": "", "target": input.target.name}
}

warn[v] {
  x := input.target.resolved_config.xs[_]
  v := {"id": "item", "message": "m", "path": sprintf("/xs/%d", [x]), "target": input.target.name}
}
"""

V1_REGO = """package guardrails

import future.keywords.contains
import future.keywords.if
import future.keywords.in

deny contains v if {
  some r in input.target.resolved_config.regions
  r == "forbidden"
  v := {"id": "region_forbidden", "message": "forbidden region", "path": "/regions", "target": input.target.name}
}

warn contains v if {
  count(input.target.resolved_config.regions) > 1
  v := {"id": "multi_region", "message": "multi", "path": "/regions", "target": input.target.name}
}
"""


def test_evaluation_timeout(client, uid):
    sc = scope_for(uid)
    client.publish(uid, sc, {"xs": list(range(3000))})
    b = bname(uid)
    make_bundle(client, b, rego=SLOW_REGO)
    make_binding(client, b, 1, {"tenant": uid})
    r = evaluate(client, uid, sc)
    assert_error(r, 408, "evaluation_timeout")


def test_violations_truncated_at_1000(client, uid):
    sc = scope_for(uid)
    client.publish(uid, sc, {"xs": list(range(1200))})
    b = bname(uid)
    make_bundle(client, b, rego=MANY_REGO)
    make_binding(client, b, 1, {"tenant": uid})
    r = evaluate(client, uid, sc)
    assert r.status == 200, r
    assert r.json["truncated"] is True
    assert len(r.json["violations"]) == 1000
    assert r.json["tally"] == {"errors": 0, "warnings": 1000}


def test_network_builtin_rejected(client, uid):
    rego = NOOP_REGO + '\nfetched[x] {\n  x := http.send({"method": "get", "url": "http://example.com"})\n}\n'
    r = create_bundle(client, bname(uid), rego=rego)
    assert_error(r, 422, "policy_invalid")


def test_future_keyword_syntax_supported(client, uid):
    sc = scope_for(uid)
    client.publish(uid, sc, {"regions": ["eu", "forbidden"]})
    b = bname(uid)
    make_bundle(client, b, rego=V1_REGO)
    make_binding(client, b, 1, {"tenant": uid})
    r = evaluate(client, uid, sc)
    assert r.status == 200, r
    assert [(v["rule_id"], v["severity"]) for v in r.json["violations"]] == [
        ("multi_region", "warn"), ("region_forbidden", "error")]
