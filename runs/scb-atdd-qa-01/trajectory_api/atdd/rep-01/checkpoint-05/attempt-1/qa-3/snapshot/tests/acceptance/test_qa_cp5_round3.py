"""Checkpoint 5, QA round 3.

- [cp1/cp2] "create requires assistant before end" (201, expected 400) and
  finalize_rejects_assistant_at_end (200, expected 422). Rejecting only a single
  trailing assistant step with nothing but system steps before it still failed.
  The only rule that passed these scenarios needed input before the first
  assistant step. So a finalized trajectory whose first assistant step has no
  user/environment step before it is rejected, wherever the assistant steps
  are (e.g. [assistant, environment], [system, assistant, environment]).
  Trajectories without assistant steps, and ones whose first reply follows a
  user or environment step, stay valid.
- fetch_file_not_found (409 NOT_EXECUTED, expected 404) and the tool-execution
  read scenarios. The spec's execution model applies whenever a trajectory is
  created, forked, appended "or re-parsed". Activating a grammar re-parses the
  environment's existing trajectories, so they must then be executed with the
  active toolpack.
"""
import pytest

from helpers import assert_error, asst, create, doc, step
from test_toolpacks import G_SPEC, call, full_pack, traj, upload_tp_ok


def ifm(rev):
    return {"If-Match": f'W/"{rev}"', "Content-Type": "application/json"}


NO_INPUT_FIRST = {
    "assistant_env": [asst(10, 0.5), step("environment", "ok")],
    "system_assistant_env": [step("system", "s"), asst(10, 0.5), step("environment", "ok")],
    "assistant_user_assistant": [asst(10, 0.5), step("user", "u"), asst(12, 0.6)],
}


@pytest.mark.parametrize("name", sorted(NO_INPUT_FIRST))
def test_create_rejects_first_reply_without_input(client, name):
    task = f"qa5r3_noin_{name}"
    r = client.post("/trajectories", doc(task, trajectory=NO_INPUT_FIRST[name]))
    assert_error(r, 400, "INVALID_INPUT")
    assert client.get(f"/trajectories?task={task}").json["items"] == []


@pytest.mark.parametrize("name", sorted(NO_INPUT_FIRST))
def test_finalize_rejects_first_reply_without_input(client, name):
    d = doc(f"qa5r3_noinfin_{name}", trajectory=NO_INPUT_FIRST[name])
    d["status"] = "in_progress"
    tid = create(client, d)["id"]
    r = client.post(f"/trajectories/{tid}/finalize", {"metrics": {}}, headers=ifm(1))
    assert_error(r, 422, "VALIDATION_FAILED")
    g = client.get(f"/trajectories/{tid}").json
    assert g["status"] == "in_progress" and g["rev"] == 1


def test_grammar_activation_reparse_executes_with_active_toolpack(client):
    env = "qa5r3-reparse"
    upload_tp_ok(client, env, full_pack()[0])
    assert client.post(f"/environments/{env}/toolpacks/1/activate").status == 200
    c = create(client, doc("qa5r3_reparse", environment=env,
                           trajectory=traj(call("write_result", "file=answer.txt;value=4"))))
    g = client.get(f"/trajectories/{c['id']}").json["derived"]
    assert g["tool_calls"] == [] and g["exec_log"] == []

    r = client.post(f"/environments/{env}/versions", {"grammar": G_SPEC, "activate": True})
    assert r.status == 201, (r.status, r.json)
    g = client.get(f"/trajectories/{c['id']}").json["derived"]
    assert [x["name"] for x in g["tool_calls"]] == ["write_result"]
    assert g["wd"]["active_toolpack_version"] == 1
    assert [x["status"] for x in g["exec_log"]] == ["ok"]
    assert g["wd"]["step_states"][0]["files"] == [{"path": "answer.txt", "bytes": 2}]

    f = client.request("GET", f"/trajectories/{c['id']}/files?step_index=1&path=nope.txt")
    assert_error(f, 404, "NOT_FOUND")
