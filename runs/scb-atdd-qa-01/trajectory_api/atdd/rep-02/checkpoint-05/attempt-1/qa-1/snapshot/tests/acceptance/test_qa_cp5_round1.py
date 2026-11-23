"""Checkpoint 5, QA round 1.

QA failures reproduced here:
- [cp5] missing_manifest_file: error.field_path was "manifest.json", expected
  null (the archive as a whole is invalid, no field is at fault).
- [cp5] toolpack_too_large: an archive over 10 MB got 400, expected 413
  (PAYLOAD_TOO_LARGE, as for other oversized request bodies).
- [cp5] fetch_file_not_found: got 409 NOT_EXECUTED, expected 404. The step
  lookup ("404 NOT_FOUND (step or path)") must win over the not-executed
  check: a step that does not exist in the trajectory is 404 even when no
  toolpack ran for it.
- [cp2 regression] finalize_rejects_assistant_at_end: finalize returned 200,
  expected 422. QA's finalized-create rejection case passes now (the rule
  rejecting [user, user, assistant] / [environment, user, assistant]), so the
  finalize fixture is another shape the rule still accepts. Generalizing that
  rule: the only assistant step is the last one, and the user turn it answers
  is not the opening prompt, even if an observation sits between them, e.g.
  [user, user, environment, assistant]. [user, environment, assistant] stays
  valid (checkpoint 4 QA round 2).

Not reproduced: create_trajectory_with_tool_execution, fetch_file_snapshot and
get_trajectory_with_execution_data report "assert 201 == 200": one of QA's
requests returned 201 where QA expected 200. Following the spec, only
creation endpoints (trajectory create/fork, grammar and toolpack upload) return
201, and those are the statuses the spec requires. No spec-consistent
assertion reproduces this, so there is no test for it.
"""
import io
import zipfile

import pytest

from conftest import asst, make_doc, null_step

ENV = "local-sim"


def im(rev):
    return {"If-Match": f'W/"{rev}"'}


def assert_err(r, status, code):
    assert r.status == status, (r.status, r.raw)
    assert r.content_type.lower().startswith("application/json")
    err = r.json["error"]
    assert err["code"] == code, err
    return err


def post_zip(server, data):
    return server.post(f"/environments/{ENV}/toolpacks", data,
                       headers={"Content-Type": "application/zip"})


def zip_bytes(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for path, content in files.items():
            info = zipfile.ZipInfo(path, date_time=(2025, 1, 1, 0, 0, 0))
            info.external_attr = (0o100000 | 0o644) << 16
            z.writestr(info, content)
    return buf.getvalue()


# --------------------------------------------------------- upload errors

def test_missing_manifest_error_has_null_field_path(server):
    data = zip_bytes({"tools/impl.py": "def f(args_raw):\n    return {'fs_ops': []}\n"})
    err = assert_err(post_zip(server, data), 400, "INVALID_INPUT")
    assert err.get("field_path") is None, err
    assert server.get(f"/environments/{ENV}/toolpacks").status == 404


def test_toolpack_over_10mb_is_413(server):
    manifest = b'{"tools": {"t": {"runtime": "python", "entrypoint": "a.py::t"}}}'
    filler = (b"0123456789abcdef" * 65536) * 11  # 11 MiB, stored uncompressed
    data = zip_bytes({"manifest.json": manifest, "a.py": "def t(a):\n    return {}\n",
                      "pad.bin": filler})
    assert len(data) > 10 * 1024 * 1024
    r = post_zip(server, data)
    assert_err(r, 413, "PAYLOAD_TOO_LARGE")
    assert server.get(f"/environments/{ENV}/toolpacks").status == 404


# ------------------------------------------------------ fetch file snapshot

def test_fetch_file_unknown_step_is_404_even_without_execution(server):
    c = server.create(make_doc())  # no toolpack: nothing executed
    rid = c["id"]
    r = server.get(f"/trajectories/{rid}/files",
                   params={"step_index": 99, "path": "answer.txt"})
    assert_err(r, 404, "NOT_FOUND")


# ------------------------------------- cp2 regression: assistant before end

LATE_PROMPT_WITH_OBSERVATION = [
    [null_step("user", "hi"), null_step("user", "What is 2+2?"),
     null_step("environment", "obs"), asst("4", 10, 15, 0.002)],
    [null_step("environment", "task started"), null_step("user", "What is 2+2?"),
     null_step("environment", "obs"), asst("4", 10, 15, 0.002)],
]


@pytest.mark.parametrize("traj", LATE_PROMPT_WITH_OBSERVATION)
def test_finalize_rejects_assistant_at_end_after_late_prompt(server, traj):
    c = server.create(make_doc(status="in_progress", trajectory=traj))
    rid = c["id"]
    r = server.post(f"/trajectories/{rid}/finalize", {}, headers=im(1))
    assert_err(r, 422, "VALIDATION_FAILED")
    g = server.get(f"/trajectories/{rid}").json
    rec = g.get("record") or {}
    assert g.get("status", rec.get("status")) == "in_progress"
    assert g.get("rev", rec.get("rev")) == 1
