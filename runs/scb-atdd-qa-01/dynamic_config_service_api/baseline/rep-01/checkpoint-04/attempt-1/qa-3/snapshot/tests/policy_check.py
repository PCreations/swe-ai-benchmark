import json, sys, os, socket, threading, http.client, base64, io, tarfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import config_server as cs

def req(path, body=None):
    data = json.dumps(body).encode() if body is not None else b""
    a, b = socket.socketpair()
    t = threading.Thread(target=lambda: cs.Handler(b, ("x", 0), None)); t.start()
    a.sendall(("POST %s HTTP/1.1\r\nHost: x\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % (path, len(data))).encode() + data)
    r = http.client.HTTPResponse(a); r.begin()
    out = r.status, json.loads(r.read())
    t.join(); a.close(); b.close()
    return out

def show(label, res, n=600):
    print(label, res[0], json.dumps(res[1], sort_keys=True)[:n])

POL = '''package guardrails

prod_target {
  input.target.scope.env == "prod"
}

deny[v] {
  prod_target
  not input.target.resolved_config.db.tls
  v := {"id": "db_tls_required", "message": "prod must set db.tls=true", "path": "/db/tls", "target": input.target.name}
}

warn[v] {
  input.target.resolved_config.db.pool < data.constants.min_pool
  v := {"id": "db_pool_low", "message": "db.pool < 4 in prod", "path": "/db/pool", "target": input.target.name}
}
'''
S = {"env": "prod", "tenant": "acme"}
show("bundle", req("/v1/policies/bundles/org-defaults/versions", {"rego_modules": {"main.rego": POL}, "data": {"constants": {"min_pool": 4}}, "metadata": {"version_label": "2025-09-12"}}))
show("bad bundle", req("/v1/policies/bundles/bad/versions", {"rego_modules": {"main.rego": "package guardrails\ndeny[v] {"}}))
show("no warn", req("/v1/policies/bundles/bad/versions", {"rego_modules": {"main.rego": "package guardrails\ndeny[v] { v := 1 }"}}))
show("http", req("/v1/policies/bundles/bad/versions", {"rego_modules": {"main.rego": "package guardrails\ndeny[v] { v := http.send({}) }\nwarn := []"}}))
show("not array", req("/v1/policies/bundles/bad/versions", {"rego_modules": {"main.rego": "package guardrails\ndeny := 5\nwarn := []"}}))
show("big", req("/v1/policies/bundles/bad/versions", {"rego_modules": {"a.rego": "#" * (600*1024), "b.rego": "#" * (500*1024)}}))
buf = io.BytesIO()
with tarfile.open(fileobj=buf, mode="w:gz") as tar:
    for n, c in (("policies/main.rego", POL.encode()), ("data.json", b'{"constants": {"min_pool": 8}}')):
        ti = tarfile.TarInfo(n); ti.size = len(c); tar.addfile(ti, io.BytesIO(c))
show("tar", req("/v1/policies/bundles/org-defaults/versions", {"tarball_b64": base64.b64encode(buf.getvalue()).decode(), "metadata": {"version_label": "tar"}}))
show("list", req("/v1/policies/bundles/org-defaults/versions:list", {}))
show("get", req("/v1/policies/bundles/org-defaults/versions/2:get", {}), 300)
show("get404", req("/v1/policies/bundles/nope/versions/1:get", {}))
show("bind404", req("/v1/policies/bindings", {"bundle": {"name": "nope", "version": 1}, "selector": {"env": "prod"}}))
show("bind", req("/v1/policies/bindings", {"bundle": {"name": "org-defaults", "version": 1}, "selector": {"env": "prod", "tenant": "acme"}, "graph_keys": ["env", "tenant"], "priority": 100}))
show("bind dup", req("/v1/policies/bindings", {"bundle": {"name": "org-defaults", "version": 1}, "selector": {"tenant": "acme", "env": "prod"}, "priority": 100}))
show("bind empty sel", req("/v1/policies/bindings", {"bundle": {"name": "org-defaults", "version": 1}, "selector": {}}))
show("bind2", req("/v1/policies/bindings", {"bundle": {"name": "org-defaults", "version": 2}, "selector": {"env": "prod"}, "priority": 100}))
show("stack", req("/v1/policies/stack", {"name": "billing", "scope": S}))
show("stack none", req("/v1/policies/stack", {"name": "billing", "scope": {"env": "dev"}}))
show("c1", req("/v1/configs/billing", {"scope": S, "config": {"db": {"tls": True, "pool": 2}}}))
show("c other", req("/v1/configs/other", {"scope": S, "config": {"x": 1}}))
show("eval draft", req("/v1/policies/evaluate", {"name": "billing", "scope": S, "version": 1}), 2000)
req("/v1/configs/billing:policy", {"scope": S, "required_approvals": 1})
show("propose ok", req("/v1/configs/billing/1:propose", {"scope": S, "author": "alice", "base_version": None}), 300)
r = req("/v1/proposals/1:get", {}); print("summary", json.dumps(r[1]["policy_summary"]["tally"]))
req("/v1/configs/billing:policy", {"scope": S, "required_approvals": 1})
show("review", req("/v1/proposals/1:review", {"actor": "bob", "decision": "approve"}), 100)
show("merge", req("/v1/proposals/1:merge", {}))
show("c2 bad", req("/v1/configs/billing", {"scope": S, "config": {"db": {"tls": False, "pool": 8}}}))
show("propose bad", req("/v1/configs/billing/2:propose", {"scope": S, "author": "alice", "title": "Disable TLS", "base_version": 1}), 2000)
show("eval active", req("/v1/policies/evaluate", {"name": "billing", "scope": S}), 2000)
show("eval none", req("/v1/policies/evaluate", {"name": "billing", "scope": {"env": "dev"}}))
show("explain", req("/v1/policies/explain", {"violation": {"policy": {"name": "org-defaults", "version": 1}, "target": {"name": "billing", "scope": S, "version_used": 2}, "rule_id": "db_tls_required", "path": "/db/tls"}}))
# merge-time block: make proposal on version 3 OK, then bind stricter bundle before merging
show("c3", req("/v1/configs/billing", {"scope": S, "config": {"db": {"tls": True, "pool": 8, "debug": True}}}))
show("p3", req("/v1/configs/billing/3:propose", {"scope": S, "author": "alice", "base_version": 1}), 100)
show("strict", req("/v1/policies/bundles/strict/versions", {"rego_modules": {"m.rego": 'package guardrails\nimport rego.v1\ndeny contains v if {\n input.target.resolved_config.db.debug == true\n v := {"id": "no_debug", "message": "debug off", "path": "/db/debug", "target": input.target.name}\n}\nwarn contains v if { some n, m in input.graph.by_name; n != input.target.name; v := {"id": "peer", "message": n, "path": "", "target": n} }\n'}}))
show("bind strict", req("/v1/policies/bindings", {"bundle": {"name": "strict", "version": 1}, "selector": {"tenant": "acme"}, "priority": 5}))
show("review3", req("/v1/proposals/2:review", {"actor": "bob", "decision": "approve"}), 100)
show("merge3", req("/v1/proposals/2:merge", {}), 2000)
show("stack", req("/v1/policies/stack", {"name": "billing", "scope": S}))
