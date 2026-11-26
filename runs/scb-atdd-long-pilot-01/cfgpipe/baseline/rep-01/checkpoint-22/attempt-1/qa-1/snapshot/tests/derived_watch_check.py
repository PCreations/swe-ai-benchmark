"""Manual check for checkpoint 14 (derived values in watch mode)."""
import json, os, subprocess, sys, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
PROG = os.path.join(HERE, "..", "cfgpipe.py")
lock = threading.Condition()
primary = {}      # key -> (value, version)
events = []       # (key, value, version)
secondary = {}

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Length", str(len(b)))
        self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        u = urlparse(self.path); q = parse_qs(u.query)
        if u.path == "/v1/primary/kv":
            k = q["key"][0]
            with lock:
                if k in primary:
                    return self.send(200, {"found": True, "value": primary[k][0], "version": primary[k][1]})
            return self.send(404, {"found": False})
        if u.path == "/v1/primary/watch":
            cur = int(q["cursor"][0]); keys = q.get("key", [])
            with lock:
                lock.wait_for(lambda: len(events) > cur, timeout=2)
                evs = [{"key": k, "value": v, "version": ver} for k, v, ver in events[cur:] if k in keys]
                return self.send(200, {"cursor": len(events), "events": evs})
        if u.path == "/v1/secondary/kv":
            k = q["key"][0]
            with lock:
                if k in secondary: return self.send(200, {"found": True, "value": secondary[k]})
            return self.send(404, {"found": False})
    def do_POST(self):
        n = int(self.headers["Content-Length"]); keys = json.loads(self.rfile.read(n))["keys"]
        with lock:
            items = [{"key": k, "status": "ok", "value": secondary[k]} if k in secondary
                     else {"key": k, "status": "missing"} for k in keys]
        self.send(200, {"items": items})

def pset(k, v):
    with lock:
        ver = len(events) + 1; primary[k] = (v, ver); events.append((k, v, ver)); lock.notify_all()

srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
url = "http://127.0.0.1:%d" % srv.server_port
schema = {
  "label": {"type": "string", "default": "${region}/${tier}/${unit}"},
  "region": {"type": "string", "primary-store": "app/region"},
  "tier": {"type": "string", "secondary-store": "tier"},
  "wait": {"type": "duration", "default": "${count}${unit}", "max": "1m"},
  "count": {"type": "string", "primary-store": "app/count"},
  "unit": {"type": "string", "default": "s"},
  "tag": {"type": "string", "default": "${unit}", "env": "TAG"},
}
fd, path = tempfile.mkstemp(suffix=".json")
with os.fdopen(fd, "w") as fh: json.dump(schema, fh)
env = dict(os.environ, TAG="t")
p = subprocess.Popen([sys.executable, PROG, "--watch", "--allow-unresolved", "--primary-store", url,
                      "--secondary-store", url, "--secondary-store-poll-interval", "100ms", path],
                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
time.sleep(1)
steps = [("p", "app/region", "eu"), ("s", "tier", "gold"), ("p", "app/count", "30"),
         ("p", "app/count", "90"), ("p", "app/count", "x"), ("p", "app/count", "45"),
         ("p", "app/region", "us")]
for kind, k, v in steps:
    if kind == "p": pset(k, v)
    else:
        with lock: secondary[k] = v
    time.sleep(0.6)
p.terminate(); out, err = p.communicate()
print("STDOUT:\n" + out); print("STDERR:\n" + err)
