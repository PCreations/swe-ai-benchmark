import sys, os, threading, json, urllib.request, urllib.error, functools
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import datagate
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
d = sys.argv[1]
fs = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(SimpleHTTPRequestHandler, directory=d))
fs.RequestHandlerClass.log_message = lambda *a: None
ds = ThreadingHTTPServer(("127.0.0.1", 0), datagate.Handler)
for s in (fs, ds): threading.Thread(target=s.serve_forever, daemon=True).start()
S = "http://127.0.0.1:%d" % fs.server_address[1]; B = "http://127.0.0.1:%d" % ds.server_address[1]
def get(p):
    try:
        r = urllib.request.urlopen(B + p); return r.status, json.loads(r.read()), r.headers.get("Access-Control-Allow-Origin")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read()), e.headers.get("Access-Control-Allow-Origin")
from urllib.parse import quote
for q in ["source=%s/a.csv" % S, "source=%s/b.csv" % S, "source=%s/b.csv&charset=latin-1" % S,
          "source=%s/b.csv&charset=utf-8" % S, "source=%s/c.txt" % S, "source=%s/d.tsv" % S,
          "source=%s/nope.csv" % S, "", "source=notaurl", "source=%s/a.csv&charset=bogus" % S,
          "source=http://127.0.0.1:1/x"]:
    st, body, cors = get("/convert?" + q); print(st, body, cors)
    if st == 200: print("   ", get(body["endpoint"]))
print(get("/datasets/zzz")); print(get("/foo"))
