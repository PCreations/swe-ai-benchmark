"""In-process download-phase tests using a mocked urlopen (no local sockets needed)."""

import email.message
import io
import json
import os
import sys
import urllib.error
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import mvault  # noqa: E402

URL = "http://x/feed.json"


def entry(i, p="2024-01-01T12:00:00", **kw):
    e = dict(id=i, published=p, width=1, height=1, title="T" + i, description="d",
             views=1, likes=1, preview="h")
    e.update(kw)
    return e


class Resp(io.BytesIO):
    def __init__(self, body, ctype, length=None):
        super().__init__(body)
        self.headers = email.message.Message()
        self.headers["Content-Type"] = ctype
        self.headers["Content-Length"] = str(len(body) if length is None else length)


@pytest.fixture
def fake(monkeypatch, tmp_path):
    state = {"feed": {"episodes": [], "streams": [], "clips": []}, "reqs": [], "routes": {}}

    def urlopen(req, timeout=None):
        u = req.full_url
        state["reqs"].append(u)
        if u == URL:
            return Resp(json.dumps(state["feed"]).encode(), "application/json")
        r = state["routes"].get(u[len(URL):])
        if r is not None:
            if isinstance(r, int):
                raise urllib.error.HTTPError(u, r, "err", {}, io.BytesIO())
            return Resp(*r)
        return Resp(b"M:" + u.encode(), "video/mp4" if "/media/" in u else "image/jpeg")

    monkeypatch.setattr(mvault.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(mvault, "RETRY_DELAYS", (0, 0))
    monkeypatch.chdir(tmp_path)
    assert mvault.main(["init", "v", URL]) == 0
    return state


def media(id_=None):
    d = Path("v/media")
    names = sorted(n for n in os.listdir(d)) if d.is_dir() else []
    return [n for n in names if id_ is None or id_ in n]


def test_limits_failures_and_partials(fake, capsys):
    fake["feed"] = {
        "episodes": [entry("epold", "2024-01-01"), entry("epnew", "2024-03-01"),
                     entry("epbusy", "2024-02-01"), entry("eppart", "2024-02-15")],
        "streams": [entry("st")], "clips": [entry("gone")]}
    fake["routes"] = {"/media/epbusy": 503, "/media/gone": 404,
                      "/media/eppart": (b"half", "video/mp4", 1000),
                      "/media/st": (b"W", "video/webm")}
    assert mvault.main(["sync", "v", "--episodes=3"]) == 0
    out, err = capsys.readouterr()
    assert "6 added, 0 removed, 0 updated" in out
    assert "epbusy" in err and "gone" in err and "eppart" in err
    assert media() == ["epnew.mp4", "st.webm"]
    assert fake["reqs"].count(URL + "/media/epbusy") == mvault.DOWNLOAD_ATTEMPTS
    assert URL + "/media/epold" not in fake["reqs"]
    assert len(os.listdir("v/previews")) == 6

    fake["reqs"].clear()
    fake["routes"]["/media/eppart.mkv"] = (b"whole", "video/mp4")
    assert mvault.main(["sync", "v", "--skip-metadata", "--format=mkv"]) == 0
    assert URL not in fake["reqs"]
    assert URL + "/media/eppart.mkv" in fake["reqs"]
    assert Path("v/media/eppart.mkv").read_bytes() == b"whole"
    assert Path("v/media/epold.mkv").exists()
    assert not any(n.startswith(".") for n in media())
