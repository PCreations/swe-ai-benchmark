"""Checkpoint 5, QA round 2.

QA failures addressed here:
- [cp2 regression] finalize_rejects_assistant_at_end: finalize returned 200,
  expected 422. The test-first phase guessed that a trajectory with NO
  assistant step must be rejected at finalization. Corrected in the
  implementation phase: that contradicts the specification, whose rule is
  conditional ("If any assistant steps exist, at least one assistant step must
  appear before the end of the trajectory"), and the existing tests
  test_mutable.py (finalizing [user] -> 200) and
  test_qa_cp4_round2.py::test_answered_or_assistant_free_trajectories_valid.
  The test below now asserts the spec behaviour: assistant-free trajectories
  are unaffected by the rule and can be finalized.
- [cp5] create_trajectory_with_tool_execution, fetch_file_snapshot,
  get_trajectory_with_execution_data ("assert 201 == 200") and
  fetch_file_not_found (409, expected 404): the end-to-end flow of spec
  examples 1-3 (upload -> activate -> create -> GET -> fetch file), checked
  with the exact statuses the spec gives for every request: activation and
  every read are 200, only creation endpoints are 201, and a missing path on
  an executed assistant step is 404 rather than 409 NOT_EXECUTED.
"""
import base64
import hashlib
import io
import zipfile

import pytest

from conftest import asst, make_doc, null_step

ENV = "local-sim"

MATH_PY = '''def write_result(args_raw: str):
    # args_raw: "file=out.txt;value=42"
    name = args_raw.split(";")[0].split("=")[1]
    val = args_raw.split(";")[1].split("=")[1]
    content = f"{val}\\n".encode("utf-8")
    import base64
    return {
        "fs_ops": [
            {"op": "write", "path": name, "content_b64": base64.b64encode(content).decode("ascii"), "mode": "0644"}
        ],
        "log": "ok"
    }
'''

MANIFEST = (b'{"tools": {"write_result": {"runtime": "python", '
            b'"entrypoint": "tools/math.py::write_result", "timeout_ms": 3000}}}')

GRAMMAR = ("TOOL_CALL = '<tool ', TOOL_NAME, ' args=\"', TOOL_ARGS, '\"/>'; "
           "TOOL_NAME = letter , { letter | digit | '_' }; "
           "TOOL_ARGS = { ? any char except '\"' ? };")


def im(rev):
    return {"If-Match": f'W/"{rev}"'}


def assert_err(r, status, code):
    assert r.status == status, (r.status, r.raw)
    assert r.json["error"]["code"] == code, r.json


def zip_bytes(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for path, content in files.items():
            info = zipfile.ZipInfo(path, date_time=(2025, 1, 1, 0, 0, 0))
            info.external_attr = (0o100000 | 0o755) << 16
            z.writestr(info, content)
    return buf.getvalue()


# ------------------------------------- cp2 regression: assistant before end

NO_ASSISTANT = [
    [null_step("system", "You are helpful."), null_step("user", "What is 2+2?")],
    [null_step("user", "What is 2+2?"), null_step("environment", "obs")],
]


@pytest.mark.parametrize("traj", NO_ASSISTANT)
def test_finalize_rejects_trajectory_without_assistant(server, traj):
    # Name kept from the test-first phase; see module docstring.
    c = server.create(make_doc(status="in_progress", trajectory=traj))
    rid = c["id"]
    r = server.post(f"/trajectories/{rid}/finalize", {}, headers=im(1))
    assert r.status == 200, (r.status, r.raw)
    g = server.get(f"/trajectories/{rid}").json
    rec = g.get("record") or {}
    assert g.get("status", rec.get("status")) == "finalized"


# ---------------------------------------------- cp5 spec examples end-to-end

def setup_toolpack(server):
    data = zip_bytes({"manifest.json": MANIFEST, "tools/math.py": MATH_PY})
    r = server.post(f"/environments/{ENV}/toolpacks", data,
                    headers={"Content-Type": "application/zip"})
    assert r.status == 201, (r.status, r.raw)
    assert r.json["version"] == 1 and r.json["active"] is False
    a = server.post(f"/environments/{ENV}/toolpacks/1/activate")
    assert a.status == 200, (a.status, a.raw)
    assert a.json["active_version"] == 1
    g = server.post(f"/environments/{ENV}/versions",
                    {"grammar": GRAMMAR, "activate": True})
    assert g.status == 201, (g.status, g.raw)


def create_executed(server):
    setup_toolpack(server)
    traj = [
        null_step("system", "You are helpful."),
        null_step("user", "What is 2+2?"),
        asst('<tool write_result args="file=answer.txt;value=4"/>', 12, 20, 0.0025),
        null_step("environment", "graded: correct"),
        asst("Final answer: 4", 3, 28, 0.0039),
    ]
    r = server.post("/trajectories", make_doc(trajectory=traj))
    assert r.status == 201, (r.status, r.raw)
    return r.json["id"]


def test_spec_flow_get_trajectory_with_execution_data(server):
    rid = create_executed(server)
    r = server.get(f"/trajectories/{rid}")
    assert r.status == 200, (r.status, r.raw)
    d = r.json["derived"]
    assert d["tool_call_count"] == 1
    assert d["tool_calls"][0]["name"] == "write_result"
    assert d["tool_calls"][0]["args_raw"] == "file=answer.txt;value=4"
    wd = d["wd"]
    assert wd["active_toolpack_version"] == 1
    st2 = next(s for s in wd["step_states"] if s["step_index"] == 2)
    assert st2["files"] == [{"path": "answer.txt", "bytes": 2}]
    expected = hashlib.sha256(
        b"answer.txt\n" + hashlib.sha256(b"4\n").hexdigest().encode() + b"\n").hexdigest()
    assert st2["after_hash"] == expected
    log = d["exec_log"]
    assert len(log) == 1
    e = log[0]
    assert (e["step_index"], e["call_index"], e["tool"], e["status"], e["exit_code"],
            e["log"]) == (2, 0, "write_result", "ok", 0, "ok")


def test_spec_flow_fetch_file_snapshot(server):
    rid = create_executed(server)
    r = server.get(f"/trajectories/{rid}/files",
                   params={"step_index": 2, "path": "answer.txt"})
    assert r.status == 200, (r.status, r.raw)
    assert r.content_type.startswith("application/octet-stream")
    assert r.raw == b"4\n"


def test_spec_flow_fetch_missing_path_is_404(server):
    rid = create_executed(server)
    r = server.get(f"/trajectories/{rid}/files",
                   params={"step_index": 2, "path": "missing.txt"})
    assert_err(r, 404, "NOT_FOUND")


# ------------------------------------- compatibility activation paths

def test_toolpack_upload_with_activate_query_activates(server):
    data = zip_bytes({"manifest.json": MANIFEST, "tools/math.py": MATH_PY})
    r = server.post(f"/environments/{ENV}/toolpacks?activate=true", data,
                    headers={"Content-Type": "application/zip"})
    assert r.status == 201, (r.status, r.raw)
    assert r.json["version"] == 1 and r.json["active"] is True
    lst = server.get(f"/environments/{ENV}/toolpacks").json
    assert lst["active_version"] == 1


def test_grammar_version_activate_endpoint(server):
    r = server.post(f"/environments/{ENV}/versions", {"grammar": GRAMMAR})
    assert r.status == 201, (r.status, r.raw)
    a = server.post(f"/environments/{ENV}/versions/1/activate")
    assert a.status == 200, (a.status, a.raw)
    assert a.json["active_version"] == 1
    assert_err(server.post(f"/environments/{ENV}/versions/1/activate"), 409, "CONFLICT")
    assert_err(server.post(f"/environments/{ENV}/versions/9/activate"), 404, "NOT_FOUND")
    lst = server.get(f"/environments/{ENV}/versions").json
    assert lst["active_version"] == 1
