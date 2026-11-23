"""Checkpoint 4, QA round 2.

- activate_reparse_only_matching_env / activate_triggers_reparse_env_version /
  trajectory_no_grammar_env_version_null: "environment is required but missing"
  on the GET /trajectories/{id} body ({'id', 'status', 'rev', 'lineage', ...}).
  The trajectory read must expose the trajectory's ``environment`` at top level
  (next to ``environment_version``, which refers to it).
- invalid_grammar_missing_nonterminals: 422 INVALID_GRAMMAR must carry
  ``field_path: null`` (QA got 'grammar').
- [cp1/cp2 regressions] "create requires assistant before end" (got 201,
  expected 400) and finalize_rejects_assistant_at_end (got 200, expected 422)
  still fail when only a lone [assistant] trajectory is rejected. Earlier QA
  rounds established that finalized trajectories without assistant steps and
  [user, assistant]-like shapes are accepted, so the remaining rejected shape is
  a trajectory whose first step is an assistant step (no step precedes the
  assistant reply), e.g. [assistant, environment].
"""
import pytest

from helpers import assert_error, asst, create, doc, step

from test_tools import G_XML, ifm, traj_with, upload_ok


# ------------------------------------------------ top-level environment on GET

def test_get_exposes_environment_without_grammar(client):
    c = create(client, doc("qa4r2_noenv", environment="qa4r2-none",
                           trajectory=traj_with("<call a>1</call>")))
    g = client.get(f"/trajectories/{c['id']}")
    assert g.status == 200
    assert g.json.get("environment") == "qa4r2-none", g.json
    assert g.json["environment_version"] is None


def test_get_exposes_environment_after_activation(client):
    env = "qa4r2-act"
    c = create(client, doc("qa4r2_act", environment=env,
                           trajectory=traj_with("<call a>1</call>")))
    other = create(client, doc("qa4r2_act", environment="qa4r2-other",
                               trajectory=traj_with("<call a>1</call>")))
    upload_ok(client, env, G_XML, activate=True)
    g = client.get(f"/trajectories/{c['id']}")
    assert g.json.get("environment") == env, g.json
    assert g.json["environment_version"] == 1
    g2 = client.get(f"/trajectories/{other['id']}")
    assert g2.json.get("environment") == "qa4r2-other", g2.json
    assert g2.json["environment_version"] is None


# ------------------------------------------------ INVALID_GRAMMAR field_path

@pytest.mark.parametrize("grammar", [
    'TOOL_CALL = "<", TOOL_NAME, ">";\nTOOL_NAME = "a";\n',
    'TOOL_CALL = "<", TOOL_ARGS, ">";\nTOOL_ARGS = "a";\n',
    'TOOL_NAME = "a";\nTOOL_ARGS = "b";\n',
], ids=["no_args", "no_name", "no_call"])
def test_invalid_grammar_missing_nonterminals_field_path_null(client, grammar):
    r = client.post("/environments/qa4r2-gram/versions", {"grammar": grammar})
    assert_error(r, 422, "INVALID_GRAMMAR", None)


# ------------------------------------------------ assistant before end

# Removed in cp4 QA round 3: tests asserting that trajectories opening with an
# assistant step ([assistant, environment], [assistant, user]) are rejected.
# The round-2 rule they encoded broke create_equal_totals_valid and the
# non-assistant tool extraction scenarios (400, expected 201), and the two
# scenarios it targeted still failed, so the inference was wrong. The opposite
# expectations live in test_qa_cp4_round3.py.
