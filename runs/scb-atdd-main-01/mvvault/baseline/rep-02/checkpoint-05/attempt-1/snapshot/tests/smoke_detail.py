"""Smoke test for detail pages and static routes (run from repo root)."""
import json, os, re, socket, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import mvault_viewer
tmp = tempfile.mkdtemp(); os.chdir(tmp)
os.makedirs("v1/media"); os.makedirs("v3/previews"); os.makedirs("v3/media")
open("v1/media/e1.mp4", "wb").write(b"\0\0\0\x18ftypmp42")
open("v3/previews/a.jpg", "wb").write(b"\xff\xd8\xff\xe0")
json.dump({"version": 1, "source_id": "abc", "entries": [
    {"id": "e1", "published": "2024-01-01T00:00:00", "width": 1920, "height": 1080,
     "title": {"100": "old", "9": "older", "1000": "New1"},
     "description": {"100": "d"}, "views": {"100": 1, "9": 0, "1000": 5},
     "likes": {"100": None, "9": 1}, "preview": {"100": "p"}}]}, open("v1/catalog.json", "w"))
json.dump({"version": 3, "source": "http://x/", "episodes": [
    {"id": "a", "published": "2024", "width": 1, "height": 2,
     "title": {"2024-01-01T00:00:00": "A1", "2024-02-01T00:00:00": "A2"},
     "description": {}, "views": {"2024-01-01T00:00:00": 3}, "likes": {}, "preview": {},
     "removed": {"2024-01-01T00:00:00": False, "2024-02-01T00:00:00": True}}],
    "streams": [{"id": "s"}], "clips": []}, open("v3/catalog.json", "w"))
class FS: viewer_state = mvault_viewer.ViewerState()
def req(path):
    a, b = socket.socketpair()
    a.sendall(("GET %s HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n" % path).encode())
    mvault_viewer.Handler(b, ("127.0.0.1", 1), FS()); b.close()
    raw = b""
    while True:
        c = a.recv(65536)
        if not c: break
        raw += c
    head, _, data = raw.partition(b"\r\n\r\n")
    hl = head.decode().split("\r\n")
    hd = dict(h.split(": ", 1) for h in hl[1:])
    return int(hl[0].split()[1]), hd.get("Content-Type"), hd.get("Location"), data
s, ct, l, d = req("/catalog/v1/entries/e1"); d = d.decode()
print(s, re.findall(r'id="(?:title|source-link|media|published|dimensions)"[^>]*>[^<]*', d))
print(re.search(r'id="chart-data">(.*?)</script>', d).group(1))
s, ct, l, d = req("/catalog/v3/episodes/a"); d = d.decode()
print(s, "A2" in d, "Removed" in d, re.search(r'id="chart-data">(.*?)</script>', d).group(1))
for p in ["/catalog/v3/streams/a", "/catalog/v3/episodes/zz", "/catalog/nope/episodes/a",
          "/vault/v1/media/e1.mp4", "/vault/v3/preview/a", "/vault/v3/preview/zz",
          "/vault/v1/media/nope.mp4", "/vault/v1/media/../catalog.json",
          "/vault/v1/media/%2E%2E%2Fcatalog.json", "/vault/v1/media/..%2F..%2Fetc",
          "/vault/nope/media/x", "/vault/v1/preview/..", "/catalog/v3/bogus/a"]:
    print(p, req(p)[:3])
