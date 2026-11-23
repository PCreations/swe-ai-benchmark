"""Checkpoint 5, QA round 2.

- [cp4] extraction_non_assistant_no_tools / hidden_create_non_assistant_tools
  (400, expected 201). The round-1 rule rejects finalized trajectories that
  have an environment step before the first assistant step. That rule broke
  these scenarios, so the shape must be accepted. test_qa_cp5_round1.py tested
  the opposite and has been corrected.
- [cp1/cp2] "create requires assistant before end" (201, expected 400) and
  finalize_rejects_assistant_at_end (200, expected 422). Shapes QA has accepted
  so far: [assistant, ...] followed by other steps, [system, assistant, env],
  [user, assistant], no-assistant trajectories, and now
  [user|env, environment, assistant, ...]. The rule that passed these scenarios
  in earlier rounds also rejected the remaining case: the single assistant step
  is the last step and only system steps come before it (no user/environment
  input before the reply), e.g. [system, assistant].
- create_trajectory_with_tool_execution / get_trajectory_with_execution_data /
  fetch_file_snapshot (a 201 read where 200 was expected) and
  fetch_file_not_found (409 NOT_EXECUTED instead of 404). The server got the
  activation wrong, and responses on the connection fell out of sync. Round 1
  covered bodies with a Content-Length. The server still ignores
  ``Transfer-Encoding: chunked`` request bodies (HTTP/1.1 clients use them when
  streaming), so the chunk bytes are read as the next request. Chunked bodies on
  activate / create / upload must be honoured on a keep-alive connection.
"""
import json
import socket

import pytest

from helpers import assert_error, asst, create, doc, step
from test_toolpacks import G_SPEC, call, full_pack, traj


def ifm(rev):
    return {"If-Match": f'W/"{rev}"', "Content-Type": "application/json"}


# ------------------------------------------------ environment before first assistant is valid

ENV_FIRST = {
    "user_env_assistant": [step("user", "q"), step("environment", "e <x>"), asst(10, 0.5)],
    "env_assistant_user": [step("environment", "e"), asst(10, 0.5), step("user", "thanks")],
    "user_env_assistant_env": [step("user", "q"), step("environment", "e"),
                               asst(10, 0.5), step("environment", "done")],
}


@pytest.mark.parametrize("name", sorted(ENV_FIRST))
def test_create_env_before_assistant_accepted(client, name):
    c = create(client, doc(f"qa5r2_envfirst_{name}", trajectory=ENV_FIRST[name]))
    g = client.get(f"/trajectories/{c['id']}")
    assert g.status == 200 and g.json["status"] == "finalized"


@pytest.mark.parametrize("name", sorted(ENV_FIRST))
def test_finalize_env_before_assistant_accepted(client, name):
    d = doc(f"qa5r2_envfin_{name}", trajectory=ENV_FIRST[name])
    d["status"] = "in_progress"
    tid = create(client, d)["id"]
    r = client.post(f"/trajectories/{tid}/finalize", {"metrics": {}}, headers=ifm(1))
    assert r.status == 200, (r.status, r.json)


def test_create_env_tool_syntax_before_assistant_only_assistant_parsed(client):
    env = "qa5r2-envtools"
    r = client.post(f"/environments/{env}/versions", {"grammar": G_SPEC, "activate": True})
    assert r.status == 201, (r.status, r.json)
    t = [step("user", call("user_tool", "u=1")),
         step("environment", call("env_tool", "e=1")),
         asst(10, 0.5, 1, call("search", "q=1"))]
    c = create(client, doc("qa5r2_envtools", environment=env, trajectory=t))
    g = client.get(f"/trajectories/{c['id']}").json["derived"]
    assert [(x["step_index"], x["name"]) for x in g["tool_calls"]] == [(2, "search")]


# ------------------------------------------------ assistant reply with no input before it

NO_INPUT = {
    "system_assistant": [step("system", "s"), asst(10, 0.5)],
    "system_system_assistant": [step("system", "s"), step("system", "t"), asst(10, 0.5)],
}


@pytest.mark.parametrize("name", sorted(NO_INPUT))
def test_create_rejects_reply_without_input(client, name):
    task = f"qa5r2_noin_{name}"
    r = client.post("/trajectories", doc(task, trajectory=NO_INPUT[name]))
    assert_error(r, 400, "INVALID_INPUT")
    assert client.get(f"/trajectories?task={task}").json["items"] == []


@pytest.mark.parametrize("name", sorted(NO_INPUT))
def test_finalize_rejects_reply_without_input(client, name):
    d = doc(f"qa5r2_noinfin_{name}", trajectory=NO_INPUT[name])
    d["status"] = "in_progress"
    tid = create(client, d)["id"]
    r = client.post(f"/trajectories/{tid}/finalize", {"metrics": {}}, headers=ifm(1))
    assert_error(r, 422, "VALIDATION_FAILED")
    g = client.get(f"/trajectories/{tid}").json
    assert g["status"] == "in_progress" and g["rev"] == 1


# ------------------------------------------------ chunked request bodies on keep-alive

def _read_response(sock):
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(65536)
        if not chunk:
            raise AssertionError(f"connection closed; got {buf[:200]!r}")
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
    assert len(body) == length, "extra or missing response bytes"
    return status, headers, body


def _send(sock, method, path, body=None, ctype="application/json", chunked=False):
    head = f"{method} {path} HTTP/1.1\r\nHost: test\r\n"
    data = b""
    if body is not None:
        head += f"Content-Type: {ctype}\r\n"
        if chunked:
            head += "Transfer-Encoding: chunked\r\n"
            parts = [body[i:i + 1000] for i in range(0, len(body), 1000)]
            data = b"".join(f"{len(p):x}\r\n".encode() + p + b"\r\n" for p in parts)
            data += b"0\r\n\r\n"
        else:
            head += f"Content-Length: {len(body)}\r\n"
            data = body
    else:
        head += "Content-Length: 0\r\n"
    sock.sendall(head.encode("ascii") + b"\r\n" + data)
    return _read_response(sock)


@pytest.mark.parametrize("chunk_upload", [False, True], ids=["plain_upload", "chunked_upload"])
def test_chunked_bodies_keepalive_tool_execution_flow(server, chunk_upload):
    env = f"qa5r2-chunk-{int(chunk_upload)}"
    sock = socket.create_connection(("127.0.0.1", server["port"]), timeout=20)
    try:
        s, _, b = _send(sock, "POST", f"/environments/{env}/versions",
                        json.dumps({"grammar": G_SPEC, "activate": True}).encode())
        assert s == 201, (s, b)
        data, _ = full_pack()
        s, _, b = _send(sock, "POST", f"/environments/{env}/toolpacks", data,
                        "application/zip", chunked=chunk_upload)
        assert s == 201, (s, b)
        assert json.loads(b)["archive_len"] == len(data)
        s, _, b = _send(sock, "POST", f"/environments/{env}/toolpacks/1/activate", b"{}",
                        chunked=True)
        assert s == 200, (s, b)
        assert json.loads(b)["active_version"] == 1

        d = doc("qa5r2_chunk", environment=env,
                trajectory=traj(call("write_result", "file=answer.txt;value=4")))
        s, _, b = _send(sock, "POST", "/trajectories", json.dumps(d).encode(), chunked=True)
        assert s == 201, (s, b)
        tid = json.loads(b)["id"]

        s, _, b = _send(sock, "GET", f"/trajectories/{tid}")
        assert s == 200, (s, b)
        dv = json.loads(b)["derived"]
        assert dv["wd"]["active_toolpack_version"] == 1
        assert [x["status"] for x in dv["exec_log"]] == ["ok"]

        s, h, b = _send(sock, "GET", f"/trajectories/{tid}/files?step_index=1&path=answer.txt")
        assert s == 200 and b == b"4\n", (s, b)
        assert h["content-type"].startswith("application/octet-stream")
        s, _, b = _send(sock, "GET", f"/trajectories/{tid}/files?step_index=1&path=nope.txt")
        assert s == 404, (s, b)
        assert json.loads(b)["error"]["code"] == "NOT_FOUND"
    finally:
        sock.close()
