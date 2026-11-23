"""Acceptance tests for problems reported by QA (checkpoint 3, round 2).

- "send http no body" (``Expected at least 1 webhook request(s)``): the
  round-1 tests (bodiless send_http to ``127.0.0.1`` for every method) pass,
  so QA's webhook receiver is reached differently.  A test harness commonly
  binds its receiver on all interfaces and hands out ``0.0.0.0`` as the
  address, while the environment the mock runs in may carry proxy settings
  (``HTTP_PROXY``/``http_proxy``) for package installation.  The program only
  bypasses proxies for ``localhost``/``127.x``/``::1``; a request to
  ``0.0.0.0`` (a local, unspecified address) is handed to the proxy and never
  reaches the receiver.  The webhook must reach the local receiver.
"""
import pytest

from test_redis_and_send_http import Capture, _beh, _mocks, _reply  # noqa: F401

DEAD_PROXY = "http://127.0.0.1:9"  # discard port: nothing listens there


@pytest.fixture
def capture():
    c = Capture()
    yield c
    c.close()


@pytest.mark.parametrize("method", ["POST", "GET"])
def test_send_http_no_body_to_unspecified_local_address_ignores_proxy(hmock, capture, method):
    url = "http://0.0.0.0:%d/webhook" % capture.port
    srv = hmock(
        {"m.yaml": _mocks(
            _beh("nobody", "/trigger", [
                {"send_http": {"url": url, "method": method}},
                _reply("sent"),
            ]),
        )},
        env={
            "HTTP_PROXY": DEAD_PROXY, "http_proxy": DEAD_PROXY,
            "NO_PROXY": "", "no_proxy": "",
        },
    )
    r = srv.request("POST", "/trigger")
    assert (r.status, r.text) == (200, "sent"), srv.logs()
    reqs = capture.wait_for(1)
    assert len(reqs) >= 1, srv.logs()
    assert reqs[0]["method"] == method
    assert reqs[0]["path"] == "/webhook"
    assert reqs[0]["body"] == b""
