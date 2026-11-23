"""Acceptance tests reproducing QA round 1 findings."""
import http.client
import json
import socket

import pytest

from conftest import asst, make_doc, null_step

RESPONSE_TIMEOUT = 10.0


def assert_error(r, status, code, field_path="__any__"):
    assert r.status == status, (r.status, r.raw)
    assert r.content_type.lower().startswith("application/json")
    err = r.json["error"]
    assert err["code"] == code
    assert isinstance(err["message"], str) and err["message"]
    assert "field_path" in err
    if field_path != "__any__":
        assert err["field_path"] == field_path


# --------------------------------------------------------------------------
# QA: "create rejects payload too large" timed out (>10s).
# A request whose declared Content-Length exceeds 5 MB must be answered with
# 413 promptly, based on the declared size, without the server blocking until
# the whole oversized body has been received.
# --------------------------------------------------------------------------

def _post_oversized_declared(server, sent_body):
    declared = 6 * 1024 * 1024
    sock = socket.create_connection((server.host, server.port), timeout=RESPONSE_TIMEOUT)
    try:
        head = (
            "POST /trajectories HTTP/1.1\r\n"
            f"Host: {server.host}:{server.port}\r\n"
            "Content-Type: application/json\r\n"
            f"Content-Length: {declared}\r\n"
            "\r\n"
        ).encode("ascii")
        sock.sendall(head + sent_body)
        resp = http.client.HTTPResponse(sock)
        try:
            resp.begin()
        except (socket.timeout, TimeoutError):
            pytest.fail("server did not answer an oversized request within "
                        f"{RESPONSE_TIMEOUT}s")
        body = resp.read()
        headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, headers, body
    finally:
        sock.close()


class _R:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers
        self.raw = body
        self.json = json.loads(body.decode("utf-8"))

    @property
    def content_type(self):
        return self.headers.get("content-type", "")


def test_payload_too_large_rejected_without_waiting_for_body(server):
    status, headers, body = _post_oversized_declared(server, b"")
    assert_error(_R(status, headers, body), 413, "PAYLOAD_TOO_LARGE", None)


def test_server_still_works_after_oversized_request(server):
    _post_oversized_declared(server, b"")
    server.create(make_doc())
    r = server.get("/trajectories")
    assert r.status == 200
    assert len(r.json["items"]) == 1


# --------------------------------------------------------------------------
# QA: "create requires assistant before end" got 201, expected 400.
# Spec: "If any assistant steps exist, at least one assistant step must appear
# before the end of the trajectory." A trajectory whose only assistant step is
# its final step violates this.
# --------------------------------------------------------------------------

# Restored in checkpoint 2 QA round 2: QA's regression scenario "create
# requires assistant before end" got 201 with the relaxed rule, so
# [user, assistant] (only assistant step is the last one) is rejected again.
@pytest.mark.parametrize("traj", [
    # Corrected in checkpoint 2 QA round 3: QA's scenarios create
    # [user, assistant] trajectories and expect 201 (test_qa_cp2_round3.py),
    # so only the lone-assistant trajectory stays a rejection case.
    [asst("4", 1, 2, 0.001)],
])
def test_assistant_only_at_end_rejected(server, traj):
    r = server.post("/trajectories", make_doc(trajectory=traj))
    assert_error(r, 400, "INVALID_INPUT")
    listing = server.get("/trajectories")
    assert listing.json["items"] == []


def test_assistant_before_end_accepted(server):
    doc = make_doc(trajectory=[null_step("user", "q"), asst("a", 1, 2, 0.1),
                               null_step("environment", "ok")])
    server.create(doc)
