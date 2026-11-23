import json, subprocess, sys, time, urllib.request, urllib.error
import socket, threading, os, http.client
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import config_server as cs
class P: 
    def terminate(self): pass
p = P()
def req(path, body=None, raw=None, method="POST"):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
    a, b = socket.socketpair()
    t = threading.Thread(target=lambda: cs.Handler(b, ("x", 0), None)); t.start()
    msg = ("%s %s HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % (method, path, len(data))).encode() + data
    a.sendall(msg)
    resp = http.client.HTTPResponse(a); resp.begin()
    out = resp.status, resp.read().decode()
    t.join(); a.close(); b.close()
    return out
try:
    print(req("/healthz", method="GET"))
    print(req("/v1/configs/base", {"scope": {"env": "prod"}, "config": {"db": {"host": "prod.db", "pool": 4}}}))
    b = {"scope": {"env": "prod", "app": "billing"}, "includes": [{"name": "base", "scope": {"env": "prod"}}],
         "config": {"db": {"pool": 8}, "feature_flags": ["a", "b"], "x": 1.0}}
    print(req("/v1/configs/billing", b)); print(req("/v1/configs/billing", b))
    print(req("/v1/configs/billing:resolve", {"scope": {"env": "prod", "app": "billing"}}))
    print(req("/v1/configs/billing", {"scope": {"env": "prod", "app": "billing"}, "config": {"y": 2}, "inherits_active": True}))
    print(req("/v1/configs/billing:versions", {"scope": {"env": "prod", "app": "billing"}}))
    print(req("/v1/configs/billing/2", {"scope": {"env": "prod", "app": "billing"}}))
    print(req("/v1/configs/billing:rollback", {"scope": {"env": "prod", "app": "billing"}, "to_version": 1}))
    print(req("/v1/configs/billing:rollback", {"scope": {"env": "prod", "app": "billing"}, "to_version": 2}))
    print(req("/v1/configs/billing/9:activate", {"scope": {"env": "prod", "app": "billing"}}))
    print(req("/v1/configs/billing:active", {"scope": {"env": "prod", "app": "billing"}}))
    # cycle
    print(req("/v1/configs/a", {"scope": {}, "config": {}, "includes": [{"name": "b", "scope": {}}]}))
    print(req("/v1/configs/b", {"scope": {}, "config": {}, "includes": [{"name": "a", "scope": {}}]}))
    print(req("/v1/configs/a:resolve", {"scope": {}}))
    # conflict
    print(req("/v1/configs/c", {"scope": {}, "config": {"k": [1]}, "includes": [{"name": "base", "scope": {"env": "prod"}}]}))
    print(req("/v1/configs/d", {"scope": {}, "config": {"db": [1]}, "includes": [{"name": "base", "scope": {"env": "prod"}}]}))
    print(req("/v1/configs/d:resolve", {"scope": {}}))
    # depth
    for i in range(70):
        inc = [{"name": "n%d" % (i - 1), "scope": {}}] if i else []
        req("/v1/configs/n%d" % i, {"scope": {}, "config": {"l%d" % i: i}, "includes": inc})
    print(req("/v1/configs/n64:resolve", {"scope": {}})[0], req("/v1/configs/n65:resolve", {"scope": {}}))
    print(req("/v1/configs/x", raw=b"{bad"))
    print(req("/v1/configs/x", {"scope": {"a": 1}, "config": {}}))
    print(req("/v1/configs/x", {"scope": {}, "config": {}, "includes": [{"name": ""}]}))
    print(req("/v1/configs/x", raw=b'{"scope":{},"config":{"a":"' + b"x" * (1 << 20) + b'"}}')[0])
    print(req("/v1/configs/nope:resolve", {"scope": {}, "dry_run": True}))
finally:
    p.terminate()
