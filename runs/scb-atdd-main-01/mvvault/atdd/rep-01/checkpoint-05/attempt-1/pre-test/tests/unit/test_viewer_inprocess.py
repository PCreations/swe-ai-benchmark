"""In-process tests for the viewer request handler (no TCP port binding needed)."""

import http.client
import json
import socket
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import mvault  # noqa: E402

T1 = "2024-06-01T10:00:00"
T2 = "2024-06-02T10:00:00"


def request(method, path, body=b"", headers=None):
    client, server_side = socket.socketpair()
    extra = "".join("%s: %s\r\n" % kv for kv in (headers or {}).items())
    head = ("%s %s HTTP/1.1\r\nHost: x\r\nConnection: close\r\nContent-Length: %d\r\n%s\r\n"
            % (method, path, len(body), extra))
    client.sendall(head.encode() + body)
    handler = mvault.make_handler()
    t = threading.Thread(target=lambda: handler(server_side, ("127.0.0.1", 1), None))
    t.start()
    try:
        resp = http.client.HTTPResponse(client)
        resp.begin()
        data = resp.read().decode()
        t.join(5)
        return resp.status, resp, data
    finally:
        client.close()
        server_side.close()


@pytest.fixture
def vaults(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def write(name, cat):
        (tmp_path / name).mkdir()
        (tmp_path / name / "catalog.json").write_text(json.dumps(cat), encoding="utf-8")
        return tmp_path / name
    return write


def test_default_category_and_invalid_category(vaults):
    vaults("one", {"version": 1, "source_id": "c", "entries": []})
    vaults("three", {"version": 3, "source": "s", "episodes": [], "streams": [], "clips": []})
    status, resp, _ = request("GET", "/catalog/one")
    assert status == 303 and resp.getheader("Location") == "/catalog/one/entries"
    status, resp, _ = request("GET", "/catalog/three/Episodes")
    assert status == 303 and resp.getheader("Location") == "/catalog/three/episodes"


def test_missing_vault_and_broken_vault(vaults):
    status, resp, _ = request("GET", "/catalog/none/episodes/x")
    assert status == 303 and resp.getheader("Location").startswith("/?")
    status, _, text = request("GET", resp.getheader("Location"))
    assert status == 200 and "not found" in text
    (Path("broken")).mkdir()
    Path("broken/catalog.json").write_text("{bad", encoding="utf-8")
    status, _, text = request("GET", "/catalog/broken")
    assert status == 400 and "Traceback" not in text


def test_listing_titles_removed_and_downloaded(vaults):
    v = vaults("v", {"version": 3, "source": "s", "streams": [], "clips": [], "episodes": [
        {"id": "a1", "title": {T2: "New A", T1: "Old A"}, "removed": {T1: False}},
        {"id": "b1", "title": {T1: "B"}, "removed": {T1: False, T2: True}},
    ]})
    (v / "media").mkdir()
    (v / "media" / "x-a1-hd.mp4").write_bytes(b"x")
    status, resp, text = request("GET", "/catalog/v/episodes")
    assert status == 200
    assert "New A" in text and "Old A" not in text
    assert 'class="entry downloaded active"' in text
    assert 'class="entry not-downloaded removed"' in text
    assert "mvault_recent=v" in resp.getheader("Set-Cookie")


def test_recent_cookie_landing(vaults):
    vaults("one", {"version": 1, "source_id": "c", "entries": []})
    vaults("three", {"version": 3, "source": "s", "episodes": [], "streams": [], "clips": []})
    _, _, text = request("GET", "/", headers={"Cookie": "mvault_recent=one,three,gone"})
    assert text.find("/catalog/one/entries") < text.find("/catalog/three/episodes")
    assert "gone" not in text


def test_post_form(vaults):
    status, resp, _ = request("POST", "/", b"catalog=abc")
    assert status == 303 and resp.getheader("Location") == "/catalog/abc"
    status, resp, _ = request("POST", "/", b"other=1")
    assert status == 303 and resp.getheader("Location") == "/"
