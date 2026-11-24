"""End-to-end tests for configuration, size limits, allowlist, TLS endpoints, storage."""
import io, json, os, socket, subprocess, sys, tempfile, threading, time, urllib.request, urllib.error

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import datagate as dg

tmp = tempfile.mkdtemp()
SOURCES = {"http://h/ten.csv": b"a,b\n1,xx\n", "http://h/big.csv": b"a,b\n1,xxx\n"}  # 9 / 10 bytes


class FakeResp(io.BytesIO):
    def __init__(self, data):
        super().__init__(data); self.headers = {}
    def __enter__(self): return self
    def __exit__(self, *a): pass


urllib.request.urlopen = lambda r, timeout=None: FakeResp(SOURCES[r.full_url])


def raw_req(raw):
    a, b = socket.socketpair()
    t = threading.Thread(target=lambda: (dg.Handler(b, ("127.0.0.1", 1), FakeServer), b.close())); t.start()
    a.sendall(raw); a.shutdown(socket.SHUT_WR)
    out = b""
    while True:
        c = a.recv(65536)
        if not c: break
        out += c
    t.join()
    head, _, body = out.partition(b"\r\n\r\n")
    return int(head.split()[1]), json.loads(body)


class FakeServer:
    server_address = ("127.0.0.1", 1)


def req(path, headers=None, data=None):
    headers = dict(headers or {}); headers.setdefault("Host", "dg.test:8001")
    if data is not None:
        headers["Content-Length"] = str(len(data))
    h = "".join("%s: %s\r\n" % kv for kv in headers.items())
    method = "POST" if data is not None else "GET"
    return raw_req(("%s %s HTTP/1.1\r\n%sConnection: close\r\n\r\n" % (method, path, h)).encode() + (data or b""))


def start(env):
    dg.DATASETS.clear(); dg.CACHE.clear()
    dg.apply_config(dg.load_config(env))


def multipart(content):
    b = b"BOUND"
    body = (b"--" + b + b'\r\nContent-Disposition: form-data; name="file"; filename="f.csv"\r\n\r\n'
            + content + b"\r\n--" + b + b"--\r\n")
    return body, {"Content-Type": "multipart/form-data; boundary=BOUND"}


# --- invalid config fails startup
for env in ({"MAX_SOURCE_SIZE": "abc"}, {"MAX_SOURCE_SIZE": "-1"}, {"REQUIRE_TLS": "maybe"},
            {"DATAGATE_CONFIG": os.path.join(tmp, "missing.conf")}, {"ORIGIN_ALLOWLIST": "a b"}):
    p = subprocess.run([sys.executable, "datagate.py", "start", "--port", "0"], cwd=ROOT,
                       env={**os.environ, **env}, capture_output=True, text=True, timeout=10)
    assert p.returncode != 0, env

# --- precedence: file < env
cfg = os.path.join(tmp, "dg.conf")
open(cfg, "w").write("# comment\n\nMAX_SOURCE_SIZE=100\nORIGIN_ALLOWLIST=example.com, Foo.org\nREQUIRE_TLS= Yes \n")
c = dg.load_config({"DATAGATE_CONFIG": cfg, "MAX_SOURCE_SIZE": "9"})
assert c["MAX_SOURCE_SIZE"] == 9 and c["ORIGIN_ALLOWLIST"] == ["example.com", "foo.org"] and c["REQUIRE_TLS"] is True
open(os.path.join(tmp, "bad.conf"), "w").write("JUSTAKEY\n")
try:
    dg.load_config({"DATAGATE_CONFIG": os.path.join(tmp, "bad.conf")}); assert False
except dg.ConfigError:
    pass

# --- size limit + persistence
store = os.path.join(tmp, "store", "nested")
start({"DATAGATE_CONFIG": cfg, "MAX_SOURCE_SIZE": "9", "ORIGIN_ALLOWLIST": "", "REQUIRE_TLS": "0",
              "STORAGE_DIR": store})
try:
    assert os.path.isdir(store)
    st, body = req("/convert?source=http://h/ten.csv"); assert st == 200 and body["endpoint"].startswith("/datasets/"), body
    ep = body["endpoint"]
    st, body = req("/convert?source=http://h/big.csv"); assert st == 400 and body["ok"] is False, body
    d, h = multipart(b"a,b\n1,xx\n"); st, body = req("/upload", h, d); assert st == 200, body
    up = body["endpoint"]
    d, h = multipart(b"a,b\n1,xxx\n"); st, body = req("/upload", h, d); assert st == 400 and body["ok"] is False, body
finally:
    pass
start({"STORAGE_DIR": store})
try:
    st, body = req(ep); assert st == 200 and body["rows"] == [[1, "xx"]], body
    st, body = req(up); assert st == 200 and body["rows"] == [[1, "xx"]], body
    st, body = req("/convert?source=http://h/big.csv"); assert st == 200, body  # no limit
finally:
    pass

# --- allowlist + TLS
start({"ORIGIN_ALLOWLIST": "example.com,Foo.ORG", "REQUIRE_TLS": "true", "STORAGE_DIR": store})
try:
    st, body = req("/convert?source=http://h/ten.csv"); assert st == 403 and body["ok"] is False, body
    for ref in ("https://evil.com/", "https://notexample.com/", "https://example.com.evil.net/", "garbage"):
        st, body = req("/convert?source=http://h/ten.csv", {"Referer": ref}); assert st == 403, (ref, body)
    for ref in ("https://example.com/x", "http://a.b.EXAMPLE.com:8080/", "https://foo.org"):
        st, body = req("/convert?source=http://h/ten.csv", {"Referer": ref}); assert st == 200, (ref, body)
    host = "dg.test:8001"
    assert body["endpoint"] == "https://%s/datasets/%s" % (host, ep.rsplit("/", 1)[1]), body
    d, h = multipart(b"a,b\n1,xx\n")
    st, body = req("/upload", {**h, "Referer": "https://evil.com/"}, d); assert st == 403, body
    st, body = req("/upload", {**h, "Referer": "https://www.example.com/"}, d)
    assert st == 200 and body["endpoint"].startswith("https://" + host + "/datasets/"), body
    st, body = req("/nope", {"Referer": "https://x.net/"}); assert st == 403, body
finally:
    pass
print("config tests OK")
