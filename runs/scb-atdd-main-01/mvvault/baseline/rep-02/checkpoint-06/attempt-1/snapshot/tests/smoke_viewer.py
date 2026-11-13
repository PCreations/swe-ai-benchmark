"""Smoke test for digest links and the viewer server (run from repo root)."""
import http.client
import json
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
PORT = 8851

tmp = tempfile.mkdtemp()
os.chdir(tmp)
os.makedirs("v1")
os.makedirs("v3/media")
open("v3/media/b.mp4", "w").close()
json.dump({"version": 1, "source_id": "abc", "entries": [
    {"id": "e1", "title": {"100": "old", "9": "older", "1000": "New1"},
     "description": {"100": "d"}, "views": {"100": 1}, "likes": {"100": None},
     "preview": {"100": "p"}}]}, open("v1/catalog.json", "w"))
H = lambda: {}
json.dump({"version": 3, "source": "http://x", "episodes": [
    {"id": "a", "title": {"2024-01-01T00:00:00": "A1", "2024-02-01T00:00:00": "A2"},
     "description": {}, "views": {}, "likes": {}, "preview": {},
     "removed": {"2024-01-01T00:00:00": False, "2024-02-01T00:00:00": True}},
    {"id": "b", "title": {"2024-01-01T00:00:00": "B"}, "description": {},
     "views": {}, "likes": {}, "preview": {},
     "removed": {"2024-01-01T00:00:00": False}}],
    "streams": [], "clips": []}, open("v3/catalog.json", "w"))

for v in ("v1", "v3"):
    print(subprocess.run([PY, os.path.join(ROOT, "mvault.py"), "digest", v],
                         capture_output=True, text=True).stdout)

sys.path.insert(0, ROOT)
import socket
import mvault_viewer
cookie = {}


class FakeServer:
    viewer_state = mvault_viewer.ViewerState()


def req(method, path, body=None, use_cookie=True):
    a, b = socket.socketpair()
    lines = ["%s %s HTTP/1.1" % (method, path), "Host: x", "Connection: close"]
    if body is not None:
        lines.append("Content-Type: application/x-www-form-urlencoded")
        lines.append("Content-Length: %d" % len(body))
    if use_cookie and cookie:
        lines.append("Cookie: " + "; ".join("%s=%s" % kv for kv in cookie.items()))
    a.sendall(("\r\n".join(lines) + "\r\n\r\n" + (body or "")).encode())
    mvault_viewer.Handler(b, ("127.0.0.1", 1), FakeServer())
    b.close()
    raw = b""
    while True:
        chunk = a.recv(65536)
        if not chunk:
            break
        raw += chunk
    head, _, data = raw.decode().partition("\r\n\r\n")
    hl = head.split("\r\n")
    status = int(hl[0].split()[1])
    loc = None
    for h in hl[1:]:
        k, _, v = h.partition(": ")
        if k.lower() == "location":
            loc = v
        if k.lower() == "set-cookie" and use_cookie:
            n, _, rest = v.partition("=")
            if "Max-Age=0" in v:
                cookie.pop(n, None)
            else:
                cookie[n] = rest.split(";")[0]
    return status, loc, data


try:
    print(req("GET", "/catalog/v1")[:2])
    print(req("GET", "/catalog/v3/streams")[:2])
    print(req("GET", "/catalog/v3/bogus")[:2])
    print(req("GET", "/catalog/v1/episodes")[:2])
    s, l, d = req("GET", "/catalog/v3/episodes/a")
    print(s, [ln for ln in d.splitlines() if "<tr id" in ln])
    s, l, d = req("GET", "/catalog/v1/entries")
    print(s, [ln for ln in d.splitlines() if "<tr id" in ln])
    print(req("GET", "/catalog/nope")[:2])
    s, l, d = req("GET", "/")
    print(s, "not found" in d, [ln for ln in d.splitlines() if "<li>" in ln])
    print(req("POST", "/", "catalog=v3")[:2])
    print(req("POST", "/", "x=1")[:2])
    print(req("GET", "/catalog/nope2", use_cookie=False)[:2])
    print("nocookie notfound shown:", "nope2" in req("GET", "/", use_cookie=False)[2])
    print(req("GET", "/catalog/%2E%2E")[:2])
finally:
    pass
