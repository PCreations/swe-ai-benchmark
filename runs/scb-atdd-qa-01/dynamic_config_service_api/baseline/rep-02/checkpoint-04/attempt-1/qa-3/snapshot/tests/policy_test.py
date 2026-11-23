import json, sys, base64, io, tarfile
sys.path.insert(0, ".")
import config_server as cs


def req(path, body=None, method="POST"):
    data = json.dumps(body).encode() if body is not None else b""
    try:
        s, p = cs.route(method, path, data)
    except cs.APIError as e:
        s, p = e.status, cs.error_body(e)
    return s, json.loads(cs.canonical_json(p))


def show(label, r, n=700):
    print(label, r[0], cs.canonical_json(r[1])[:n])


REGO = '''package guardrails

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
    "expected": true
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
'''
GRAPH = '''package guardrails
import rego.v1
deny contains v if {
  some n, m in input.graph.by_name
  m.resolved_config.replicas > data.limits.max
  v := {"id": "replicas", "message": sprintf("%s too many", [n]), "path": "/replicas", "target": n}
}
warn contains v if { false; v := 1 }
'''
P = {"env": "prod", "tenant": "acme"}
show("bundle", req("/v1/policies/bundles/org-defaults/versions", {"rego_modules": {"main.rego": REGO}, "data": {"explain": {"db_tls_required": {"expects": True, "when": "env=prod"}}}, "metadata": {"version_label": "x"}}))
show("bundle-missing", req("/v1/policies/bundles/bad/versions", {"rego_modules": {"main.rego": "package guardrails\ndeny[x] { x := 1 }"}}))
show("bundle-syntax", req("/v1/policies/bundles/bad/versions", {"rego_modules": {"main.rego": "package guardrails\ndeny[x] { "}}))
show("bundle-http", req("/v1/policies/bundles/bad/versions", {"rego_modules": {"main.rego": "package guardrails\nwarn[x] { false; x := 1 }\ndeny[x] { x := http.send({}) }"}}))
show("bundle-notarray", req("/v1/policies/bundles/bad/versions", {"rego_modules": {"main.rego": "package guardrails\ndeny := 5\nwarn := []"}}))
show("bundle-graph", req("/v1/policies/bundles/graph/versions", {"rego_modules": {"g.rego": GRAPH}, "data": {"limits": {"max": 3}}}))
buf = io.BytesIO()
with tarfile.open(fileobj=buf, mode="w:gz") as t:
    for nm, content in (("policies/main.rego", REGO.encode()), ("data.json", b'{"a":1}')):
        ti = tarfile.TarInfo(nm); ti.size = len(content); t.addfile(ti, io.BytesIO(content))
show("bundle-tar", req("/v1/policies/bundles/tarred/versions", {"tarball_b64": base64.b64encode(buf.getvalue()).decode()}))
show("bundle-list", req("/v1/policies/bundles/org-defaults/versions:list", {}))
show("bundle-get", req("/v1/policies/bundles/tarred/versions/1:get", {}))
show("bundle-get-404", req("/v1/policies/bundles/tarred/versions/9:get", {}))
show("bind-404", req("/v1/policies/bindings", {"bundle": {"name": "zzz", "version": 1}, "selector": {"env": "prod"}}))
show("bind-bad", req("/v1/policies/bindings", {"bundle": {"name": "org-defaults", "version": 1}, "selector": {}}))
show("bind", req("/v1/policies/bindings", {"bundle": {"name": "org-defaults", "version": 1}, "selector": {"env": "prod", "tenant": "acme"}, "graph_keys": ["env", "tenant"], "priority": 100}))
show("bind-dup", req("/v1/policies/bindings", {"bundle": {"name": "org-defaults", "version": 1}, "selector": {"env": "prod", "tenant": "acme"}, "priority": 100}))
show("bind2", req("/v1/policies/bindings", {"bundle": {"name": "graph", "version": 1}, "selector": {"env": "prod"}, "priority": 100}))
show("stack", req("/v1/policies/stack", {"name": "billing", "scope": P}))
show("stack-empty", req("/v1/policies/stack", {"name": "billing", "scope": {"env": "dev"}}))

# configs
req("/v1/configs/billing", {"scope": P, "config": {"db": {"tls": True, "pool": 8}}})
show("prop1", req("/v1/configs/billing/1:propose", {"scope": P, "author": "alice", "base_version": None}), 2000)
req("/v1/configs/billing:policy", {"scope": P, "required_approvals": 1})
show("prop1b", req("/v1/configs/billing/1:propose", {"scope": P, "author": "alice", "base_version": None}), 300)
req("/v1/proposals/2:review", {"actor": "bob", "decision": "approve"})
show("merge", req("/v1/proposals/2:merge", {}))
req("/v1/configs/billing", {"scope": P, "config": {"db": {"tls": False, "pool": 2}}})
show("prop-bad", req("/v1/configs/billing/2:propose", {"scope": P, "author": "alice", "title": "Disable TLS (bad)", "base_version": 1}), 3000)
show("eval", req("/v1/policies/evaluate", {"name": "billing", "scope": P}), 3000)
show("eval-v2", req("/v1/policies/evaluate", {"name": "billing", "scope": P, "version": 2}), 3000)
req("/v1/configs/other", {"scope": P, "config": {"replicas": 9}})
show("eval-other-draft", req("/v1/policies/evaluate", {"name": "other", "scope": P}))
show("explain", req("/v1/policies/explain", {"violation": {"policy": {"name": "org-defaults", "version": 1}, "target": {"name": "billing", "scope": P, "version_used": 2}, "rule_id": "db_tls_required", "path": "/db/tls"}}))
show("explain-404", req("/v1/policies/explain", {"violation": {"policy": {"name": "nope", "version": 1}, "target": {"name": "billing", "scope": P}, "rule_id": "x", "path": ""}}))
# merge blocked by graph policy: another config with replicas 9 becomes active
req("/v1/configs/billing", {"scope": P, "config": {"db": {"tls": True, "pool": 8}}})
show("prop3", req("/v1/configs/billing/3:propose", {"scope": P, "author": "alice", "base_version": 1}), 300)
pid = req("/v1/configs/billing/proposals:list", {"scope": P})[1]["proposals"][-1]["proposal_id"]
req("/v1/proposals/%d:review" % pid, {"actor": "bob", "decision": "approve"})
req("/v1/configs/other:policy", {"scope": P, "required_approvals": 1})
cs.STORE.get("other", P).active = 1  # force-activate bypassing guardrails for test
show("merge-blocked", req("/v1/proposals/%d:merge" % pid, {}), 1500)
show("activate-blocked", req("/v1/configs/billing/3:activate", {"scope": P, "proposal_id": pid}), 200)
