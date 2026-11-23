import json, subprocess, sys, time, urllib.request
p = subprocess.Popen([sys.executable, "config_server.py", "--port", "18089", "--address", "127.0.0.1"])
time.sleep(0.7)
def req(path, body=None, method="POST", raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    r = urllib.request.Request("http://127.0.0.1:18089"+path, data=data, method=method, headers={"Content-Type":"application/json"})
    try:
        with urllib.request.urlopen(r) as resp: return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e: return e.code, e.read().decode()
try:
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
    print(req("/v1/configs/base:active", {"scope":{"env":"prod"}}))
    print(req("/v1/configs/base", {"scope":{"env":"prod"},"inherits_active":True,"includes":[{"name":"billing","scope":{"env":"prod","app":"billing"}}]}))
    print(req("/v1/configs/billing:resolve", {"scope":{"env":"prod","app":"billing"}}))
    # chain
    for i in range(70):
        inc = [{"name":"c%d"%(i-1)}] if i else []
        req("/v1/configs/c%d"%i, {"scope":{},"config":{"k%d"%i:i},"includes":inc})
    print(req("/v1/configs/c62:resolve", {})[0], req("/v1/configs/c63:resolve", {})[0], req("/v1/configs/c64:resolve", {}))
    print(req("/v1/configs/new:resolve", {"dry_run":True,"config":{"a":1},"includes":[{"name":"c0"}]}))
    print(req("/v1/configs/x", raw=b"{bad"))
    print(req("/v1/configs/x", raw=b"{" + b" "*(1024*1024+5) + b"}"))
finally:
    p.terminate()
