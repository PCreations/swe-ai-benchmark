import sys, os, json
sys.path.insert(0, os.path.dirname(__file__))
from workflow_check import req  # noqa  (runs its scenario first, fresh names below)
B = {"env": "qa3"}
def show(l, r): print(l, r[0], json.dumps(r[1], sort_keys=True)[:300])
show("c1", req("/v1/configs/b3", {"scope": B, "config": {"a": 1}}))
show("pol", req("/v1/configs/b3:policy", {"scope": B, "required_approvals": 1}))
show("prop", req("/v1/configs/b3/versions/1:propose", {"scope": B, "author": "alice", "base_version": 0, "labels": ["z", "a"]}))
r = req("/v1/proposals/6:review", {"actor": "bob", "decision": "approve"}); print(r[1].get("status"), r[1].get("tally"))
show("merge", req("/v1/proposals/6:merge", {}))
show("c2", req("/v1/configs/b3", {"scope": B, "config": {"a": 1}}))
r = req("/v1/configs/b3/2:propose", {"scope": B, "author": "alice"}); print(r[0], r[1].get("base_version"), r[1].get("diffs"))
show("resolve", req("/v1/configs/b3/1:resolve", {"scope": B}))
