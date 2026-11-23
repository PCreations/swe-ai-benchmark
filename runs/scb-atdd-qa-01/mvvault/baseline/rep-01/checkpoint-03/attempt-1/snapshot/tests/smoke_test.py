"""Smoke test for sync downloads and digest using a mocked urlopen (no network)."""
import io
import json
import os
import sys
import tempfile
import urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import mvault  # noqa: E402

mvault.RETRY_DELAYS = (0, 0, 0)
STATE = {"views": 1, "calls": []}


class Resp(io.BytesIO):
    def __init__(self, body, ct):
        super().__init__(body)
        self.status = 200
        self.headers = {"Content-Type": ct}


def fake_urlopen(req, timeout=None):
    p = req.full_url
    STATE["calls"].append(p)
    if p.endswith("/feed"):
        data = {c: [{"id": "%s%d" % (c[:2], i), "published": "2024-01-0%dT00:00:00Z" % i,
                     "width": 1, "height": 1, "title": "T %s%d" % (c, i),
                     "description": "d", "views": i * STATE["views"], "likes": None,
                     "preview": "p"} for i in range(1, 4)]
                for c in ("episodes", "streams", "clips")}
        if STATE["views"] > 1:
            data["clips"] = data["clips"][1:]
        return Resp(json.dumps(data).encode(), "application/json")
    if "ep2" in p:
        raise urllib.error.HTTPError(p, 404, "nf", {}, None)
    if "st2" in p:
        raise urllib.error.HTTPError(p, 503, "unavail", {}, None)
    return Resp(b"data", "video/mp4; codecs=x" if "/media/" in p else "image/jpeg")


mvault.urllib.request.urlopen = fake_urlopen


def run(*args):
    STATE["calls"] = []
    rc = mvault.main(list(args))
    print("$ mvault", " ".join(args), "-> rc", rc, "| fetched:",
          [c.split("8765", 1)[-1] for c in STATE["calls"]])


def main():
    url = "http://host:8765/feed"
    os.chdir(tempfile.mkdtemp())
    run("init", "v", url)
    for bad in (["--episodes=x"], ["--bogus"], ["--episodes=-1"]):
        try:
            run("sync", "v", *bad)
        except SystemExit as e:
            print("SystemExit", e.code)
    run("sync", "v", "--clips=1")
    print(sorted(os.listdir("v/media")), sorted(os.listdir("v/previews")))
    open("v/media/cl2.mp4.part", "w").close()
    run("sync", "v", "--skip-metadata", "--format=webm", "--streams=0")
    print(sorted(os.listdir("v/media")))
    run("digest", "v")
    STATE["views"] = 2
    run("sync", "v", "--skip-download")
    run("digest", "v")
    run("digest", "nope")
    os.makedirs("v1")
    with open("v1/catalog.json", "w") as f:
        json.dump({"version": 1, "source_id": "abc", "entries": [
            {"id": "a", "published": "2024-01-01", "width": 1, "height": 1,
             "title": {"9": "old", "10": "new"}, "description": {"9": "x"},
             "views": {"9": 1, "10": 2}, "likes": {"9": None}, "preview": {"9": "p"}},
            {"id": "b", "published": "2024-01-01", "width": 1, "height": 1,
             "title": {"9": "B"}, "description": {"9": "x"},
             "views": {"9": 1}, "likes": {"9": None}, "preview": {"9": "p"}}]}, f)
    before = open("v1/catalog.json").read()
    run("digest", "v1")
    assert open("v1/catalog.json").read() == before and not os.path.exists("v1/catalog.bak")
    with open("v1/catalog.json", "w") as f:
        json.dump({"version": 9}, f)
    run("digest", "v1")


if __name__ == "__main__":
    main()
