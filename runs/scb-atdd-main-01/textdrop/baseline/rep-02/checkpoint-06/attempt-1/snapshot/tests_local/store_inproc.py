"""Socket-free test of storage backends: python tests_local/store_inproc.py"""
import io, os, re, sys, tempfile, urllib.error
APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)
import textdrop as td  # noqa: E402

td.RESOURCES = td.Resources(False)
objs, calls, FAIL = {}, [], {"get": False, "put": False}


class Resp:
    def __init__(self, status, body=b""):
        self.status, self.body = status, body
    def read(self): return self.body
    def __enter__(self): return self
    def __exit__(self, *a): pass


class FakeOpener:
    def open(self, req, timeout=None):
        path = req.full_url.split("://", 1)[1].split("/", 1)[1]
        m = req.get_method()
        calls.append((m, req.full_url, dict(req.header_items())))
        def err(c): raise urllib.error.HTTPError(req.full_url, c, "x", {}, io.BytesIO(b""))
        if m == "HEAD":
            return Resp(200) if path == "bucket" else err(404)
        if m == "PUT":
            if FAIL["put"]: err(500)
            objs[path] = req.data; return Resp(200)
        if FAIL["get"]: err(503)
        return Resp(200, objs[path]) if path in objs else err(404)


class Srv:
    pass


def req(srv, raw):
    class Sock:
        def __init__(s): s.r, s.w = io.BytesIO(raw), io.BytesIO()
        def makefile(s, mode, *a, **k): return s.r if "r" in mode else s.w
        def sendall(s, b): s.w.write(b)
    class H(td.Handler):
        def log_message(self, *a): pass
    sock = Sock(); h = H.__new__(H)
    h.request, h.client_address, h.server = sock, ("x", 0), srv
    h.setup(); h.handle()
    out = sock.w.getvalue(); h.finish()
    head, _, body = out.partition(b"\r\n\r\n")
    loc = re.search(rb"Location: (\S+)", head)
    return int(head.split()[1]), loc.group(1).decode() if loc else None, body.decode()


def post(srv, data):
    return req(srv, b"POST /submit HTTP/1.1\r\nHost: x\r\nConnection: close\r\n"
               b"Content-Type: application/x-www-form-urlencoded\r\n"
               b"Content-Length: %d\r\n\r\n%s" % (len(data), data))


def get(srv, u):
    return req(srv, f"GET {u} HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n".encode())


orig = td.urllib.request.build_opener
td.urllib.request.build_opener = lambda *h: FakeOpener()
os_ = td.open_store('object:{"url":"https://s3.eu-west-3.amazonaws.com/","key_id":"AK",'
                    '"key_secret":"s","container":"bucket"}')
try:
    td.open_store('object:{"url":"http://h","key_id":"a","key_secret":"b","container":"nope"}')
    print("FAIL: missing container accepted")
except td.ConfigError as e:
    print("missing container ->", e)
d = tempfile.mkdtemp()
for name, store in [("object", os_), ("local", td.open_store("local:" + d))]:
    srv = Srv(); srv.store = store; srv.id_seed = ""
    s, loc, _ = post(srv, b"content=%23+Hi%0A%0Atext&mode=markdown")
    s2, _, body = get(srv, loc)
    ts = re.findall(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", body)
    print(name, s, loc, s2, ts[:1], get(srv, loc + "/text")[2], get(srv, "/n/zzzzzzzz")[0])
print([c[:2] for c in calls[:3]], calls[2][2].get("Content-type"), objs)
print("region in auth:", "eu-west-3/s3" in calls[2][2]["Authorization"])
srv = Srv(); srv.store = os_; srv.id_seed = ""
s, loc, _ = post(srv, b"content=x")
FAIL["get"] = True; print("read fail ->", get(srv, loc)[0], get(srv, loc + "/text")[0])
FAIL["put"] = True; print("write fail ->", post(srv, b"content=x")[0])
print("local files:", os.listdir(d))
