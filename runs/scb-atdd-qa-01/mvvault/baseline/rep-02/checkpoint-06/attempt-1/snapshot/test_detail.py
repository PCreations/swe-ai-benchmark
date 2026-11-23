"""Smoke test for detail pages and /vault static endpoints (run: python test_detail.py)."""
import http.client
import json
import os
import re
import tempfile
import threading
from http.server import ThreadingHTTPServer

import mvault

d = tempfile.mkdtemp()
os.chdir(d)


def w(n, c):
    os.makedirs(n + "/media", exist_ok=True)
    os.makedirs(n + "/previews", exist_ok=True)
    json.dump(c, open(n + "/catalog.json", "w"))


e1 = {"id": "ep1", "published": "2024-01-01T00:00:00", "width": 1920, "height": 1080,
      "title": {"1718444400": "Old", "999999999": "Ancient", "10000000000": "New"},
      "description": {"1718444400": "d"},
      "views": {"1718444400": 5, "999999999": 1, "10000000000": 9},
      "likes": {"1718444400": None, "999999999": 2}, "preview": {"1718444400": "p"}}
w("v1", {"version": 1, "source_id": "abc", "entries": [e1]})
e2 = {"id": "x", "published": "2024-01-01T00:00:00", "width": 1, "height": 2,
      "title": {"2024-01-01T00:00:00": "A", "2024-02-01T00:00:00": "B </script>"},
      "description": {"2024-01-01T00:00:00": "d"},
      "views": {"2024-02-01T00:00:00": 3, "2024-01-01T00:00:00": 1},
      "likes": {"2024-01-01T00:00:00": None}, "preview": {"2024-01-01T00:00:00": "p"}}
w("v2", {"version": 2, "source": "https://s.example/c", "episodes": [e2], "streams": [],
         "clips": [dict(e2, id="y")]})
e3 = dict(e2, removed={"2024-01-01T00:00:00": False, "2024-02-01T00:00:00": True}, annotations=[])
w("v3", {"version": 3, "source": "https://s.example/c", "episodes": [e3], "streams": [], "clips": []})
open("v1/media/ep1.mp4", "wb").write(b"0123456789")
open("v1/previews/ep1.jpg", "wb").write(b"JPG")
open("secret.txt", "w").write("s")

import io
from email.parser import Parser

H = mvault.make_handler()


def get(path, headers=None):
    req = "GET %s HTTP/1.1\r\nHost: x\r\n" % path
    for k, v in (headers or {}).items():
        req += "%s: %s\r\n" % (k, v)
    req += "\r\n"
    h = H.__new__(H)
    h.rfile = io.BytesIO(req.encode())
    h.wfile = io.BytesIO()
    h.client_address = ("127.0.0.1", 0)
    h.server = None
    h.close_connection = True
    h.handle_one_request()
    out = h.wfile.getvalue()
    head, _, body = out.partition(b"\r\n\r\n")
    lines = head.decode().split("\r\n")
    status = int(lines[0].split()[1])
    hdrs = Parser().parsestr("\n".join(lines[1:]))
    return status, hdrs.get("Content-Type"), hdrs.get("Location"), body


for u in ("/catalog/v1/entries/ep1", "/catalog/v2/episodes/x", "/catalog/v3/episodes/x"):
    s, ct, loc, body = get(u)
    body = body.decode()
    print("==", u, s)
    for pat in (r"<h1.*?</h1>", r"<dl.*?</dl>", r"<video[^>]*>"):
        m = re.search(pat, body)
        print("  ", m.group(0) if m else None)
    m = re.search(r'<script type="application/json" id="chart-data">(.*?)</script>', body)
    print("  ", json.loads(m.group(1)))

for u in ("/catalog/v2/episodes/y", "/catalog/v1/episodes/ep1", "/catalog/nov/entries/a",
          "/vault/v1/media/ep1.mp4", "/vault/v1/preview/ep1", "/vault/v1/preview/zz",
          "/vault/v1/media/nope.mp4", "/vault/v1/media/..%2f..%2fsecret.txt",
          "/vault/v1/media/../catalog.json", "/vault/nov/media/a", "/vault/v1/media/%2e%2e",
          "/vault/v1/media/", "/vault/v1/other/x", "/vault/..%2f/media/secret.txt"):
    s, ct, loc, body = get(u)
    print(u, s, ct, loc, body[:20] if s == 200 else "")
print(get("/vault/v1/media/ep1.mp4", {"Range": "bytes=2-4"}))
