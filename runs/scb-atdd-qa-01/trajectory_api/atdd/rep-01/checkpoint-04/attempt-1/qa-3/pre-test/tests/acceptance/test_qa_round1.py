"""Acceptance tests reproducing QA round 1 failures."""
import json
import socket

import pytest

from helpers import assert_error, asst, create, doc, step

MAX_PAYLOAD = 5 * 1024 * 1024


def _read_response(sock):
    """Read one HTTP response (headers + Content-Length body) from a raw socket."""
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(65536)
        if not chunk:
            break
        buf += chunk
    head, _, body = buf.partition(b"\r\n\r\n")
    lines = head.decode("iso-8859-1").split("\r\n")
    status = int(lines[0].split()[1])
    headers = {}
    for line in lines[1:]:
        k, _, v = line.partition(":")
        headers[k.strip().lower()] = v.strip()
    length = int(headers.get("content-length", "0"))
    while len(body) < length:
        chunk = sock.recv(65536)
        if not chunk:
            break
        body += chunk
    return status, headers, body[:length]


def test_payload_too_large_rejected_from_declared_length(server):
    """A >5MB Content-Length must get a 413 promptly, without the server waiting
    for the whole (possibly never sent) body."""
    declared = MAX_PAYLOAD + 1024
    sock = socket.create_connection(("127.0.0.1", server["port"]), timeout=10)
    try:
        sock.sendall((
            "POST /trajectories HTTP/1.1\r\n"
            "Host: 127.0.0.1\r\n"
            "Content-Type: application/json\r\n"
            f"Content-Length: {declared}\r\n"
            "\r\n"
        ).encode("ascii") + b'{"date": "')
        try:
            status, headers, body = _read_response(sock)
        except socket.timeout:
            pytest.fail("server did not answer a >5MB request within 10s")
    finally:
        sock.close()
    assert status == 413
    assert headers.get("content-type", "").replace(" ", "").lower() == \
        "application/json;charset=utf-8"
    err = json.loads(body.decode("utf-8"))["error"]
    assert err["code"] == "PAYLOAD_TOO_LARGE"
    assert err["field_path"] is None
    assert isinstance(err["message"], str) and err["message"]


def test_server_still_serves_after_payload_too_large(server, client):
    sock = socket.create_connection(("127.0.0.1", server["port"]), timeout=10)
    try:
        sock.sendall((
            "POST /trajectories HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            "Content-Type: application/json\r\n"
            f"Content-Length: {MAX_PAYLOAD + 1}\r\n\r\n"
        ).encode("ascii"))
        try:
            status, _, _ = _read_response(sock)
        except socket.timeout:
            pytest.fail("server did not answer a >5MB request within 10s")
    finally:
        sock.close()
    assert status == 413
    r = client.get("/trajectories?task=after_413_nothing")
    assert r.status == 200


@pytest.mark.parametrize("traj", [
    [asst(10, 0.5)],
], ids=["only_assistant"])  # cp3 QA round 3: [user, assistant] shapes are valid
def test_create_requires_assistant_before_end(client, traj):
    """A trajectory whose only assistant step is its last step is rejected.
    (Corrected in cp3 QA round 2: no-assistant trajectories are valid and
    [user, assistant] shapes are rejected.)"""
    r = client.post("/trajectories", doc("asst_before_end_bad", trajectory=traj))
    assert_error(r, 400, "INVALID_INPUT")
    listed = client.get("/trajectories?task=asst_before_end_bad")
    assert listed.json == {"items": [], "next_cursor": None}


# Corrected in cp4 QA round 2: [assistant, environment] removed from the valid
# cases. It was never QA-confirmed, and the still-failing "create requires
# assistant before end" scenario means a trajectory starting with an assistant
# step must be rejected (see test_qa_cp4_round2.py).
@pytest.mark.parametrize("traj", [
    [step("user", "q"), asst(10, 0.5), step("environment", "ok")],
    [step("user", "q"), asst(10, 0.5), asst(12, 0.6)],
    [step("user", "q"), step("environment", "e")],
    [step("user", "q"), asst(10, 0.5)],
    [step("system", "s"), step("user", "q"), asst(10, 0.5)],
], ids=["user_assistant_env", "two_assistants_last_at_end", "no_assistant",
        "user_then_assistant", "system_user_assistant"])
def test_create_assistant_before_end_valid_cases(client, traj):
    create(client, doc("asst_before_end_ok", trajectory=traj))
