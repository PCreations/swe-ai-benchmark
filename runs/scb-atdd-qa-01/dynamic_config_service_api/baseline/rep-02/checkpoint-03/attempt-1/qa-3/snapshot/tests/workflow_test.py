import json, sys
sys.path.insert(0, ".")
import config_server as cs


def req(path, body=None, method="POST"):
    data = json.dumps(body).encode() if body is not None else b""
    try:
        s, p = cs.route(method, path, data)
    except cs.APIError as e:
        s, p = e.status, cs.error_body(e)
    return s, json.loads(cs.canonical_json(p))


def show(label, r):
    print(label, r[0], cs.canonical_json(r[1])[:600])


S = {"env": "prod"}
B = {"env": "prod", "app": "billing"}
show("pol-get", req("/v1/configs/billing:policy", {"scope": B}))
show("pol-bad", req("/v1/configs/billing:policy", {"scope": B, "required_approvals": 0}))
show("pol-set", req("/v1/configs/billing:policy", {"scope": B, "required_approvals": 2,
                                                   "allow_author_approval": False}))
show("base-create", req("/v1/configs/base", {"scope": S, "config": {"db": {"host": "h", "pool": 4}}}))
show("base-active-none", req("/v1/configs/base:active", {"scope": S}))
show("base-propose", req("/v1/configs/base/1:propose", {"scope": S, "author": "a", "base_version": None}))
show("base-r1", req("/v1/proposals/1:review", {"actor": "a", "decision": "approve"}))
show("base-r2", req("/v1/proposals/1:review", {"actor": "b", "decision": "approve"}))
show("base-r3", req("/v1/proposals/1:review", {"actor": "c", "decision": "approve"}))
show("base-merge", req("/v1/proposals/1:merge", {}))
show("base-merge2", req("/v1/proposals/1:merge", {}))
show("base-active", req("/v1/configs/base:active", {"scope": S}))

show("b1", req("/v1/configs/billing", {"scope": B, "config": {"db": {"pool": 2}, "x/y": 1, "gone": True}}))
show("b1-prop", req("/v1/configs/billing/1:propose", {"scope": B, "author": "alice", "base_version": None}))
for a in ("bob", "carol"):
    req("/v1/proposals/2:review", {"actor": a, "decision": "approve"})
show("b1-merge", req("/v1/configs/billing/versions/1:activate", {"scope": B, "proposal_id": 2}))
show("b2", req("/v1/configs/billing", {"scope": B,
                                       "includes": [{"name": "base", "scope": S}],
                                       "config": {"db": {"pool": 8}, "x/y": 2, "new": [1, 2]}}))
show("stale", req("/v1/configs/billing/2:propose", {"scope": B, "author": "alice", "base_version": 6}))
show("nondraft", req("/v1/configs/billing/1:propose", {"scope": B, "author": "alice", "base_version": 1}))
r = req("/v1/configs/billing/2:propose", {"scope": B, "author": "alice", "title": "Raise",
                                          "base_version": 1, "labels": ["db", "capacity"]})
print(json.dumps(r[1], indent=1, sort_keys=True))
pid = r[1]["proposal_id"]
show("prop-again", req("/v1/configs/billing/2:propose", {"scope": B, "author": "alice", "base_version": 1}))
show("old-superseded", req("/v1/proposals/%d:get" % pid, {}))
pid += 1
show("self-approve", req("/v1/proposals/%d:review" % pid, {"actor": "alice", "decision": "approve"}))
show("self-reject", req("/v1/proposals/%d:review" % pid, {"actor": "alice", "decision": "reject"}))
show("bob", req("/v1/proposals/%d:review" % pid, {"actor": "bob", "decision": "approve"}))
show("carol", req("/v1/proposals/%d:review" % pid, {"actor": "carol", "decision": "approve"}))
show("activate-noprop", req("/v1/configs/billing/versions/2:activate", {"scope": B}))
show("merge-rejected", req("/v1/proposals/%d:merge" % pid, {}))
show("alice-clear", req("/v1/proposals/%d:review" % pid, {"actor": "alice", "decision": "reject", "message": "x"}))
req("/v1/proposals/%d:review" % pid, {"actor": "bob", "decision": "approve"})
show("withdraw-bad", req("/v1/proposals/%d:withdraw" % pid, {"actor": "bob"}))
# remove alice's rejection impossible; create new proposal instead
show("list", req("/v1/configs/billing/proposals:list", {"scope": B, "status": "rejected"}))
show("rollback-noprop", req("/v1/configs/billing:rollback", {"scope": B, "to_version": 1}))
show("resolve", req("/v1/configs/billing:resolve", {"scope": B}))
