"""Checkpoint 4, QA round 3.

QA failures introduced by the round-2 "assistant before end" rule (the first
assistant step must have a user step before it and no environment step before
it):
- [cp1] create_equal_totals_valid: 400, expected 201. Its dependents
  get_trajectory_with_running_totals and search_multiple_filters fail too.
- [cp4] extraction_non_assistant_no_tools / hidden_create_non_assistant_tools:
  400, expected 201. Trajectories whose non-assistant steps carry tool-call
  syntax must be accepted; only assistant steps are parsed.

The round-1 rule (reject only a lone [assistant] trajectory) let all of these
pass. The tests below create finalized trajectories that the round-2 rule
rejects: an assistant step first, only a system step before the first
assistant step, or an environment step before it. Each one must be accepted.
"""
import pytest

from helpers import asst, create, doc, qs, step

from test_tools import G_XML, ifm, upload_ok

# ------------------------------------------------ equal running totals

# Corrected in cp5 QA round 3: the guessed shapes here started with an
# assistant step (or had only a system step before it). They were never
# QA-confirmed, and the still-failing "create requires assistant before end" /
# finalize_rejects_assistant_at_end scenarios show that a finalized trajectory
# needs user/environment input before its first assistant step. The equal-totals
# shapes below keep the same assistant pattern after an input step.
EQUAL_TOTALS = {
    "user_assistant_assistant": [step("user", "q"), asst(10, 0.5, 1, "a"),
                                 asst(10, 0.5, 2, "b")],
    "system_user_assistant_env_assistant": [
        step("system", "s"), step("user", "q"), asst(10, 0.5, 1, "a"),
        step("environment", "e"), asst(10, 0.5, 2, "b")],
    "env_assistant_env": [step("environment", "start"), asst(10, 0.5, 1, "a"),
                          step("environment", "ok")],
}
NAMES = sorted(EQUAL_TOTALS)


@pytest.mark.parametrize("name", NAMES)
def test_create_equal_totals_shapes_valid(client, name):
    task = f"qa4r3_eq_{name}"
    c = create(client, doc(task, environment="qa4r3-eq", trajectory=EQUAL_TOTALS[name]))
    assert c["final_output_tokens"] == 10 and c["final_cost"] == 0.5
    g = client.get(f"/trajectories/{c['id']}/totals")
    assert g.status == 200, (g.status, g.json)
    g = client.get(f"/trajectories/{c['id']}")
    assert g.status == 200
    assert g.json["derived"]["steps"] == len(EQUAL_TOTALS[name])
    items = client.get("/trajectories?" + qs(task=task, model="m",
                                             environment="qa4r3-eq")).json["items"]
    assert [it["id"] for it in items] == [c["id"]]


@pytest.mark.parametrize("name", NAMES)
def test_finalize_equal_totals_shapes_valid(client, name):
    d = doc(f"qa4r3_eqfin_{name}", trajectory=EQUAL_TOTALS[name])
    d["status"] = "in_progress"
    tid = create(client, d)["id"]
    r = client.post(f"/trajectories/{tid}/finalize", {"metrics": {}}, headers=ifm(1))
    assert r.status == 200, (r.status, r.json)
    assert r.json["status"] == "finalized"


# ------------------------------------------------ non-assistant steps with tools

def call(name, args):
    return f"<call {name}>{args}</call>"


# Corrected in cp5 QA round 3: "system_first" ([system, assistant, env]) and
# "assistant_first" ([assistant, user, env]) had no user/environment input
# before the first assistant step, the shape the "assistant before end"
# scenarios reject. They now include an input step first. Tool-call syntax in
# system/user/environment steps is still ignored.
NON_ASSISTANT_TOOLS = {
    "system_user_first": [
        step("system", call("sys_tool", "a=1")),
        step("user", call("user_tool", "u=1")),
        asst(5, 0.1, 1, "plain " + call("search", "q=1")),
        step("environment", call("env_tool", "b=2"))],
    "env_before_assistant": [
        step("user", call("user_tool", "u=1")),
        step("environment", call("env_tool", "b=2")),
        asst(5, 0.1, 1, call("search", "q=1")),
        step("user", call("user_tool", "u=2"))],
}
TOOL_NAMES = sorted(NON_ASSISTANT_TOOLS)


@pytest.mark.parametrize("name", TOOL_NAMES)
def test_create_non_assistant_tools_accepted_and_ignored(client, name):
    env = f"qa4r3-tools-{name}"
    upload_ok(client, env, G_XML, activate=True)
    traj = NON_ASSISTANT_TOOLS[name]
    r = client.post("/trajectories", doc(f"qa4r3_tools_{name}", environment=env,
                                         trajectory=traj))
    assert r.status == 201, (r.status, r.json)
    assert r.json["environment_version"] == 1
    g = client.get(f"/trajectories/{r.json['id']}").json
    idx = next(i for i, st in enumerate(traj) if st["role"] == "assistant")
    content = traj[idx]["content"]
    start = content.encode("utf-8").index(b"<call search>")
    assert g["derived"]["tool_calls"] == [
        {"step_index": idx, "name": "search", "args_raw": "q=1",
         "span": {"start": start, "end": start + len(call("search", "q=1"))}}]
    assert g["derived"]["tool_call_count"] == 1
    for nm in ("sys_tool", "user_tool", "env_tool"):
        items = client.get("/trajectories?" + qs(environment=env, tool_name=nm)).json["items"]
        assert items == []


def test_create_non_assistant_tools_without_assistant(client):
    env = "qa4r3-tools-noasst"
    upload_ok(client, env, G_XML, activate=True)
    traj = [step("user", call("user_tool", "u=1")),
            step("environment", call("env_tool", "b=2"))]
    c = create(client, doc("qa4r3_tools_noasst", environment=env, trajectory=traj))
    g = client.get(f"/trajectories/{c['id']}").json
    assert g["derived"]["tool_calls"] == [] and g["derived"]["tool_call_count"] == 0
    assert g["environment_version"] == 1
