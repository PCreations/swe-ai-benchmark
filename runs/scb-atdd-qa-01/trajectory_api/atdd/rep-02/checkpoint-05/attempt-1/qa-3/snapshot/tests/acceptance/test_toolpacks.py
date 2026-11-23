"""Acceptance tests for Part 5: environment toolpacks and step-wise tool execution."""
import base64
import hashlib
import io
import json
import re
import zipfile

from conftest import asst, make_doc, null_step

TS_Z = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
ENV = "local-sim"

SPEC_GRAMMAR = ("TOOL_CALL = '<tool ', TOOL_NAME, ' args=\"', TOOL_ARGS, '\"/>'; "
                "TOOL_NAME = letter , { letter | digit | '_' }; "
                "TOOL_ARGS = { ? any char except '\"' ? };")

TOOLS_PY = '''
def _kv(args_raw):
    out = {}
    for part in args_raw.split(";"):
        if part:
            k, v = part.split("=", 1)
            out[k] = v
    return out


def _b64(text):
    import base64
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def write_file(args_raw):
    kv = _kv(args_raw)
    return {"fs_ops": [{"op": "write", "path": kv["path"],
                        "content_b64": _b64(kv["text"]), "mode": "0644"}],
            "log": "wrote " + kv["path"]}


def make_dir(args_raw):
    kv = _kv(args_raw)
    return {"fs_ops": [{"op": "mkdir", "path": kv["path"], "mode": "0755"}], "log": ""}


def remove(args_raw):
    kv = _kv(args_raw)
    return {"fs_ops": [{"op": "rm", "path": kv["path"]}], "log": "rm"}


def move(args_raw):
    kv = _kv(args_raw)
    return {"fs_ops": [{"op": "mv", "src": kv["src"], "dst": kv["dst"]}], "log": "mv"}


def spin(args_raw):
    x = 0
    while True:
        x += 1


def boom(args_raw):
    raise RuntimeError("boom-failure-xyz")


def bad_output(args_raw):
    return {"log": "no ops here"}


def big_write(args_raw):
    import base64
    data = b"a" * (600 * 1024)
    return {"fs_ops": [{"op": "write", "path": "big.bin",
                        "content_b64": base64.b64encode(data).decode("ascii"),
                        "mode": "0644"}], "log": "big"}


def escape(args_raw):
    return {"fs_ops": [{"op": "write", "path": "../escaped.txt",
                        "content_b64": _b64("x"), "mode": "0644"}], "log": ""}
'''

# Bash tool: reads a path on stdin, writes "hi\n" there (base64 aGkK).
BASH_TOOL = (
    "#!/bin/bash\n"
    "IFS= read -r ARGS || true\n"
    "printf '{\"fs_ops\": [{\"op\": \"write\", \"path\": \"%s\", "
    "\"content_b64\": \"aGkK\", \"mode\": \"0644\"}], \"log\": \"bash ok\"}' \"$ARGS\"\n"
)

PY_TOOL_NAMES = ["write_file", "make_dir", "remove", "move", "spin", "boom",
                 "bad_output", "big_write", "escape"]


def default_manifest():
    tools = {}
    for n in PY_TOOL_NAMES:
        tools[n] = {"runtime": "python", "entrypoint": f"tools/impl.py::{n}"}
    tools["spin"]["timeout_ms"] = 500
    tools["bash_write"] = {"runtime": "bash", "entrypoint": "tools/write.sh",
                           "timeout_ms": 5000}
    return {"tools": tools}


def make_zip(manifest=None, files=None, manifest_raw=None, include_manifest=True):
    if files is None:
        files = {"tools/impl.py": TOOLS_PY, "tools/write.sh": BASH_TOOL}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        if include_manifest:
            raw = manifest_raw
            if raw is None:
                raw = json.dumps(manifest if manifest is not None else default_manifest())
            if isinstance(raw, str):
                raw = raw.encode("utf-8")
            info = zipfile.ZipInfo("manifest.json", date_time=(2025, 1, 1, 0, 0, 0))
            info.external_attr = 0o644 << 16
            z.writestr(info, raw)
        for path, content in files.items():
            info = zipfile.ZipInfo(path, date_time=(2025, 1, 1, 0, 0, 0))
            mode = 0o755 if path.endswith(".sh") else 0o644
            info.external_attr = (0o100000 | mode) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, content)
    return buf.getvalue()


def post_zip(server, env, data, ctype="application/zip"):
    return server.post(f"/environments/{env}/toolpacks", data,
                       headers={"Content-Type": ctype})


def upload_toolpack(server, env=ENV, data=None):
    data = data if data is not None else make_zip()
    r = post_zip(server, env, data)
    assert r.status == 201, (r.status, r.raw)
    return r.json


def activate(server, env, version):
    return server.post(f"/environments/{env}/toolpacks/{version}/activate")


def setup_env(server, env=ENV):
    r = server.post(f"/environments/{env}/versions",
                    {"grammar": SPEC_GRAMMAR, "activate": True})
    assert r.status == 201, (r.status, r.raw)
    tp = upload_toolpack(server, env)
    r = activate(server, env, tp["version"])
    assert r.status == 200, (r.status, r.raw)
    return tp["version"]


def tag(name, args):
    return f'<tool {name} args="{args}"/>'


def steps_with(*assistant_contents):
    """system, user, then assistant/environment alternating."""
    steps = [null_step("system", "sys"), null_step("user", "go")]
    for i, content in enumerate(assistant_contents):
        if i:
            steps.append(null_step("environment", "ok"))
        steps.append(asst(content, 1, 10 * (i + 1), round(0.001 * (i + 1), 3)))
    return steps


def create(server, steps, **kw):
    r = server.post("/trajectories", make_doc(trajectory=steps, **kw))
    assert r.status == 201, (r.status, r.raw)
    return r.json


def get(server, rid):
    r = server.get(f"/trajectories/{rid}")
    assert r.status == 200, (r.status, r.raw)
    return r.json


def state_for(body, step_index):
    for s in body["derived"]["wd"]["step_states"]:
        if s["step_index"] == step_index:
            return s
    raise AssertionError(f"no step state for {step_index}: {body['derived']['wd']}")


def expected_hash(files):
    h = hashlib.sha256()
    for path in sorted(files):
        h.update(path.encode("utf-8") + b"\n"
                 + hashlib.sha256(files[path]).hexdigest().encode("ascii") + b"\n")
    return h.hexdigest()


def assert_state(state, files):
    assert state["files"] == [{"path": p, "bytes": len(files[p])} for p in sorted(files)]
    assert state["after_hash"] == expected_hash(files)


def fetch(server, rid, step_index, path):
    return server.get(f"/trajectories/{rid}/files",
                      params={"step_index": step_index, "path": path})


def assert_err(r, status, code):
    assert r.status == status, (r.status, r.raw)
    assert r.content_type.lower().startswith("application/json")
    err = r.json["error"]
    assert err["code"] == code, err
    return err


def im(rev):
    return {"If-Match": f'W/"{rev}"'}


# ------------------------------------------------------------ upload / list

def test_upload_toolpack_response(server):
    manifest_raw = json.dumps(default_manifest(), indent=2)
    data = make_zip(manifest_raw=manifest_raw)
    r = post_zip(server, ENV, data)
    assert r.status == 201, (r.status, r.raw)
    assert r.content_type.lower().startswith("application/json")
    b = r.json
    assert b["environment"] == ENV
    assert b["version"] == 1
    assert b["active"] is False
    assert TS_Z.match(b["created_at"])
    assert b["manifest_sha256"] == hashlib.sha256(manifest_raw.encode("utf-8")).hexdigest()
    assert b["archive_len"] == len(data)


def test_toolpack_versions_increment_and_list(server):
    assert upload_toolpack(server)["version"] == 1
    assert upload_toolpack(server)["version"] == 2
    r = server.get(f"/environments/{ENV}/toolpacks")
    assert r.status == 200, (r.status, r.raw)
    assert r.json["environment"] == ENV
    assert r.json["active_version"] is None
    assert [i["version"] for i in r.json["items"]] == [2, 1]
    assert all(i["active"] is False for i in r.json["items"])
    assert all(TS_Z.match(i["created_at"]) for i in r.json["items"])


def test_toolpack_versions_independent_of_grammar_versions_and_envs(server):
    for _ in range(3):
        r = server.post(f"/environments/{ENV}/versions", {"grammar": SPEC_GRAMMAR})
        assert r.status == 201
    assert upload_toolpack(server)["version"] == 1
    assert upload_toolpack(server, env="Local-Sim")["version"] == 1
    assert upload_toolpack(server)["version"] == 2


def test_activate_toolpack(server):
    upload_toolpack(server)
    upload_toolpack(server)
    r = activate(server, ENV, 1)
    assert r.status == 200, (r.status, r.raw)
    assert r.json["environment"] == ENV
    assert r.json["active_version"] == 1
    assert TS_Z.match(r.json["activated_at"])
    lst = server.get(f"/environments/{ENV}/toolpacks").json
    assert lst["active_version"] == 1
    assert [(i["version"], i["active"]) for i in lst["items"]] == [(2, False), (1, True)]
    r = activate(server, ENV, 2)
    assert r.status == 200
    lst = server.get(f"/environments/{ENV}/toolpacks").json
    assert lst["active_version"] == 2
    assert [(i["version"], i["active"]) for i in lst["items"]] == [(2, True), (1, False)]


def test_activate_errors(server):
    upload_toolpack(server)
    assert_err(activate(server, ENV, 2), 404, "NOT_FOUND")
    assert_err(activate(server, "no-such-env", 1), 404, "NOT_FOUND")
    assert activate(server, ENV, 1).status == 200
    assert_err(activate(server, ENV, 1), 409, "CONFLICT")


def test_upload_wrong_content_type_is_415(server):
    data = make_zip()
    assert_err(post_zip(server, ENV, data, ctype="application/json"),
               415, "UNSUPPORTED_MEDIA_TYPE")


def test_upload_non_zip_body_is_415(server):
    assert_err(post_zip(server, ENV, b"this is definitely not a zip archive"),
               415, "UNSUPPORTED_MEDIA_TYPE")


def test_upload_missing_manifest_is_400(server):
    assert_err(post_zip(server, ENV, make_zip(include_manifest=False)),
               400, "INVALID_INPUT")


def test_upload_invalid_manifests_are_422(server):
    good = default_manifest()
    bad_cases = []
    bad_cases.append("{not json")
    bad_cases.append(json.dumps({"tools": {}}))
    bad_cases.append(json.dumps({"tools": good["tools"], "extra": 1}))
    t = json.loads(json.dumps(good))
    t["tools"]["write_file"]["runtime"] = "ruby"
    bad_cases.append(json.dumps(t))
    t = json.loads(json.dumps(good))
    t["tools"]["write_file"]["timeout_ms"] = 50
    bad_cases.append(json.dumps(t))
    t = json.loads(json.dumps(good))
    t["tools"]["write_file"]["timeout_ms"] = 60001
    bad_cases.append(json.dumps(t))
    t = json.loads(json.dumps(good))
    t["tools"]["write_file"]["entrypoint"] = "../tools/impl.py::write_file"
    bad_cases.append(json.dumps(t))
    t = json.loads(json.dumps(good))
    t["tools"]["bad-name!"] = t["tools"]["write_file"]
    bad_cases.append(json.dumps(t))
    t = json.loads(json.dumps(good))
    t["tools"]["write_file"]["color"] = "blue"
    bad_cases.append(json.dumps(t))
    for raw in bad_cases:
        r = post_zip(server, ENV, make_zip(manifest_raw=raw))
        assert_err(r, 422, "INVALID_MANIFEST")
    # Nothing was stored.
    lst = server.get(f"/environments/{ENV}/toolpacks")
    if lst.status == 200:
        assert lst.json["items"] == []


# --------------------------------------------------------------- execution

def test_execution_writes_file_and_records_state(server):
    v = setup_env(server)
    c = create(server, steps_with(tag("write_file", "path=answer.txt;text=4")))
    b = get(server, c["id"])
    d = b["derived"]
    assert d["tool_call_count"] == 1
    assert d["tool_calls"][0]["name"] == "write_file"
    assert d["wd"]["active_toolpack_version"] == v
    assert [s["step_index"] for s in d["wd"]["step_states"]] == [2]
    assert_state(state_for(b, 2), {"answer.txt": b"4"})
    assert len(d["exec_log"]) == 1
    e = d["exec_log"][0]
    assert e["step_index"] == 2
    assert e["call_index"] == 0
    assert e["tool"] == "write_file"
    assert e["status"] == "ok"
    assert e["exit_code"] == 0
    assert isinstance(e["runtime_ms"], int) and e["runtime_ms"] >= 0
    assert e["stderr"] == ""
    assert e["log"] == "wrote answer.txt"


def test_fetch_file_snapshot(server):
    setup_env(server)
    c = create(server, steps_with(tag("write_file", "path=answer.txt;text=4")))
    r = fetch(server, c["id"], 2, "answer.txt")
    assert r.status == 200, (r.status, r.raw)
    assert r.content_type.lower().startswith("application/octet-stream")
    assert r.raw == b"4"


def test_fetch_file_errors(server):
    setup_env(server)
    c = create(server, steps_with(tag("write_file", "path=answer.txt;text=4")))
    rid = c["id"]
    assert_err(fetch(server, rid, 2, "missing.txt"), 404, "NOT_FOUND")
    assert_err(fetch(server, rid, 1, "answer.txt"), 404, "NOT_FOUND")
    assert_err(fetch(server, rid, 99, "answer.txt"), 404, "NOT_FOUND")
    assert_err(server.get(f"/trajectories/{rid}/files", params={"step_index": 2}),
               400, "INVALID_QUERY")
    assert_err(server.get(f"/trajectories/{rid}/files", params={"path": "answer.txt"}),
               400, "INVALID_QUERY")
    assert_err(fetch(server, "7d3c2a5e-1b2c-4d3e-8f90-123456789abc", 2, "answer.txt"),
               404, "NOT_FOUND")


def test_no_active_toolpack_means_no_execution(server):
    r = server.post(f"/environments/{ENV}/versions",
                    {"grammar": SPEC_GRAMMAR, "activate": True})
    assert r.status == 201
    upload_toolpack(server)  # uploaded but never activated
    c = create(server, steps_with(tag("write_file", "path=a.txt;text=1")))
    b = get(server, c["id"])
    d = b["derived"]
    assert d["tool_call_count"] == 1
    assert d["wd"]["step_states"] == []
    assert d["wd"]["active_toolpack_version"] is None
    assert d["exec_log"] == []
    assert_err(fetch(server, c["id"], 2, "a.txt"), 409, "NOT_EXECUTED")


def test_activation_does_not_retro_execute(server):
    r = server.post(f"/environments/{ENV}/versions",
                    {"grammar": SPEC_GRAMMAR, "activate": True})
    assert r.status == 201
    tp = upload_toolpack(server)
    c = create(server, steps_with(tag("write_file", "path=a.txt;text=1")))
    assert activate(server, ENV, tp["version"]).status == 200
    b = get(server, c["id"])
    assert b["derived"]["wd"]["step_states"] == []
    assert b["derived"]["wd"]["active_toolpack_version"] is None
    assert b["derived"]["exec_log"] == []


def test_wd_persists_across_steps(server):
    setup_env(server)
    c = create(server, steps_with(
        tag("write_file", "path=a.txt;text=hello"),
        tag("write_file", "path=sub/b.txt;text=xy") + " and " + tag("write_file", "path=c.txt;text=z"),
    ))
    b = get(server, c["id"])
    assert [s["step_index"] for s in b["derived"]["wd"]["step_states"]] == [2, 4]
    assert_state(state_for(b, 2), {"a.txt": b"hello"})
    assert_state(state_for(b, 4), {"a.txt": b"hello", "sub/b.txt": b"xy", "c.txt": b"z"})
    log = b["derived"]["exec_log"]
    assert [(e["step_index"], e["call_index"], e["status"]) for e in log] == \
        [(2, 0, "ok"), (4, 0, "ok"), (4, 1, "ok")]
    assert fetch(server, c["id"], 4, "sub/b.txt").raw == b"xy"
    assert_err(fetch(server, c["id"], 2, "sub/b.txt"), 404, "NOT_FOUND")
    assert fetch(server, c["id"], 2, "a.txt").raw == b"hello"


def test_fs_ops_mkdir_mv_rm(server):
    setup_env(server)
    c = create(server, steps_with(
        tag("make_dir", "path=d1/d2") + tag("write_file", "path=d1/d2/f.txt;text=abc")
        + tag("write_file", "path=old.txt;text=old"),
        tag("move", "src=d1/d2/f.txt;dst=g.txt") + tag("remove", "path=old.txt"),
    ))
    b = get(server, c["id"])
    assert all(e["status"] == "ok" for e in b["derived"]["exec_log"]), b["derived"]["exec_log"]
    s2 = state_for(b, 2)
    assert {"path": "d1/d2/f.txt", "bytes": 3} in s2["files"]
    assert {"path": "old.txt", "bytes": 3} in s2["files"]
    assert_state(state_for(b, 4), {"g.txt": b"abc"})


def test_bash_runtime(server):
    setup_env(server)
    c = create(server, steps_with(tag("bash_write", "out/hello.txt")))
    b = get(server, c["id"])
    e = b["derived"]["exec_log"][0]
    assert e["tool"] == "bash_write"
    assert e["status"] == "ok", e
    assert e["exit_code"] == 0
    assert e["log"] == "bash ok"
    assert_state(state_for(b, 2), {"out/hello.txt": b"hi\n"})
    assert fetch(server, c["id"], 2, "out/hello.txt").raw == b"hi\n"


def test_append_executes_new_steps(server):
    setup_env(server)
    c = create(server, steps_with(tag("write_file", "path=a.txt;text=1")), status="in_progress")
    r = server.post(f"/trajectories/{c['id']}/steps",
                    {"steps": [null_step("environment", "ok"),
                               asst(tag("write_file", "path=b.txt;text=22"), 1, 30, 0.01)]},
                    headers=im(c["rev"]))
    assert r.status == 200, (r.status, r.raw)
    b = get(server, c["id"])
    assert [s["step_index"] for s in b["derived"]["wd"]["step_states"]] == [2, 4]
    assert_state(state_for(b, 2), {"a.txt": b"1"})
    assert_state(state_for(b, 4), {"a.txt": b"1", "b.txt": b"22"})
    assert [(e["step_index"], e["status"]) for e in b["derived"]["exec_log"]] == \
        [(2, "ok"), (4, "ok")]


def test_fork_snapshot_isolated_from_parent(server):
    setup_env(server)
    p = create(server, steps_with(
        tag("write_file", "path=a.txt;text=1"),
        tag("write_file", "path=b.txt;text=2"),
    ))
    r = server.post(f"/trajectories/{p['id']}/fork",
                    {"up_to_step": 2,
                     "append": [null_step("environment", "ok"),
                                asst(tag("write_file", "path=a.txt;text=changed")
                                     + tag("write_file", "path=c.txt;text=3"), 1, 50, 0.01)]},
                    headers=im(p["rev"]))
    assert r.status == 201, (r.status, r.raw)
    fid = r.json["id"]
    f = get(server, fid)
    assert_state(state_for(f, 2), {"a.txt": b"1"})
    assert_state(state_for(f, 4), {"a.txt": b"changed", "c.txt": b"3"})
    assert fetch(server, fid, 4, "a.txt").raw == b"changed"
    assert_err(fetch(server, fid, 4, "b.txt"), 404, "NOT_FOUND")
    par = get(server, p["id"])
    assert_state(state_for(par, 2), {"a.txt": b"1"})
    assert_state(state_for(par, 4), {"a.txt": b"1", "b.txt": b"2"})
    assert fetch(server, p["id"], 4, "a.txt").raw == b"1"


# ---------------------------------------------------------------- failures

def test_timeout_mid_step_stops_further_calls(server):
    setup_env(server)
    c = create(server, steps_with(
        tag("write_file", "path=first.txt;text=1") + tag("spin", "")
        + tag("write_file", "path=third.txt;text=3"),
    ))
    b = get(server, c["id"])
    log = b["derived"]["exec_log"]
    assert [(e["call_index"], e["tool"], e["status"]) for e in log] == \
        [(0, "write_file", "ok"), (1, "spin", "timeout")]
    assert log[1]["exit_code"] is None
    assert_state(state_for(b, 2), {"first.txt": b"1"})


def test_exception_is_error_with_message(server):
    setup_env(server)
    c = create(server, steps_with(
        tag("boom", "") + tag("write_file", "path=never.txt;text=1"),
        tag("write_file", "path=later.txt;text=2"),
    ))
    b = get(server, c["id"])
    log = b["derived"]["exec_log"]
    assert [(e["step_index"], e["call_index"], e["status"]) for e in log] == \
        [(2, 0, "error"), (4, 0, "ok")]
    assert "boom-failure-xyz" in log[0]["stderr"]
    assert len(log[0]["stderr"]) <= 500
    assert_state(state_for(b, 2), {})
    assert_state(state_for(b, 4), {"later.txt": b"2"})


def test_not_found_tool(server):
    setup_env(server)
    c = create(server, steps_with(
        tag("write_file", "path=a.txt;text=1") + tag("unknown_tool", "x")
        + tag("write_file", "path=b.txt;text=2"),
    ))
    b = get(server, c["id"])
    log = b["derived"]["exec_log"]
    assert [(e["tool"], e["status"]) for e in log] == \
        [("write_file", "ok"), ("unknown_tool", "not_found")]
    assert_state(state_for(b, 2), {"a.txt": b"1"})


def test_invalid_output(server):
    setup_env(server)
    c = create(server, steps_with(
        tag("bad_output", "") + tag("write_file", "path=b.txt;text=2"),
    ))
    b = get(server, c["id"])
    log = b["derived"]["exec_log"]
    assert [(e["tool"], e["status"]) for e in log] == [("bad_output", "invalid_output")]
    assert_state(state_for(b, 2), {})


def test_path_escape_is_not_applied(server):
    setup_env(server)
    c = create(server, steps_with(
        tag("escape", "") + tag("write_file", "path=b.txt;text=2"),
    ))
    b = get(server, c["id"])
    log = b["derived"]["exec_log"]
    assert len(log) == 1
    assert log[0]["status"] != "ok"
    assert_state(state_for(b, 2), {})


def test_content_size_limit_is_validation_failed(server):
    setup_env(server)
    r = server.post("/trajectories", make_doc(trajectory=steps_with(
        tag("write_file", "path=a.txt;text=1"),
        tag("big_write", ""),
    )))
    err = assert_err(r, 422, "VALIDATION_FAILED")
    assert err["field_path"] == "exec[4][0].fs_ops[0].content_b64"


def test_after_hash_of_empty_wd(server):
    setup_env(server)
    c = create(server, steps_with("no tools here", tag("write_file", "path=a.txt;text=1")))
    b = get(server, c["id"])
    s4 = state_for(b, 4)
    assert_state(s4, {"a.txt": b"1"})
    states = b["derived"]["wd"]["step_states"]
    for s in states:
        if s["step_index"] == 2:
            assert_state(s, {})
            assert s["after_hash"] == hashlib.sha256(b"").hexdigest()


# ------------------------------------------------------------------ search

def test_search_toolpack_version_filter(server):
    setup_env(server)
    a = create(server, steps_with(tag("write_file", "path=a.txt;text=1")))
    other = create(server, steps_with(tag("write_file", "path=a.txt;text=1")),
                   environment="other-env")
    r = server.get("/trajectories", params={"toolpack_version": 1})
    assert r.status == 200, (r.status, r.raw)
    items = r.json["items"]
    assert [i["id"] for i in items] == [a["id"]]
    assert items[0]["toolpack_version"] == 1
    r = server.get("/trajectories", params={"toolpack_version": 2})
    assert r.status == 200
    assert r.json["items"] == []
    allitems = {i["id"]: i for i in server.get("/trajectories").json["items"]}
    assert allitems[other["id"]]["toolpack_version"] is None
    assert allitems[a["id"]]["toolpack_version"] == 1


def test_limit_violation_on_create_stores_nothing(server):
    setup_env(server)
    r = server.post("/trajectories", make_doc(trajectory=steps_with(tag("big_write", ""))))
    assert_err(r, 422, "VALIDATION_FAILED")
    assert server.get("/trajectories").json["items"] == []


def test_limit_violation_on_append_leaves_trajectory_unchanged(server):
    setup_env(server)
    c = create(server, steps_with(tag("write_file", "path=a.txt;text=1")), status="in_progress")
    before = get(server, c["id"])
    r = server.post(f"/trajectories/{c['id']}/steps",
                    {"steps": [null_step("environment", "ok"),
                               asst(tag("big_write", ""), 1, 30, 0.01)]},
                    headers=im(c["rev"]))
    err = assert_err(r, 422, "VALIDATION_FAILED")
    assert err["field_path"] == "exec[4][0].fs_ops[0].content_b64"
    after = get(server, c["id"])
    assert after == before
