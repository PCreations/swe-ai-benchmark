"""Checkpoint 5: environment toolpacks, deterministic tool execution, WD state."""
import base64
import hashlib
import http.client
import io
import json
import zipfile
from urllib.parse import quote

import pytest

from helpers import TS_RE, asst, create, doc, qs, step

G_SPEC = ("TOOL_CALL = '<tool ', TOOL_NAME, ' args=\"', TOOL_ARGS, '\"/>'; "
          "TOOL_NAME = letter , { letter | digit | '_' }; "
          "TOOL_ARGS = { ? any char except '\"' ? };")

PY_TOOLS = r'''
import base64


def _b64(s):
    return base64.b64encode(s.encode("utf-8")).decode("ascii")


def write_result(args_raw: str):
    # "file=out.txt;value=42"
    name = args_raw.split(";")[0].split("=")[1]
    val = args_raw.split(";")[1].split("=")[1]
    return {"fs_ops": [{"op": "write", "path": name,
                        "content_b64": _b64(val + "\n"), "mode": "0644"}],
            "log": "ok"}


def shuffle(args_raw: str):
    return {"fs_ops": [
        {"op": "mkdir", "path": "sub/dir", "mode": "0755"},
        {"op": "write", "path": "a.txt", "content_b64": _b64("AAA"), "mode": "0644"},
        {"op": "write", "path": "b.txt", "content_b64": _b64("BB"), "mode": "0644"},
        {"op": "mv", "src": "a.txt", "dst": "sub/dir/c.txt"},
        {"op": "rm", "path": "b.txt"},
    ], "log": "shuffled"}


def boom(args_raw: str):
    raise RuntimeError("kaboom-" + args_raw)


def spin(args_raw: str):
    x = 0
    while True:
        x += 1


def no_ops(args_raw: str):
    return {"log": "missing fs_ops"}


def escape(args_raw: str):
    return {"fs_ops": [{"op": "write", "path": "../evil.txt",
                        "content_b64": _b64("x"), "mode": "0644"}], "log": "esc"}


def big(args_raw: str):
    data = b"z" * (600 * 1024)
    return {"fs_ops": [{"op": "write", "path": "big.bin",
                        "content_b64": base64.b64encode(data).decode("ascii"),
                        "mode": "0644"}], "log": "big"}
'''

# Uses only bash builtins (environment is not inherited, PATH may be empty).
BASH_TOOL = """#!/bin/bash
read -r args
printf '{"fs_ops":[{"op":"mkdir","path":"bd","mode":"0755"},{"op":"write","path":"bd/%s","content_b64":"aGk=","mode":"0644"}],"log":"bash:%s"}' "$args" "$args"
"""

PY_MANIFEST = {"tools": {
    "write_result": {"runtime": "python", "entrypoint": "tools/math.py::write_result",
                     "timeout_ms": 3000},
    "shuffle": {"runtime": "python", "entrypoint": "tools/math.py::shuffle"},
    "boom": {"runtime": "python", "entrypoint": "tools/math.py::boom"},
    "spin": {"runtime": "python", "entrypoint": "tools/math.py::spin", "timeout_ms": 300},
    "no_ops": {"runtime": "python", "entrypoint": "tools/math.py::no_ops"},
    "escape": {"runtime": "python", "entrypoint": "tools/math.py::escape"},
    "big": {"runtime": "python", "entrypoint": "tools/math.py::big"},
    "bash_write": {"runtime": "bash", "entrypoint": "bin/write.sh", "timeout_ms": 5000},
}}


# ------------------------------------------------------------ helpers

def make_zip(files, executable=()):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            info = zipfile.ZipInfo(name, date_time=(2025, 1, 1, 0, 0, 0))
            mode = 0o755 if name in executable else 0o644
            info.external_attr = (0o100000 | mode) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            if isinstance(data, str):
                data = data.encode("utf-8")
            z.writestr(info, data)
    return buf.getvalue()


def manifest_bytes(m):
    return json.dumps(m, indent=2).encode("utf-8")


def full_pack(manifest=None):
    mb = manifest_bytes(manifest or PY_MANIFEST)
    return make_zip({"manifest.json": mb, "tools/math.py": PY_TOOLS,
                     "bin/write.sh": BASH_TOOL}, executable={"bin/write.sh"}), mb


def raw_request(client, method, path, data=None, headers=None):
    conn = http.client.HTTPConnection(client.host, client.port, timeout=40)
    try:
        try:
            conn.request(method, path, body=data, headers=dict(headers or {}))
        except (BrokenPipeError, ConnectionResetError):
            pass
        resp = conn.getresponse()
        body = resp.read()
        return resp.status, resp.getheader("Content-Type") or "", body
    finally:
        conn.close()


def upload_tp(client, env, data, ctype="application/zip"):
    status, ct, body = raw_request(client, "POST", f"/environments/{quote(env)}/toolpacks",
                                   data, {"Content-Type": ctype})
    return status, (json.loads(body) if body else None)


def upload_tp_ok(client, env, data):
    status, b = upload_tp(client, env, data)
    assert status == 201, (status, b)
    return b


def activate_tp(client, env, version):
    return client.post(f"/environments/{quote(env)}/toolpacks/{version}/activate")


def check_err(status, body, exp_status, code):
    assert status == exp_status, (status, body)
    assert isinstance(body, dict) and set(body) == {"error"}, body
    assert body["error"]["code"] == code, body


def setup_env(client, env, manifest=None):
    r = client.post(f"/environments/{env}/versions", {"grammar": G_SPEC, "activate": True})
    assert r.status == 201, (r.status, r.json)
    data, _ = full_pack(manifest)
    b = upload_tp_ok(client, env, data)
    r = activate_tp(client, env, b["version"])
    assert r.status == 200, (r.status, r.json)
    return b["version"]


def call(name, args):
    return f'<tool {name} args="{args}"/>'


def traj(*assistant_contents):
    """[user, asst0, env, asst1, env, ...]: assistant k is at index 1 + 2k."""
    t = [step("user", "go")]
    for i, c in enumerate(assistant_contents):
        t.append(asst(10 * (i + 1), 0.1 * (i + 1), 1, c))
        t.append(step("environment", "ok"))
    return t


def get(client, tid):
    r = client.get(f"/trajectories/{tid}")
    assert r.status == 200, (r.status, r.json)
    return r.json


def state_hash(files):
    h = hashlib.sha256()
    for path in sorted(files):
        h.update(path.encode("utf-8") + b"\n"
                 + hashlib.sha256(files[path]).hexdigest().encode("ascii") + b"\n")
    return h.hexdigest()


def state_at(derived, step_index):
    for s in derived["wd"]["step_states"]:
        if s["step_index"] == step_index:
            return s
    raise AssertionError(f"no step_state for {step_index}: {derived['wd']}")


def assert_state(derived, step_index, files):
    s = state_at(derived, step_index)
    assert s["files"] == [{"path": p, "bytes": len(files[p])} for p in sorted(files)], s
    assert s["after_hash"] == state_hash(files), s


def fetch(client, tid, step_index=None, path=None):
    q = qs(step_index=step_index, path=path)
    return raw_request(client, "GET", f"/trajectories/{tid}/files" + (f"?{q}" if q else ""))


def ifm(rev):
    return {"If-Match": f'W/"{rev}"', "Content-Type": "application/json"}


# ------------------------------------------------------------ upload / list / activate

def test_upload_returns_metadata_and_versions_increment(client):
    env = "p5-upload"
    data, mb = full_pack()
    status, b = upload_tp(client, env, data)
    assert status == 201, (status, b)
    assert set(b) == {"environment", "version", "active", "created_at",
                      "manifest_sha256", "archive_len"}
    assert b["environment"] == env
    assert b["version"] == 1
    assert b["active"] is False
    assert TS_RE.match(b["created_at"])
    assert b["manifest_sha256"] == hashlib.sha256(mb).hexdigest()
    assert b["archive_len"] == len(data)
    b2 = upload_tp_ok(client, env, data)
    assert b2["version"] == 2 and b2["active"] is False


def test_toolpack_versions_independent_of_grammar_versions(client):
    env = "p5-indep"
    for _ in range(3):
        r = client.post(f"/environments/{env}/versions", {"grammar": G_SPEC})
        assert r.status == 201
    data, _ = full_pack()
    assert upload_tp_ok(client, env, data)["version"] == 1


def test_list_and_activate(client):
    env = "p5-list"
    data, _ = full_pack()
    r = client.get(f"/environments/{env}/toolpacks")
    assert r.status == 200, (r.status, r.json)
    assert r.json["environment"] == env
    assert r.json["active_version"] is None
    v1 = upload_tp_ok(client, env, data)
    upload_tp_ok(client, env, data)
    r = client.get(f"/environments/{env}/toolpacks")
    assert r.json["active_version"] is None
    assert [(i["version"], i["active"]) for i in r.json["items"]] == [(2, False), (1, False)]
    assert r.json["items"][1]["created_at"] == v1["created_at"]
    for it in r.json["items"]:
        assert set(it) == {"version", "active", "created_at"}
        assert TS_RE.match(it["created_at"])

    r = activate_tp(client, env, 1)
    assert r.status == 200, (r.status, r.json)
    assert set(r.json) == {"environment", "active_version", "activated_at"}
    assert r.json["environment"] == env and r.json["active_version"] == 1
    assert TS_RE.match(r.json["activated_at"])
    r = client.get(f"/environments/{env}/toolpacks")
    assert r.json["active_version"] == 1
    assert [(i["version"], i["active"]) for i in r.json["items"]] == [(2, False), (1, True)]

    r = activate_tp(client, env, 1)
    assert r.status == 409 and r.json["error"]["code"] == "CONFLICT", r.json

    r = activate_tp(client, env, 2)
    assert r.status == 200 and r.json["active_version"] == 2
    r = client.get(f"/environments/{env}/toolpacks")
    assert r.json["active_version"] == 2
    assert [(i["version"], i["active"]) for i in r.json["items"]] == [(2, True), (1, False)]


def test_activate_unknown_version_or_env_404(client):
    env = "p5-act404"
    r = activate_tp(client, env, 1)
    assert r.status == 404 and r.json["error"]["code"] == "NOT_FOUND", r.json
    data, _ = full_pack()
    upload_tp_ok(client, env, data)
    r = activate_tp(client, env, 2)
    assert r.status == 404 and r.json["error"]["code"] == "NOT_FOUND", r.json


def test_upload_wrong_content_type_415(client):
    data, _ = full_pack()
    status, b = upload_tp(client, "p5-415", data, ctype="application/json")
    check_err(status, b, 415, "UNSUPPORTED_MEDIA_TYPE")


def test_upload_garbage_body_rejected(client):
    status, b = upload_tp(client, "p5-garbage", b"this is not a zip archive at all")
    assert status in (400, 415), (status, b)
    assert b["error"]["code"] in ("INVALID_INPUT", "UNSUPPORTED_MEDIA_TYPE")


def test_upload_missing_manifest_400(client):
    data = make_zip({"tools/math.py": PY_TOOLS})
    status, b = upload_tp(client, "p5-nomanifest", data)
    check_err(status, b, 400, "INVALID_INPUT")


def test_upload_manifest_not_json_422(client):
    data = make_zip({"manifest.json": "{not json", "tools/math.py": PY_TOOLS})
    status, b = upload_tp(client, "p5-badjson", data)
    check_err(status, b, 422, "INVALID_MANIFEST")


def _tool(**kw):
    t = {"runtime": "python", "entrypoint": "tools/math.py::write_result"}
    t.update(kw)
    return t


@pytest.mark.parametrize("manifest", [
    {},                                                    # tools missing
    {"tools": {}},                                         # empty tools
    {"tools": {"bad-name": _tool()}},                      # invalid key
    {"tools": {"x" * 65: _tool()}},                        # key too long
    {"tools": {"t": _tool(runtime="ruby")}},               # bad runtime
    {"tools": {"t": _tool(timeout_ms=50)}},                # timeout below 100
    {"tools": {"t": _tool(timeout_ms=60001)}},             # timeout above 60000
    {"tools": {"t": _tool(extra=1)}},                      # unknown tool field
    {"tools": {"t": _tool()}, "other": 1},                 # unknown top-level field
    {"tools": {"t": _tool(entrypoint="tools/math.py")}},   # python without ::function
    {"tools": {"t": _tool(entrypoint="tools/../tools/math.py::write_result")}},
    {"tools": {"t": _tool(entrypoint="/tools/math.py::write_result")}},
    {"tools": {"t": _tool(entrypoint="tools\\math.py::write_result")}},
    {"tools": {"t": {"runtime": "python"}}},               # entrypoint missing
    {"tools": {"t": {"entrypoint": "tools/math.py::write_result"}}},  # runtime missing
    {"tools": {f"t{i}": _tool() for i in range(101)}},     # too many tools
])
def test_upload_invalid_manifest_422(client, manifest):
    data = make_zip({"manifest.json": manifest_bytes(manifest), "tools/math.py": PY_TOOLS})
    status, b = upload_tp(client, "p5-badmanifest", data)
    check_err(status, b, 422, "INVALID_MANIFEST")


def test_upload_manifest_not_object_422(client):
    data = make_zip({"manifest.json": "[1, 2]", "tools/math.py": PY_TOOLS})
    status, b = upload_tp(client, "p5-arrmanifest", data)
    check_err(status, b, 422, "INVALID_MANIFEST")


def test_upload_entrypoint_file_missing_rejected(client):
    m = {"tools": {"t": _tool(entrypoint="tools/nope.py::write_result")}}
    data = make_zip({"manifest.json": manifest_bytes(m), "tools/math.py": PY_TOOLS})
    status, b = upload_tp(client, "p5-missingfile", data)
    assert status in (400, 422), (status, b)
    assert b["error"]["code"] in ("INVALID_INPUT", "INVALID_MANIFEST")
    r = client.get("/environments/p5-missingfile/toolpacks")
    assert r.status == 200 and r.json["items"] == []


def test_upload_manifest_too_large_400(client):
    m = {"tools": {"t": _tool()}}
    mb = json.dumps(m).encode() + b" " * (51 * 1024)
    data = make_zip({"manifest.json": mb, "tools/math.py": PY_TOOLS})
    status, b = upload_tp(client, "p5-bigmanifest", data)
    check_err(status, b, 400, "INVALID_INPUT")


def test_rejected_upload_does_not_consume_version(client):
    env = "p5-noconsume"
    bad = make_zip({"manifest.json": "{oops", "tools/math.py": PY_TOOLS})
    status, _ = upload_tp(client, env, bad)
    assert status == 422
    data, _ = full_pack()
    assert upload_tp_ok(client, env, data)["version"] == 1


# ------------------------------------------------------------ execution

def test_python_tool_executes_and_tracks_state(client):
    env = "p5-exec"
    v = setup_env(client, env)
    content = call("write_result", "file=answer.txt;value=4")
    t = create(client, doc("p5_exec", environment=env, trajectory=traj(content)))
    g = get(client, t["id"])
    d = g["derived"]
    assert d["tool_call_count"] == 1
    assert d["tool_calls"][0]["name"] == "write_result"
    assert d["wd"]["active_toolpack_version"] == v
    assert_state(d, 1, {"answer.txt": b"4\n"})
    assert [s["step_index"] for s in d["wd"]["step_states"]] == [1]
    assert len(d["exec_log"]) == 1
    e = d["exec_log"][0]
    assert set(e) == {"step_index", "call_index", "tool", "status", "exit_code",
                      "runtime_ms", "stderr", "log"}
    assert (e["step_index"], e["call_index"], e["tool"], e["status"]) == (1, 0, "write_result", "ok")
    assert e["exit_code"] == 0
    assert isinstance(e["runtime_ms"], int) and e["runtime_ms"] >= 0
    assert e["stderr"] == "" and e["log"] == "ok"

    status, ct, body = fetch(client, t["id"], 1, "answer.txt")
    assert status == 200, (status, body)
    assert ct.split(";")[0].strip().lower() == "application/octet-stream"
    assert body == b"4\n"


def test_spec_example_hash_matches_formula(client):
    env = "p5-hash"
    setup_env(client, env)
    content = call("write_result", "file=answer.txt;value=4")
    t = create(client, doc("p5_hash", environment=env, trajectory=traj(content)))
    s = state_at(get(client, t["id"])["derived"], 1)
    expected = hashlib.sha256(
        b"answer.txt\n" + hashlib.sha256(b"4\n").hexdigest().encode() + b"\n").hexdigest()
    assert s["after_hash"] == expected


def test_fs_ops_mkdir_mv_rm_applied_in_order(client):
    env = "p5-ops"
    setup_env(client, env)
    t = create(client, doc("p5_ops", environment=env, trajectory=traj(call("shuffle", "x"))))
    d = get(client, t["id"])["derived"]
    assert_state(d, 1, {"sub/dir/c.txt": b"AAA"})
    assert d["exec_log"][0]["log"] == "shuffled"
    status, _, body = fetch(client, t["id"], 1, "sub/dir/c.txt")
    assert status == 200 and body == b"AAA"
    status, _, _ = fetch(client, t["id"], 1, "a.txt")
    assert status == 404


def test_bash_tool_reads_stdin(client):
    env = "p5-bash"
    setup_env(client, env)
    t = create(client, doc("p5_bash", environment=env,
                           trajectory=traj(call("bash_write", "hello.txt"))))
    d = get(client, t["id"])["derived"]
    e = d["exec_log"][0]
    assert e["status"] == "ok", e
    assert e["exit_code"] == 0
    assert e["log"] == "bash:hello.txt"
    assert_state(d, 1, {"bd/hello.txt": b"hi"})
    status, _, body = fetch(client, t["id"], 1, "bd/hello.txt")
    assert status == 200 and body == b"hi"


def test_multiple_calls_and_steps_accumulate(client):
    env = "p5-multi"
    setup_env(client, env)
    a0 = call("write_result", "file=a.txt;value=1") + " and " + call("write_result", "file=b.txt;value=2")
    a1 = call("write_result", "file=a.txt;value=33")
    t = create(client, doc("p5_multi", environment=env, trajectory=traj(a0, a1)))
    d = get(client, t["id"])["derived"]
    assert [(e["step_index"], e["call_index"], e["status"]) for e in d["exec_log"]] == \
        [(1, 0, "ok"), (1, 1, "ok"), (3, 0, "ok")]
    assert_state(d, 1, {"a.txt": b"1\n", "b.txt": b"2\n"})
    assert_state(d, 3, {"a.txt": b"33\n", "b.txt": b"2\n"})
    assert fetch(client, t["id"], 1, "a.txt")[2] == b"1\n"
    assert fetch(client, t["id"], 3, "a.txt")[2] == b"33\n"


def test_error_mid_step_stops_and_keeps_prior_effects(client):
    env = "p5-err"
    setup_env(client, env)
    a0 = (call("write_result", "file=a.txt;value=1") + call("boom", "zz")
          + call("write_result", "file=c.txt;value=3"))
    a1 = call("write_result", "file=d.txt;value=4")
    t = create(client, doc("p5_err", environment=env, trajectory=traj(a0, a1)))
    g = get(client, t["id"])
    d = g["derived"]
    assert d["tool_call_count"] == 4
    log = [(e["step_index"], e["call_index"], e["tool"], e["status"]) for e in d["exec_log"]]
    assert log == [(1, 0, "write_result", "ok"), (1, 1, "boom", "error"),
                   (3, 0, "write_result", "ok")]
    err = d["exec_log"][1]
    assert "kaboom-zz" in err["stderr"]
    assert len(err["stderr"]) <= 500
    assert_state(d, 1, {"a.txt": b"1\n"})
    assert_state(d, 3, {"a.txt": b"1\n", "d.txt": b"4\n"})


def test_timeout_marks_status_and_stops_step(client):
    env = "p5-timeout"
    setup_env(client, env)
    a0 = call("write_result", "file=a.txt;value=1") + call("spin", "") + call("write_result", "file=b.txt;value=2")
    t = create(client, doc("p5_timeout", environment=env, trajectory=traj(a0)))
    g = get(client, t["id"])
    d = g["derived"]
    assert [(e["call_index"], e["status"]) for e in d["exec_log"]] == [(0, "ok"), (1, "timeout")]
    assert d["exec_log"][1]["exit_code"] is None
    assert_state(d, 1, {"a.txt": b"1\n"})


def test_not_found_tool(client):
    env = "p5-notfound"
    setup_env(client, env)
    a0 = call("write_result", "file=a.txt;value=1") + call("missing_tool", "q")
    t = create(client, doc("p5_nf", environment=env, trajectory=traj(a0)))
    d = get(client, t["id"])["derived"]
    assert [(e["call_index"], e["tool"], e["status"]) for e in d["exec_log"]] == \
        [(0, "write_result", "ok"), (1, "missing_tool", "not_found")]
    assert_state(d, 1, {"a.txt": b"1\n"})


def test_invalid_output_missing_fs_ops(client):
    env = "p5-invalid"
    setup_env(client, env)
    a0 = call("no_ops", "") + call("write_result", "file=a.txt;value=1")
    t = create(client, doc("p5_inv", environment=env, trajectory=traj(a0)))
    d = get(client, t["id"])["derived"]
    assert [(e["call_index"], e["status"]) for e in d["exec_log"]] == [(0, "invalid_output")]
    assert_state(d, 1, {})


def test_escaping_path_is_not_applied(client):
    env = "p5-escape"
    setup_env(client, env)
    a0 = call("escape", "") + call("write_result", "file=a.txt;value=1")
    t = create(client, doc("p5_esc", environment=env, trajectory=traj(a0)))
    d = get(client, t["id"])["derived"]
    assert len(d["exec_log"]) == 1
    assert d["exec_log"][0]["status"] != "ok"
    assert_state(d, 1, {})


def test_oversized_tool_output_422(client):
    env = "p5-big"
    setup_env(client, env)
    a0 = call("big", "")
    r = client.post("/trajectories", doc("p5_big", environment=env, trajectory=traj(a0)))
    assert r.status == 422, (r.status, r.json)
    err = r.json["error"]
    assert err["code"] == "VALIDATION_FAILED"
    assert err["field_path"] == "exec[1][0].fs_ops[0].content_b64"


def test_assistant_step_without_calls_not_executed_elsewhere(client):
    env = "p5-noncalls"
    setup_env(client, env)
    tr = [step("user", call("write_result", "file=u.txt;value=1")),
          asst(10, 0.1, 1, call("write_result", "file=a.txt;value=1")),
          step("environment", call("write_result", "file=e.txt;value=1"))]
    t = create(client, doc("p5_nc", environment=env, trajectory=tr))
    d = get(client, t["id"])["derived"]
    assert [e["step_index"] for e in d["exec_log"]] == [1]
    for s in d["wd"]["step_states"]:
        assert tr[s["step_index"]]["role"] == "assistant"
    assert_state(d, 1, {"a.txt": b"1\n"})


def test_no_toolpack_means_empty_wd(client):
    env = "p5-none"
    r = client.post(f"/environments/{env}/versions", {"grammar": G_SPEC, "activate": True})
    assert r.status == 201
    t = create(client, doc("p5_none", environment=env,
                           trajectory=traj(call("write_result", "file=a.txt;value=1"))))
    d = get(client, t["id"])["derived"]
    assert d["tool_call_count"] == 1
    assert d["wd"] == {"step_states": [], "active_toolpack_version": None}
    assert d["exec_log"] == []
    status, _, body = fetch(client, t["id"], 1, "a.txt")
    assert status == 409, (status, body)
    assert json.loads(body)["error"]["code"] == "NOT_EXECUTED"


def test_activation_does_not_retro_execute(client):
    env = "p5-retro"
    r = client.post(f"/environments/{env}/versions", {"grammar": G_SPEC, "activate": True})
    assert r.status == 201
    data, _ = full_pack()
    upload_tp_ok(client, env, data)
    t = create(client, doc("p5_retro", environment=env,
                           trajectory=traj(call("write_result", "file=a.txt;value=1"))))
    assert activate_tp(client, env, 1).status == 200
    d = get(client, t["id"])["derived"]
    assert d["wd"]["step_states"] == [] and d["wd"]["active_toolpack_version"] is None
    assert d["exec_log"] == []
    status, _, _ = fetch(client, t["id"], 1, "a.txt")
    assert status == 409


def test_append_executes_new_steps_and_persists_wd(client):
    env = "p5-append"
    v = setup_env(client, env)
    d0 = doc("p5_app", environment=env, trajectory=traj(call("write_result", "file=a.txt;value=1")))
    d0["status"] = "in_progress"
    t = create(client, d0)
    r = client.post(f"/trajectories/{t['id']}/steps",
                    {"steps": [asst(50, 1.0, 1, call("write_result", "file=b.txt;value=2"))]},
                    headers=ifm(1))
    assert r.status == 200, (r.status, r.json)
    d = get(client, t["id"])["derived"]
    assert d["wd"]["active_toolpack_version"] == v
    assert [(e["step_index"], e["status"]) for e in d["exec_log"]] == [(1, "ok"), (3, "ok")]
    assert_state(d, 1, {"a.txt": b"1\n"})
    assert_state(d, 3, {"a.txt": b"1\n", "b.txt": b"2\n"})
    assert fetch(client, t["id"], 3, "a.txt")[2] == b"1\n"
    assert fetch(client, t["id"], 1, "b.txt")[0] == 404


def test_fork_starts_from_parent_snapshot_and_is_isolated(client):
    env = "p5-fork"
    setup_env(client, env)
    parent = create(client, doc("p5_fork", environment=env, trajectory=traj(
        call("write_result", "file=a.txt;value=1"),
        call("write_result", "file=p.txt;value=9"))))
    r = client.post(f"/trajectories/{parent['id']}/fork",
                    {"up_to_step": 2, "status": "in_progress",
                     "append": [asst(50, 1.0, 1, call("write_result", "file=a.txt;value=7")
                                     + call("write_result", "file=f.txt;value=5"))]},
                    headers=ifm(1))
    assert r.status == 201, (r.status, r.json)
    child_id = r.json["id"]
    cd = get(client, child_id)["derived"]
    assert_state(cd, 3, {"a.txt": b"7\n", "f.txt": b"5\n"})
    assert fetch(client, child_id, 3, "a.txt")[2] == b"7\n"
    assert fetch(client, child_id, 3, "p.txt")[0] == 404
    # parent unaffected
    pd = get(client, parent["id"])["derived"]
    assert_state(pd, 1, {"a.txt": b"1\n"})
    assert_state(pd, 3, {"a.txt": b"1\n", "p.txt": b"9\n"})
    assert fetch(client, parent["id"], 3, "a.txt")[2] == b"1\n"
    assert fetch(client, parent["id"], 3, "f.txt")[0] == 404

    # appending to the fork keeps evolving its own WD
    r = client.post(f"/trajectories/{child_id}/steps",
                    {"steps": [asst(60, 2.0, 1, call("write_result", "file=g.txt;value=6"))]},
                    headers=ifm(1))
    assert r.status == 200, (r.status, r.json)
    cd = get(client, child_id)["derived"]
    assert_state(cd, 4, {"a.txt": b"7\n", "f.txt": b"5\n", "g.txt": b"6\n"})
    pd2 = get(client, parent["id"])["derived"]
    assert pd2["wd"] == pd["wd"]


def test_active_toolpack_version_reflects_most_recent_execution(client):
    env = "p5-recent"
    setup_env(client, env)
    d0 = doc("p5_recent", environment=env,
             trajectory=traj(call("write_result", "file=a.txt;value=1")))
    d0["status"] = "in_progress"
    t = create(client, d0)
    data, _ = full_pack()
    v2 = upload_tp_ok(client, env, data)["version"]
    assert v2 == 2
    assert get(client, t["id"])["derived"]["wd"]["active_toolpack_version"] == 1
    assert activate_tp(client, env, 2).status == 200
    assert get(client, t["id"])["derived"]["wd"]["active_toolpack_version"] == 1
    r = client.post(f"/trajectories/{t['id']}/steps",
                    {"steps": [asst(50, 1.0, 1, call("write_result", "file=b.txt;value=2"))]},
                    headers=ifm(1))
    assert r.status == 200
    d = get(client, t["id"])["derived"]
    assert d["wd"]["active_toolpack_version"] == 2
    assert_state(d, 3, {"a.txt": b"1\n", "b.txt": b"2\n"})


# ------------------------------------------------------------ files endpoint errors

def test_files_endpoint_errors(client):
    env = "p5-fileerr"
    setup_env(client, env)
    t = create(client, doc("p5_fe", environment=env,
                           trajectory=traj(call("write_result", "file=a.txt;value=1"))))
    tid = t["id"]
    for sidx, path in ((None, "a.txt"), (1, None), (None, None)):
        status, _, body = fetch(client, tid, sidx, path)
        assert status == 400, (sidx, path, status, body)
        assert json.loads(body)["error"]["code"] == "INVALID_QUERY"
    status, _, body = fetch(client, tid, 1, "nope.txt")
    assert status == 404 and json.loads(body)["error"]["code"] == "NOT_FOUND"
    status, _, body = fetch(client, tid, 7, "a.txt")
    assert status == 404 and json.loads(body)["error"]["code"] == "NOT_FOUND"
    status, _, body = fetch(client, "00000000-0000-4000-8000-000000000000", 1, "a.txt")
    assert status == 404 and json.loads(body)["error"]["code"] == "NOT_FOUND"


# ------------------------------------------------------------ search

def test_search_toolpack_version_filter_and_field(client):
    env = "p5-search"
    setup_env(client, env)
    t1 = create(client, doc("p5_search_task", environment=env,
                            trajectory=traj(call("write_result", "file=a.txt;value=1"))))
    data, _ = full_pack()
    upload_tp_ok(client, env, data)
    assert activate_tp(client, env, 2).status == 200
    t2 = create(client, doc("p5_search_task", environment=env,
                            trajectory=traj(call("write_result", "file=a.txt;value=1"))))
    other = create(client, doc("p5_search_task", environment="p5-search-none"))

    r = client.get("/trajectories?" + qs(task="p5_search_task", limit=100))
    assert r.status == 200, (r.status, r.json)
    by_id = {it["id"]: it for it in r.json["items"]}
    assert by_id[t1["id"]]["toolpack_version"] == 1
    assert by_id[t2["id"]]["toolpack_version"] == 2
    assert by_id[other["id"]]["toolpack_version"] is None

    r = client.get("/trajectories?" + qs(task="p5_search_task", toolpack_version=2, limit=100))
    assert r.status == 200, (r.status, r.json)
    assert {it["id"] for it in r.json["items"]} == {t2["id"]}
    r = client.get("/trajectories?" + qs(environment=env, toolpack_version=1, limit=100))
    assert r.status == 200
    assert {it["id"] for it in r.json["items"]} == {t1["id"]}
