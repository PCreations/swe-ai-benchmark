"""Checkpoint 5, QA round 1.

- create_trajectory_with_tool_execution / fetch_file_snapshot /
  get_trajectory_with_execution_data: QA got a 201 where it expected 200, and
  fetch_file_not_found got 409 NOT_EXECUTED where it expected 404. That matches
  what happens when a client sends a body with the activate request (e.g. ``{}``
  as JSON) over a persistent HTTP/1.1 connection. The server answers activate
  without reading the body, and the leftover bytes corrupt the next request on
  that connection, so later responses are misread or lost. The activation must
  work, and the connection must stay in sync, when activate carries a body.
- toolpack_too_large: an archive over 10 MB got 400; QA expects 413.
- [cp1/cp2 regressions] "create requires assistant before end" (201, expected
  400) and finalize_rejects_assistant_at_end (200, expected 422). The rule that
  passed these scenarios in earlier rounds (cp3 round 2 and cp4 round 2 deliveries) had
  two parts: no environment step before the first assistant step, and a user
  step before it. Only rejecting a lone [assistant] fails them. The
  scenarios QA confirmed as valid (equal totals, non-assistant tool steps)
  broke the round-2 rule. Of that rule's two parts, the environment clause
  explains both outcomes ("assistant before end": the environment step ends the
  episode). So the rejected shape tested here is an environment step before the
  first assistant step, e.g. [user, environment, assistant].
"""
import http.client
import json

import pytest

from helpers import assert_error, asst, create, doc, step

from test_toolpacks import G_SPEC, call, full_pack, raw_request, traj, upload_tp

MAX_ARCHIVE = 10 * 1024 * 1024


# ------------------------------------------------ activate with a body (keep-alive)

class Conn:
    def __init__(self, client):
        self.c = http.client.HTTPConnection(client.host, client.port, timeout=20)

    def req(self, method, path, body=None, ctype="application/json"):
        headers = {}
        if body is not None:
            headers["Content-Type"] = ctype
            if not isinstance(body, (bytes, bytearray)):
                body = json.dumps(body).encode("utf-8")
        self.c.request(method, path, body=body, headers=headers)
        r = self.c.getresponse()
        data = r.read()
        return r.status, r.getheader("Content-Type") or "", data

    def close(self):
        self.c.close()


@pytest.mark.parametrize("act_body", [b"{}", b'{"activate": true}'],
                         ids=["empty_object", "object"])
def test_activate_with_body_on_keepalive_connection(client, act_body):
    env = "qa5r1-ka-" + str(len(act_body))
    conn = Conn(client)
    try:
        s, _, b = conn.req("POST", f"/environments/{env}/versions",
                           {"grammar": G_SPEC, "activate": True})
        assert s == 201, (s, b)
        data, _ = full_pack()
        s, _, b = conn.req("POST", f"/environments/{env}/toolpacks", data, "application/zip")
        assert s == 201, (s, b)
        s, _, b = conn.req("POST", f"/environments/{env}/toolpacks/1/activate", act_body)
        assert s == 200, (s, b)
        assert json.loads(b)["active_version"] == 1

        s, _, b = conn.req("GET", f"/environments/{env}/toolpacks")
        assert s == 200, (s, b)
        assert json.loads(b)["active_version"] == 1

        t = traj(call("write_result", "file=answer.txt;value=4"))
        s, _, b = conn.req("POST", "/trajectories",
                           doc("qa5r1_ka", environment=env, trajectory=t))
        assert s == 201, (s, b)
        tid = json.loads(b)["id"]

        s, _, b = conn.req("GET", f"/trajectories/{tid}")
        assert s == 200, (s, b)
        d = json.loads(b)["derived"]
        assert d["wd"]["active_toolpack_version"] == 1
        assert [x["status"] for x in d["exec_log"]] == ["ok"]
        assert d["wd"]["step_states"][0]["files"] == [{"path": "answer.txt", "bytes": 2}]

        s, ct, b = conn.req("GET", f"/trajectories/{tid}/files?step_index=1&path=answer.txt")
        assert s == 200, (s, b)
        assert ct.startswith("application/octet-stream") and b == b"4\n"

        s, _, b = conn.req("GET", f"/trajectories/{tid}/files?step_index=1&path=missing.txt")
        assert s == 404, (s, b)
        assert json.loads(b)["error"]["code"] == "NOT_FOUND"
    finally:
        conn.close()


def test_activate_with_body_separate_connections(client):
    env = "qa5r1-body-sep"
    r = client.post(f"/environments/{env}/versions", {"grammar": G_SPEC, "activate": True})
    assert r.status == 201
    data, _ = full_pack()
    status, body = upload_tp(client, env, data)
    assert status == 201, (status, body)
    r = client.post(f"/environments/{env}/toolpacks/1/activate", {})
    assert r.status == 200, (r.status, r.json)
    c = create(client, doc("qa5r1_sep", environment=env,
                           trajectory=traj(call("write_result", "file=a.txt;value=1"))))
    status, _, b = raw_request(client, "GET",
                               f"/trajectories/{c['id']}/files?step_index=1&path=nope.txt")
    assert status == 404, (status, b)


# ------------------------------------------------ toolpack too large

def test_toolpack_too_large_413(client):
    env = "qa5r1-big"
    data = b"PK\x03\x04" + b"\0" * (MAX_ARCHIVE + 1 - 4)
    status, _, body = raw_request(client, "POST", f"/environments/{env}/toolpacks",
                                  data, {"Content-Type": "application/zip"})
    assert status == 413, (status, body[:200])
    err = json.loads(body)["error"]
    assert isinstance(err["code"], str) and err["code"]
    r = client.get(f"/environments/{env}/toolpacks")
    assert r.status == 200
    assert r.json["items"] == [] and r.json["active_version"] is None


# ------------------------------------------------ assistant before end

ENV_BEFORE_ASSISTANT = {
    "user_env_assistant": [step("user", "q"), step("environment", "e"), asst(10, 0.5)],
    "env_assistant": [step("environment", "e"), asst(10, 0.5)],
}
NAMES = sorted(ENV_BEFORE_ASSISTANT)


def ifm(rev):
    return {"If-Match": f'W/"{rev}"', "Content-Type": "application/json"}


# Corrected in cp5 QA round 2: rejecting an environment step before the first
# assistant step made the QA cp4 scenarios extraction_non_assistant_no_tools /
# hidden_create_non_assistant_tools fail (400, expected 201), and it did not fix
# "create requires assistant before end". These shapes are valid; the rejected
# shape is covered in test_qa_cp5_round2.py.
@pytest.mark.parametrize("name", NAMES)
def test_create_requires_assistant_before_environment_end(client, name):
    task = f"qa5r1_abe_{name}"
    create(client, doc(task, trajectory=ENV_BEFORE_ASSISTANT[name]))
    assert len(client.get(f"/trajectories?task={task}").json["items"]) == 1


@pytest.mark.parametrize("name", NAMES)
def test_finalize_rejects_env_before_assistant(client, name):
    d = doc(f"qa5r1_fin_{name}", trajectory=ENV_BEFORE_ASSISTANT[name])
    d["status"] = "in_progress"
    tid = create(client, d)["id"]
    r = client.post(f"/trajectories/{tid}/finalize", {"metrics": {}}, headers=ifm(1))
    assert r.status == 200, (r.status, r.json)
    g = client.get(f"/trajectories/{tid}").json
    assert g["status"] == "finalized" and g["rev"] == 2
