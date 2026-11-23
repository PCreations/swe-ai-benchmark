import json, sys
sys.path.insert(0, ".")
import config_server as cs
def req(path, body=None, method="POST", raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
    try:
        s, p = cs.route(method, path, data)
    except cs.APIError as e:
        s, p = e.status, cs.error_body(e)
    return s, cs.canonical_json(p)
print(req("/healthz", method="GET"))
print(req("/v1/configs/base", {"scope":{"env":"prod"},"config":{"db":{"host":"prod.db","pool":4}}}))
print(req("/v1/configs/base", {"scope":{"env":"prod"},"config":{"db":{"host":"prod.db","pool":4}}}))
print(req("/v1/configs/billing", {"scope":{"env":"prod","app":"billing"},"includes":[{"name":"base","scope":{"env":"prod"}}],"config":{"db":{"pool":8},"feature_flags":["a","b"],"x":1.0}}))
print(req("/v1/configs/billing:resolve", {"scope":{"env":"prod","app":"billing"}}))
print(req("/v1/configs/base", {"scope":{"env":"prod"},"config":{"db":5}}))
print(req("/v1/configs/billing:resolve", {"scope":{"env":"prod","app":"billing"}}))
print(req("/v1/configs/base:rollback", {"scope":{"env":"prod"},"to_version":1}))
print(req("/v1/configs/base:rollback", {"scope":{"env":"prod"},"to_version":2}))
print(req("/v1/configs/base:versions", {"scope":{"env":"prod"}}))
print(req("/v1/configs/base/2", {"scope":{"env":"prod"}}))
print(req("/v1/configs/base/9:activate", {"scope":{"env":"prod"}}))
print(req("/v1/configs/nope/1:activate", {"scope":{"env":"prod"}}))
print(req("/v1/configs/base:active", {"scope":{"env":"prod"}}))
print(req("/v1/configs/base", {"scope":{"env":"prod"},"inherits_active":True,"includes":[{"name":"billing","scope":{"env":"prod","app":"billing"}}]}))
print(req("/v1/configs/base:active", {"scope":{"env":"prod"}}))
print(req("/v1/configs/billing:resolve", {"scope":{"env":"prod","app":"billing"}}))
for i in range(70):
    inc = [{"name":"c%d"%(i-1)}] if i else []
    req("/v1/configs/c%d"%i, {"scope":{},"config":{"k%d"%i:i},"includes":inc})
print(req("/v1/configs/c62:resolve", {})[0], req("/v1/configs/c63:resolve", {})[0], req("/v1/configs/c64:resolve", {}))
# diamond
req("/v1/configs/D", {"config":{"d":1}})
req("/v1/configs/B", {"config":{"b":1},"includes":[{"name":"D","scope":{}}]})
req("/v1/configs/C", {"config":{"c":1},"includes":[{"name":"D","scope":{}}]})
req("/v1/configs/A", {"config":{"a":1},"includes":[{"name":"B","scope":{}},{"name":"C","scope":{}}]})
print(req("/v1/configs/A:resolve", {"scope":{}}))
print(req("/v1/configs/new:resolve", {"dry_run":True,"config":{"a":1},"includes":[{"name":"c0"}]}))
print(req("/v1/configs/x", raw=b"{bad"))
print(req("/v1/configs/x", {"scope":{"a":1},"config":{}}))
print(req("/v1/configs/x", {"config":{},"includes":[{"name":"y","version":0}]}))
print(req("/v1/configs/x", {"config":{},"includes":[{"name":"missing"}]}))
print(req("/v1/configs/x:resolve", {}))
