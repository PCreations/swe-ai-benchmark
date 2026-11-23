"""QA round 1: path traversal on /vault static routes as sent by common HTTP clients.

QA requested ``/vault/v3vault/media/../../secret.txt`` (and the ``preview``
variant) and got a ``302`` redirect instead of ``403``/``404``. Common HTTP
clients (e.g. requests/urllib3) remove dot segments per RFC 3986 before
sending, so the server actually receives ``/vault/secret.txt``. The server
then treats ``secret.txt`` as a vault name and redirects to the landing page.
A traversal attempt must instead yield 403 or 404 with no leakage.
"""

import http.client
import posixpath
from pathlib import Path

import pytest

from test_detail_pages import add_file, v3_data
from test_serve import serve, write_vault  # noqa: F401  (serve is a fixture)


def remove_dot_segments(path):
    """RFC 3986 section 5.2.4 dot-segment removal, as HTTP clients apply it."""
    trailing = path.endswith("/") or path.endswith("/.") or path.endswith("/..")
    norm = posixpath.normpath(path)
    if norm.startswith("//"):
        norm = "/" + norm.lstrip("/")
    if trailing and not norm.endswith("/"):
        norm += "/"
    return norm


def send_raw(srv, path):
    host_port = srv.base.split("://", 1)[1].rstrip("/")
    host, _, port = host_port.partition(":")
    conn = http.client.HTTPConnection(host, int(port), timeout=10)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        return resp.status, dict(resp.getheaders()), resp.read()
    finally:
        conn.close()


@pytest.mark.parametrize(
    "path",
    [
        "/vault/v3vault/media/../../secret.txt",
        "/vault/v3vault/preview/../../secret.txt",
    ],
)
def test_static_traversal_as_normalized_by_client(workdir, serve, path):
    vault = write_vault(workdir, "v3vault", v3_data())
    add_file(vault, "media", "ok.mp4")
    add_file(vault, "previews", "ep-a.jpg", b"img")
    (Path(workdir) / "secret.txt").write_text("TOP-SECRET-CONTENT", encoding="utf-8")
    srv = serve()
    sent = remove_dot_segments(path)
    assert sent == "/vault/secret.txt"
    status, _, body = send_raw(srv, sent)
    assert status in (403, 404), status
    assert b"TOP-SECRET-CONTENT" not in body
    assert b"Traceback" not in body
