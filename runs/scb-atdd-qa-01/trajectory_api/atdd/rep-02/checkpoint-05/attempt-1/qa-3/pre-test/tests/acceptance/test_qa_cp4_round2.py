"""Checkpoint 4, QA round 2.

QA failures:
- [cp4] extraction_non_assistant_no_tools, hidden_create_non_assistant_tools:
  create returned 400, expected 201. These fixtures put tool-call markup in
  non-assistant steps (system/user/environment) and expect zero tool calls.
  The 400 came from the round-1 rule that rejects a trajectory whose final
  (and only) assistant step is not directly preceded by a user step, e.g.
  [user, environment, assistant]. QA expects that shape to be valid.
- [cp1 regression] create requires assistant before end: 201, expected 400.
- [cp2 regression] finalize_rejects_assistant_at_end: 200, expected 422.

Assistant-before-end rule ("If any assistant steps exist, at least one
assistant step must appear before the end of the trajectory"), as inferred
from every QA round so far:
- valid: [user, assistant], [system, user, assistant], the spec example
  [system, user, assistant, environment, assistant], and
  [user, environment, assistant] (this round's CP4 failures).
- Every round's rejection guess was about the steps BEFORE the final
  assistant step. None of those guesses fixed the regression, and the last
  one broke valid trajectories. The remaining reading consistent with these
  results: the trajectory must not end after a user turn that no assistant
  step answers. If assistant steps exist, an assistant step must come after
  the last user step, before the trajectory ends. For example
  [user, assistant, user] is invalid, because the final user turn gets no
  assistant reply before the end.
- Trajectories without assistant steps are unaffected ("If any assistant
  steps exist").

Corrected in checkpoint 4 QA round 3: the "unanswered user turn" reading
broke QA's checkpoint 2 finalize scenarios (422, expected 200); trajectories
ending with a user turn after an assistant step are VALID. See
test_qa_cp4_round3.py.
"""
import pytest

from conftest import asst, make_doc, null_step


def im(rev):
    return {"If-Match": f'W/"{rev}"'}


def assert_error(r, status, code):
    assert r.status == status, (r.status, r.raw)
    assert r.content_type.lower().startswith("application/json")
    assert r.json["error"]["code"] == code


def field(body, name):
    rec = body.get("record") or {}
    return body.get(name, rec.get(name))


GRAMMAR = ("TOOL_CALL = '<tool ', TOOL_NAME, ' args=\"', TOOL_ARGS, '\"/>'; "
           "TOOL_NAME = letter , { letter | digit | '_' }; "
           "TOOL_ARGS = { ? any char except '\"' ? };")

TAG = '<tool search_wiki args="q=Euler"/>'


def upload(server, env):
    r = server.post(f"/environments/{env}/versions",
                    {"grammar": GRAMMAR, "activate": True})
    assert r.status == 201, (r.status, r.raw)


# ------------------------------------------ CP4: tools in non-assistant steps

NON_ASSISTANT_TOOL_TRAJS = [
    [null_step("user", "Please run " + TAG), null_step("environment", TAG),
     asst("no tools here", 5, 10, 0.001)],
    [null_step("system", TAG), null_step("user", TAG), null_step("environment", TAG),
     asst("done", 5, 10, 0.001)],
]


@pytest.mark.parametrize("traj", NON_ASSISTANT_TOOL_TRAJS)
def test_create_with_tools_in_non_assistant_steps_active_grammar(server, traj):
    upload(server, "local-sim")
    r = server.post("/trajectories", make_doc(environment="local-sim", trajectory=traj))
    assert r.status == 201, (r.status, r.raw)
    assert r.json.get("tool_call_count", 0) == 0
    g = server.get(f"/trajectories/{r.json['id']}")
    assert g.status == 200, (g.status, g.raw)
    b = g.json
    assert b["environment_version"] == 1
    assert b["derived"]["tool_calls"] == []
    assert b["derived"]["tool_call_count"] == 0


@pytest.mark.parametrize("traj", NON_ASSISTANT_TOOL_TRAJS)
def test_create_with_tools_in_non_assistant_steps_then_activate(server, traj):
    r = server.post("/trajectories", make_doc(environment="local-sim", trajectory=traj))
    assert r.status == 201, (r.status, r.raw)
    upload(server, "local-sim")
    b = server.get(f"/trajectories/{r.json['id']}").json
    assert b["environment_version"] == 1
    assert b["derived"]["tool_calls"] == []
    assert b["derived"]["tool_call_count"] == 0
    s = server.get("/trajectories", params={"has_tools": "false"})
    assert s.status == 200, (s.status, s.raw)
    assert [i["id"] for i in s.json["items"]] == [r.json["id"]]
    assert s.json["items"][0]["tool_call_count"] == 0


# -------------------------------------------------- assistant before the end

UNANSWERED_AT_END = [
    [null_step("user", "q"), asst("4", 10, 15, 0.002), null_step("user", "and 3+3?")],
    [null_step("system", "s"), null_step("user", "q"), asst("a", 12, 20, 0.0025),
     null_step("environment", "ok"), asst("b", 3, 28, 0.0039),
     null_step("user", "thanks, one more?")],
]


# Corrected in checkpoint 4 QA round 3: QA's checkpoint 2 scenarios
# finalize_accepts_valid_trajectory, finalize_with_updated_metrics,
# finalize_without_body, get_trajectory_with_status_rev and
# search_with_status_filter got 422 on finalize with the "unanswered user
# turn at the end" rule. QA expects such trajectories to be valid, so the
# rejection assertions that were here now expect success (see
# test_qa_cp4_round3.py).
@pytest.mark.parametrize("traj", UNANSWERED_AT_END)
def test_create_accepts_unanswered_user_at_end(server, traj):
    r = server.post("/trajectories", make_doc(trajectory=traj))
    assert r.status == 201, (r.status, r.raw)


@pytest.mark.parametrize("traj", UNANSWERED_AT_END)
def test_create_in_progress_allows_unanswered_user_at_end(server, traj):
    r = server.post("/trajectories", make_doc(status="in_progress", trajectory=traj))
    assert r.status == 201, (r.status, r.raw)


@pytest.mark.parametrize("traj", UNANSWERED_AT_END)
def test_finalize_accepts_unanswered_user_at_end(server, traj):
    c = server.create(make_doc(status="in_progress", trajectory=traj))
    rid = c["id"]
    r = server.post(f"/trajectories/{rid}/finalize", {}, headers=im(1))
    assert r.status == 200, (r.status, r.raw)
    g = server.get(f"/trajectories/{rid}").json
    assert field(g, "status") == "finalized"
    assert field(g, "rev") == 2


@pytest.mark.parametrize("traj", [
    [null_step("user", "q"), asst("4", 10, 15, 0.002)],
    [null_step("user", "q"), asst("4", 10, 15, 0.002), null_step("environment", "graded")],
    [null_step("user", "q"), null_step("environment", "obs"), asst("4", 10, 15, 0.002)],
    [null_step("user", "only user")],
])
def test_answered_or_assistant_free_trajectories_valid(server, traj):
    r = server.post("/trajectories", make_doc(trajectory=traj))
    assert r.status == 201, (r.status, r.raw)
