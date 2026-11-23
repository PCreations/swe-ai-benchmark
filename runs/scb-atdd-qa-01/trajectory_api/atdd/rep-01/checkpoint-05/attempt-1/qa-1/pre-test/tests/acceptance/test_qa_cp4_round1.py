"""Checkpoint 4, QA round 1.

QA failures (59 scenarios) all report: "environment_version is required but
missing" on a dict shaped like the create response ({'id', 'date', 'task',
'environment', ...}). The spec says the ``environment_version`` field is
"always present in responses"; the delivered code omits it from the
POST /trajectories (create) and POST /trajectories/{id}/fork 201 responses.
"""
from helpers import asst, create, doc, step

from test_tools import G_XML, ifm, traj_with, upload_ok


def test_create_response_has_null_environment_version_without_grammar(client):
    r = client.post("/trajectories", doc("qa4_nogrammar", environment="qa4-none",
                                         trajectory=traj_with("<call a>1</call>")))
    assert r.status == 201, (r.status, r.json)
    assert "environment_version" in r.json
    assert r.json["environment_version"] is None


def test_create_response_has_active_environment_version(client):
    env = "qa4-active"
    upload_ok(client, env, G_XML, activate=True)
    r = client.post("/trajectories", doc("qa4_active", environment=env,
                                         trajectory=traj_with("<call a>1</call>")))
    assert r.status == 201, (r.status, r.json)
    assert "environment_version" in r.json
    assert r.json["environment_version"] == 1


def test_create_response_null_when_only_inactive_grammar(client):
    env = "qa4-inactive"
    upload_ok(client, env, G_XML, activate=False)
    r = client.post("/trajectories", doc("qa4_inactive", environment=env,
                                         trajectory=traj_with("<call a>1</call>")))
    assert r.status == 201, (r.status, r.json)
    assert "environment_version" in r.json
    assert r.json["environment_version"] is None


def test_fork_response_has_environment_version(client):
    env = "qa4-fork"
    upload_ok(client, env, G_XML, activate=True)
    parent = create(client, doc("qa4_fork", environment=env,
                                trajectory=traj_with("<call a>1</call>")))
    r = client.post(f"/trajectories/{parent['id']}/fork",
                    {"up_to_step": 1, "status": "in_progress"}, headers=ifm(1))
    assert r.status == 201, (r.status, r.json)
    assert "environment_version" in r.json
    assert r.json["environment_version"] == 1
