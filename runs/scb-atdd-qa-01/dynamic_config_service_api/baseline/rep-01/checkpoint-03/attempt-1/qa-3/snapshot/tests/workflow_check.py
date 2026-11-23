import json, sys, os, socket, threading, http.client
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

def show(label, res):
    print(label, res[0], json.dumps(res[1], sort_keys=True))

S = {"env": "prod", "app": "billing"}
B = {"env": "prod"}
show("base", req("/v1/configs/base", {"scope": B, "config": {"db": {"host": "h", "pool": 4}}}))
show("propose base", req("/v1/configs/base/1:propose", {"scope": B, "author": "alice", "base_version": None}))
show("policy get", req("/v1/configs/base:policy", {"scope": B}))
show("policy bad", req("/v1/configs/base:policy", {"scope": B, "required_approvals": 11}))
show("policy set", req("/v1/configs/base:policy", {"scope": B, "required_approvals": 1, "allow_author_approval": True, "allowed_reviewers": ["bob", "alice"]}))
show("author approve under old snapshot", req("/v1/proposals/1:review", {"actor": "alice", "decision": "approve"}))
show("bob", req("/v1/proposals/1:review", {"actor": "bob", "decision": "approve"}))
show("activate no proposal", req("/v1/configs/base/versions/1:activate", {"scope": B}))
show("merge early", req("/v1/proposals/1:merge", {}))
show("carol", req("/v1/proposals/1:review", {"actor": "carol", "decision": "approve", "message": "ok"}))
show("activate", req("/v1/configs/base/versions/1:activate", {"scope": B, "proposal_id": 1}))
show("merge again", req("/v1/proposals/1:merge"))
show("review closed", req("/v1/proposals/1:review", {"actor": "dave", "decision": "reject"}))

show("billing v1", req("/v1/configs/billing", {"scope": S, "config": {"db": {"pool": 8}, "a/b": 1}}))
show("billing v2", req("/v1/configs/billing", {"scope": S, "includes": [{"name": "base", "scope": B}], "config": {"db": {"pool": 16}, "x~": [1]}}))
show("stale", req("/v1/configs/billing/1:propose", {"scope": S, "author": "alice", "base_version": 3}))
show("p2", req("/v1/configs/billing/1:propose", {"scope": S, "author": "alice", "labels": ["db", "cap"], "title": "t"}))
show("p3 v2", req("/v1/configs/billing/2:propose", {"scope": S, "author": "alice"}))
show("p4 v2 supersedes p3", req("/v1/configs/billing/2:propose", {"scope": S, "author": "zed"}))
show("withdraw wrong", req("/v1/proposals/2:withdraw", {"actor": "bob"}))
for a in ("bob", "carol"):
    req("/v1/proposals/2:review", {"actor": a, "decision": "approve"})
show("reject", req("/v1/proposals/2:review", {"actor": "dave", "decision": "reject"}))
show("unreject", req("/v1/proposals/2:review", {"actor": "dave", "decision": "approve"}))
show("merge2", req("/v1/proposals/2:merge"))
show("list", req("/v1/configs/billing/proposals:list", {"scope": S, "status": "superseded"}))
show("p5 v2 base1", req("/v1/configs/billing/2:propose", {"scope": S, "author": "alice", "base_version": 1}))
show("propose active", req("/v1/configs/billing/1:propose", {"scope": S, "author": "alice", "base_version": 1}))
show("rollback none", req("/v1/configs/billing:rollback", {"scope": S, "to_version": 1}))
show("versions", req("/v1/configs/billing:versions", {"scope": S}))
show("resolve", req("/v1/configs/billing:resolve", {"scope": S}))
show("get 99", req("/v1/proposals/99:get", {}))
