"""Checkpoint 4, QA round 1.

QA failures:
- [cp4] activate_reparse_only_matching_env, activate_triggers_reparse_env_version,
  trajectory_no_grammar_env_version_null: "environment is required but
  missing" on the GET /trajectories/{id} body ({'id', 'status', 'rev',
  'lineage', ...}). The single-trajectory read must expose the trajectory's
  `environment` at the top level (next to `environment_version`), so clients
  can relate environment_version to the environment it refers to.
- [cp4] invalid_grammar_missing_nonterminals: error.field_path expected null,
  got "grammar". The spec's INVALID_GRAMMAR error is not tied to a field.
- [cp1 regression] create requires assistant before end: 201, expected 400.
- [cp2 regression] finalize_rejects_assistant_at_end: 200, expected 422.

Assistant-before-end rule: previous rounds show that
- [user, assistant] and [system, user, assistant] (assistant directly
  answering a user prompt) are VALID (cp2 QA round 3, cp3 QA round 2);
- the stricter rule "some assistant step at an index before the last step"
  made both regression scenarios pass, so QA's rejection fixture has its only
  assistant step at the end;
- [assistant], [system, assistant], [environment, assistant] are already
  rejected, yet the scenarios still fail.
Round 1 guessed that [user, environment, assistant] was the rejected shape.
Corrected in checkpoint 4 QA round 2: QA expects that shape to be valid
(see test_qa_cp4_round2.py).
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

TOOL_TRAJ = [
    null_step("user", "Look it up"),
    asst('Calling <tool search_wiki args="q=Euler"/> now', 5, 10, 0.001),
    null_step("environment", "result"),
    asst("Done", 3, 20, 0.002),
]


def upload(server, env, grammar=GRAMMAR, activate=True):
    r = server.post(f"/environments/{env}/versions",
                    {"grammar": grammar, "activate": activate})
    assert r.status == 201, (r.status, r.raw)
    return r.json


# ----------------------------------------------- environment in single read

def test_get_exposes_environment_without_grammar(server):
    c = server.create(make_doc(environment="no-grammar-env", trajectory=TOOL_TRAJ))
    g = server.get(f"/trajectories/{c['id']}")
    assert g.status == 200, (g.status, g.raw)
    b = g.json
    assert "environment" in b, b
    assert b["environment"] == "no-grammar-env"
    assert b["environment_version"] is None
    assert b["derived"]["tool_calls"] == []
    assert b["derived"]["tool_call_count"] == 0


def test_get_exposes_environment_after_activation(server):
    c = server.create(make_doc(environment="env-a", trajectory=TOOL_TRAJ))
    upload(server, "env-a")
    b = server.get(f"/trajectories/{c['id']}").json
    assert "environment" in b, b
    assert b["environment"] == "env-a"
    assert b["environment_version"] == 1
    assert b["derived"]["tool_call_count"] == 1
    assert b["derived"]["tool_calls"][0]["name"] == "search_wiki"
    assert b["derived"]["tool_calls"][0]["args_raw"] == "q=Euler"


def test_activation_reparses_only_matching_env_and_exposes_environment(server):
    a = server.create(make_doc(environment="env-a", trajectory=TOOL_TRAJ))
    other = server.create(make_doc(environment="env-b", trajectory=TOOL_TRAJ))
    upload(server, "env-a")
    ba = server.get(f"/trajectories/{a['id']}").json
    bb = server.get(f"/trajectories/{other['id']}").json
    assert ba.get("environment") == "env-a", ba
    assert bb.get("environment") == "env-b", bb
    assert ba["environment_version"] == 1
    assert bb["environment_version"] is None
    assert bb["derived"]["tool_call_count"] == 0


# ------------------------------------------------- INVALID_GRAMMAR field_path

@pytest.mark.parametrize("grammar", [
    "TOOL_CALL = 'x', TOOL_NAME; TOOL_NAME = letter;",
    "FOO = 'a';",
])
def test_invalid_grammar_missing_nonterminals_field_path_null(server, grammar):
    r = server.post("/environments/env-x/versions", {"grammar": grammar})
    assert_error(r, 422, "INVALID_GRAMMAR")
    assert r.json["error"]["field_path"] is None
    assert server.get("/environments/env-x/versions").status == 404


def test_unparseable_grammar_field_path_null(server):
    r = server.post("/environments/env-x/versions",
                    {"grammar": "TOOL_CALL = 'unterminated ;"})
    assert_error(r, 422, "INVALID_GRAMMAR")
    assert r.json["error"]["field_path"] is None


# ---------------------------------------------------- assistant before end

# Corrected in checkpoint 4 QA round 2: QA's hidden cases
# extraction_non_assistant_no_tools and hidden_create_non_assistant_tools got
# 400 on create after this round's change rejected trajectories where a
# non-user step sits between the user prompt and the final assistant step.
# QA expects them to be created (201), so the rejection tests that were here
# contradicted QA. They now assert acceptance; the rejection cases moved to
# test_qa_cp4_round2.py.
OBSERVATION_BEFORE_FINAL_ASSISTANT = [
    [null_step("user", "q"), null_step("environment", "obs"), asst("4", 10, 15, 0.002)],
    [null_step("system", "s"), null_step("user", "q"), null_step("environment", "obs"),
     asst("4", 10, 15, 0.002)],
]


@pytest.mark.parametrize("traj", OBSERVATION_BEFORE_FINAL_ASSISTANT)
def test_create_accepts_observation_before_final_assistant(server, traj):
    r = server.post("/trajectories", make_doc(trajectory=traj))
    assert r.status == 201, (r.status, r.raw)


@pytest.mark.parametrize("traj", OBSERVATION_BEFORE_FINAL_ASSISTANT)
def test_finalize_accepts_observation_before_final_assistant(server, traj):
    c = server.create(make_doc(status="in_progress", trajectory=traj))
    rid = c["id"]
    r = server.post(f"/trajectories/{rid}/finalize", {}, headers=im(1))
    assert r.status == 200, (r.status, r.raw)
    assert r.json["status"] == "finalized"
    assert r.json["rev"] == 2


@pytest.mark.parametrize("traj", [
    [null_step("user", "q"), asst("4", 10, 15, 0.002)],
    [null_step("system", "s"), null_step("user", "q"), asst("4", 10, 15, 0.002)],
    [null_step("user", "q"), asst("a", 1, 2, 0.001), null_step("environment", "e"),
     asst("b", 1, 3, 0.002)],
])
def test_assistant_answering_prompt_still_valid(server, traj):
    r = server.post("/trajectories", make_doc(trajectory=traj))
    assert r.status == 201, (r.status, r.raw)
