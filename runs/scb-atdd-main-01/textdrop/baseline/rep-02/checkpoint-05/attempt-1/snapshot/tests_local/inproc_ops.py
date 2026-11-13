"""In-process tests for drain / health alias / user_id cookie (no sockets)."""
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import textdrop  # noqa: E402

textdrop.RESOURCES = textdrop.Resources()


class FakeServer:
    def __init__(self, ops_secret="", id_seed=""):
        self.store = textdrop.Store(":memory:")
        self.drained = False
        self.ops_secret = ops_secret
        self.id_seed = id_seed


class Conn:
    def __init__(self, data):
        self.r = io.BytesIO(data)
        self.w = io.BytesIO()

    def makefile(self, mode, *a, **k):
        return self.r if "r" in mode else self.w

    def sendall(self, b):
        self.w.write(b)


def req(srv, method, path, headers=None, body=b""):
    h = dict(headers or {})
    if body:
        h["Content-Length"] = str(len(body))
    lines = [f"{method} {path} HTTP/1.1", "Host: x", "Connection: close"]
    lines += [f"{k}: {v}" for k, v in h.items()]
    data = ("\r\n".join(lines) + "\r\n\r\n").encode() + body
    c = Conn(data)
    textdrop.Handler(c, ("127.0.0.1", 1), srv)
    raw = c.w.getvalue()
    head, _, payload = raw.partition(b"\r\n\r\n")
    hl = head.decode().split("\r\n")
    status = int(hl[0].split()[1])
    hdrs = {}
    for ln in hl[1:]:
        k, _, v = ln.partition(": ")
        hdrs.setdefault(k.lower(), []).append(v)
    return status, hdrs, payload


def cookie_token(hdrs):
    for v in hdrs.get("set-cookie", []):
        if v.startswith("user_id="):
            return v.split(";")[0][len("user_id="):]
    return None


FORM = {"Content-Type": "application/x-www-form-urlencoded"}

s = FakeServer(ops_secret="s3cretvalue", id_seed="seed1")
assert req(s, "GET", "/_health")[0] == 200
assert req(s, "GET", "/_health")[2] == req(s, "GET", "/health")[2]
for h in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "s3cretvalue"},
          {"Authorization": "bearer s3cretvalue"}, {"Authorization": "Bearer s3cretvalue "}):
    st, hd, b = req(s, "GET", "/_ops/drain", h)
    assert (st, b) == (401, b'{"error":"unauthorized"}'), (h, st, b)
    assert hd["content-type"] == ["application/json"]
assert req(s, "GET", "/health")[0] == 200

st, hd, b = req(s, "POST", "/submit", FORM, b"content=hi&mode=")
assert st == 302
tok = cookie_token(hd)
assert tok and textdrop.valid_user_token("seed1", tok)
st, hd, b = req(s, "POST", "/submit", {**FORM, "Cookie": f"user_id={tok}"}, b"content=hi&mode=")
assert cookie_token(hd) in (None, tok)
st, hd, b = req(s, "POST", "/submit", {**FORM, "Cookie": "user_id=bogus"}, b"content=hi&mode=")
t2 = cookie_token(hd)
assert t2 and t2 != "bogus" and textdrop.valid_user_token("seed1", t2)
other = textdrop.make_user_token("seed2")
st, hd, b = req(s, "POST", "/submit", {**FORM, "Cookie": f"user_id={other}"}, b"content=hi&mode=")
assert cookie_token(hd) not in (None, other)

for _ in range(2):
    st, hd, b = req(s, "GET", "/_ops/drain", {"Authorization": "Bearer s3cretvalue"})
    assert (st, b) == (200, b'{"status":"ok"}'), (st, b)
for p in ("/health", "/_health"):
    st, hd, b = req(s, "GET", p)
    assert (st, b) == (404, b'{"status":"drained"}')
    assert hd["content-type"] == ["application/json"]
assert req(s, "GET", "/")[0] == 200

n = FakeServer()
assert req(n, "GET", "/_ops/drain", {"Authorization": "Bearer "})[0] == 401
assert req(n, "GET", "/_ops/drain", {"Authorization": "Bearer"})[0] == 401
st, hd, b = req(n, "POST", "/submit", FORM, b"content=hi&mode=")
assert st == 302 and "set-cookie" not in hd
print("all ok")
