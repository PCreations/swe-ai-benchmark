"""Smoke test for annotation mutations (run from repo root)."""
import json, os, socket, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import mvault_viewer
tmp = tempfile.mkdtemp(); os.chdir(tmp)
os.makedirs("v1/media"); os.makedirs("bad")
open("v1/media/e1.mp4", "wb").write(b"\0\0\0\x18ftypmp42")
V1 = {"version": 1, "source_id": "abc", "entries": [
    {"id": "e1", "published": "2024-01-01T00:00:00", "width": 1, "height": 2,
     "title": {"100": "T"}, "description": {"100": "d"}, "views": {"100": 1},
     "likes": {"100": None}, "preview": {"100": "p"}}]}
json.dump(V1, open("v1/catalog.json", "w"))
json.dump({"version": 1, "source_id": "abc", "entries": [{"id": "x"}]},
          open("bad/catalog.json", "w"))


class FS: viewer_state = mvault_viewer.ViewerState()


def req(method, path, body=None):
    a, b = socket.socketpair()
    data = b"" if body is None else (body if isinstance(body, bytes)
                                     else json.dumps(body).encode())
    a.sendall(("%s %s HTTP/1.1\r\nHost: x\r\nConnection: close\r\n"
               "Content-Length: %d\r\n\r\n" % (method, path, len(data))).encode()
              + data)
    mvault_viewer.Handler(b, ("127.0.0.1", 1), FS()); b.close()
    raw = b""
    while True:
        c = a.recv(65536)
        if not c: break
        raw += c
    head, _, out = raw.partition(b"\r\n\r\n")
    hl = head.decode().split("\r\n")
    hd = dict(h.split(": ", 1) for h in hl[1:])
    return int(hl[0].split()[1]), hd.get("Location"), out.decode()


for tc, exp in (("90", 90), ("1:30", 90), ("1:01:30", 3690), ("90:00", 5400),
                ("007", 7)):
    assert mvault_viewer.parse_timecode(tc) == exp, tc
for bad in ("", "1:2:3:4", "-1", "a", "1.5", ":30"):
    try:
        mvault_viewer.parse_timecode(bad); raise AssertionError(bad)
    except ValueError:
        pass

print(req("POST", "/catalog/v1/entries/e1", {"title": "x"})[:2])
print(req("POST", "/catalog/v1/entries/e1", {"timecode": "1"})[:2])
print(req("POST", "/catalog/v1/entries/e1", {"title": "x", "timecode": "a:b"}))
print(req("POST", "/catalog/v1/entries/e1", b"{nope")[:2])
assert json.load(open("v1/catalog.json"))["version"] == 1
s, loc, _ = req("POST", "/catalog/v1/entries/e1", {"title": "Hi", "timecode": "1:30"})
print(s, loc)
cat = json.load(open("v1/catalog.json"))
assert cat["version"] == 3 and json.load(open("v1/catalog.bak")) == V1
ann = cat["episodes"][0]["annotations"]; print(ann)
aid = ann[0]["id"]
print(req("GET", "/catalog/v1/entries/e1")[:2])
s, _, page = req("GET", loc); assert s == 200 and "Hi" in page and "#t=90" in page
print(req("PATCH", "/catalog/v1/episodes/e1", {"id": aid, "body": "B"})[:2])
print(req("PATCH", "/catalog/v1/episodes/e1", {"id": "zz", "body": "B"})[:2])
print(req("PATCH", "/catalog/v1/episodes/e1", {"body": "B"})[:2])
print(json.load(open("v1/catalog.json"))["episodes"][0]["annotations"])
s, _, page = req("GET", "/catalog/v1/episodes/e1"); assert ">B<" in page
print(req("DELETE", "/catalog/v1/episodes/e1", {"id": "zz"})[:2])
print(req("DELETE", "/catalog/v1/episodes/e1", {})[:2])
print(req("DELETE", "/catalog/v1/episodes/e1", {"id": aid})[:2])
print(json.load(open("v1/catalog.json"))["episodes"][0]["annotations"])
before = open("bad/catalog.json").read()
print(req("POST", "/catalog/bad/entries/x", {"title": "t", "timecode": "1"}))
assert open("bad/catalog.json").read() == before and not os.path.exists("bad/catalog.bak")
print("OK")
