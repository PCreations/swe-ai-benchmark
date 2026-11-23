"""Checkpoint 5, QA round 3.

QA failures addressed here:
- [cp5] fetch_file_not_found: 409 NOT_EXECUTED, expected 404. The
  create-with-active-toolpack flow already gives 404 (test_qa_cp5_round2.py), so in
  QA's scenario no execution happened on our side. The spec says the execution
  model applies "whenever a trajectory is created/forked/appended or
  re-parsed". Re-parsing happens when a grammar version is activated (or
  uploaded with activate=true, Part 4). The current code re-extracts tool calls
  on re-parse but never executes them with the active toolpack. So a
  trajectory created before the grammar/toolpack setup stays
  "not executed" (409) when it should have been executed (missing path -> 404).
- [cp5] create_trajectory_with_tool_execution, fetch_file_snapshot,
  get_trajectory_with_execution_data ("assert 201 == 200"): same flow. After
  re-parse with an active toolpack, the tool calls must be executed, and
  GET/fetch must show the resulting WD.
- [cp2 regression] finalize_rejects_assistant_at_end (200, expected 422).
  Creating a finalized trajectory now matches QA, so the shape QA rejects at
  finalization must come from appending. Hypothesis: an in-progress trajectory
  without assistant steps gets a single assistant step appended as its last
  step. Then the only assistant step IS the end of the trajectory, and the
  trajectory must not be finalizable.
"""
import base64
import io
import zipfile

from conftest import asst, make_doc, null_step

ENV = "local-sim"

MATH_PY = '''def write_result(args_raw: str):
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

TRAJ = [
    null_step("system", "You are helpful."),
    null_step("user", "What is 2+2?"),
    asst('<tool write_result args="file=answer.txt;value=4"/>', 12, 20, 0.0025),
    null_step("environment", "graded: correct"),
    asst("Final answer: 4", 3, 28, 0.0039),
]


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


def upload_and_activate_toolpack(server):
    data = zip_bytes({"manifest.json": MANIFEST, "tools/math.py": MATH_PY})
    r = server.post(f"/environments/{ENV}/toolpacks", data,
                    headers={"Content-Type": "application/zip"})
    assert r.status == 201, (r.status, r.raw)
    a = server.post(f"/environments/{ENV}/toolpacks/{r.json['version']}/activate")
    assert a.status == 200, (a.status, a.raw)


def create(server):
    r = server.post("/trajectories", make_doc(trajectory=TRAJ))
    assert r.status == 201, (r.status, r.raw)
    return r.json["id"]


def assert_executed(server, rid):
    g = server.get(f"/trajectories/{rid}")
    assert g.status == 200, (g.status, g.raw)
    d = g.json["derived"]
    assert d["tool_call_count"] == 1
    assert d["wd"]["active_toolpack_version"] == 1
    st = {s["step_index"]: s for s in d["wd"]["step_states"]}
    assert st[2]["files"] == [{"path": "answer.txt", "bytes": 2}]
    assert [(e["step_index"], e["call_index"], e["tool"], e["status"])
            for e in d["exec_log"]] == [(2, 0, "write_result", "ok")]
    f = server.get(f"/trajectories/{rid}/files",
                   params={"step_index": 2, "path": "answer.txt"})
    assert f.status == 200, (f.status, f.raw)
    assert f.raw == b"4\n"
    m = server.get(f"/trajectories/{rid}/files",
                   params={"step_index": 2, "path": "missing.txt"})
    assert_err(m, 404, "NOT_FOUND")


# ------------------------------------------- re-parse triggers execution

def test_grammar_upload_with_activate_reparse_executes_tools(server):
    upload_and_activate_toolpack(server)
    rid = create(server)  # no grammar yet: no tool calls extracted
    g = server.post(f"/environments/{ENV}/versions",
                    {"grammar": GRAMMAR, "activate": True})
    assert g.status == 201, (g.status, g.raw)
    assert_executed(server, rid)


def test_grammar_activate_endpoint_reparse_executes_tools(server):
    rid = create(server)  # neither grammar nor toolpack yet
    upload_and_activate_toolpack(server)
    g = server.post(f"/environments/{ENV}/versions", {"grammar": GRAMMAR})
    assert g.status == 201, (g.status, g.raw)
    a = server.post(f"/environments/{ENV}/versions/1/activate")
    assert a.status == 200, (a.status, a.raw)
    assert_executed(server, rid)


def test_fetch_missing_path_after_reparse_is_404_not_409(server):
    g = server.post(f"/environments/{ENV}/versions", {"grammar": GRAMMAR})
    assert g.status == 201, (g.status, g.raw)
    rid = create(server)
    upload_and_activate_toolpack(server)
    a = server.post(f"/environments/{ENV}/versions/1/activate")
    assert a.status == 200, (a.status, a.raw)
    m = server.get(f"/trajectories/{rid}/files",
                   params={"step_index": 2, "path": "nope.txt"})
    assert_err(m, 404, "NOT_FOUND")


# --------------------------------- cp2: finalize after appending assistant

def test_finalize_rejects_appended_lone_assistant_at_end(server):
    c = server.create(make_doc(status="in_progress",
                               trajectory=[null_step("system", "s"),
                                           null_step("user", "What is 2+2?")]))
    rid = c["id"]
    r = server.post(f"/trajectories/{rid}/steps",
                    {"steps": [asst("4", 10, 15, 0.002)]}, headers=im(1))
    assert r.status == 200, (r.status, r.raw)
    r = server.post(f"/trajectories/{rid}/finalize", {}, headers=im(2))
    assert_err(r, 422, "VALIDATION_FAILED")
    g = server.get(f"/trajectories/{rid}").json
    rec = g.get("record") or {}
    assert g.get("status", rec.get("status")) == "in_progress"
    assert g.get("rev", rec.get("rev")) == 2
