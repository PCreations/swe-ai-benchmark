import json, sys, os
sys.path.insert(0, os.path.dirname(__file__))
from workflow_check import req, show  # runs first script too
S = {"t": "2"}
def approve(pid):
    for a in ("r1", "r2"):
        r = req("/v1/proposals/%d:review" % pid, {"actor": a, "decision": "approve"})
    return r
for i in range(3):
    req("/v1/configs/svc", {"scope": S, "config": {"n": i}})
p = req("/v1/configs/svc/1:propose", {"scope": S, "author": "a"})[1]["proposal_id"]
approve(p); show("m1", req("/v1/proposals/%d:merge" % p))
pa = req("/v1/configs/svc/2:propose", {"scope": S, "author": "a", "base_version": 1})[1]["proposal_id"]
pb = req("/v1/configs/svc/3:propose", {"scope": S, "author": "a", "base_version": 1})[1]["proposal_id"]
approve(pa); approve(pb)
show("ma", req("/v1/proposals/%d:merge" % pa))
show("pb after", (0, req("/v1/proposals/%d:get" % pb)[1]["status"]))
# rollback to 1 via proposal
pr = req("/v1/configs/svc/1:propose", {"scope": S, "author": "a", "base_version": 2})[1]["proposal_id"]
approve(pr)
show("rb wrong ver", req("/v1/configs/svc:rollback", {"scope": S, "to_version": 3, "proposal_id": pr}))
show("rb", req("/v1/configs/svc:rollback", {"scope": S, "to_version": 1, "proposal_id": pr}))
# stale
p2 = req("/v1/configs/svc/2:propose", {"scope": S, "author": "a", "base_version": 1})[1]["proposal_id"]
p3 = req("/v1/configs/svc/3:propose", {"scope": S, "author": "a", "base_version": 1})[1]["proposal_id"]
approve(p2); approve(p3)
req("/v1/proposals/%d:merge" % p2)
show("p3 status", (0, req("/v1/proposals/%d:get" % p3)[1]["status"]))
# not_mergeable: bind schema after proposal approved
req("/v1/schemas/sch", {"schema": {"type": "object", "properties": {"n": {"type": "string"}}}})
p4 = req("/v1/configs/svc/3:propose", {"scope": S, "author": "a", "base_version": 2})[1]["proposal_id"]
approve(p4)
req("/v1/configs/svc:bind", {"scope": S, "schema_ref": {"name": "sch", "version": 1}})
show("nm", req("/v1/proposals/%d:merge" % p4))
show("propose invalid", req("/v1/configs/svc/3:propose", {"scope": S, "author": "a", "base_version": 2}))
show("withdraw", req("/v1/proposals/%d:withdraw" % p4, {"actor": "a", "reason": "x"})[1]["status"])
show("bad label", req("/v1/configs/svc/3:propose", {"scope": S, "author": "a", "labels": ["A"]}))
show("stale merge", req("/v1/proposals/%d:merge" % p3))
show("stale activate", req("/v1/configs/svc/versions/3:activate", {"scope": S, "proposal_id": p3}))
