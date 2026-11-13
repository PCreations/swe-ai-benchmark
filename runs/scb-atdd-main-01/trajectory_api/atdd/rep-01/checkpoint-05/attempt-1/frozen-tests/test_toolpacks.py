"""Part 5: environment toolpacks and deterministic tool execution."""
import base64
import hashlib
import io
import json
import urllib.parse
import zipfile

import pytest

from conftest import make_doc, step
from test_create_and_get import TS_Z, assert_error, assert_json
from test_tool_grammars import _COMMON

ENV = "local-sim"
MISSING_ID = "2f6d1f7c-7a71-4d8e-a2ae-2b7a5b3d6c44"

# <tool NAME args="ARGS"/>
GRAMMAR = (
    'TOOL_CALL = "<tool ", TOOL_NAME, " args=", \'"\', TOOL_ARGS, \'"\', "/>";\n'
    'TOOL_NAME = letter, { letter | digit | "_" };\n'
    'TOOL_ARGS = { letter | digit | " " | "=" | ";" | "_" | "-" | "." | "/" };\n'
    + _COMMON
)

PY_TOOLS = r'''
import base64


def _kv(args_raw):
    out = {}
    for part in args_raw.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k] = v
    return out


def write_result(args_raw: str):
    kv = _kv(args_raw)
    content = (kv["value"] + "\n").encode("utf-8")
    return {
        "fs_ops": [{"op": "write", "path": kv["file"],
                    "content_b64": base64.b64encode(content).decode("ascii"),
                    "mode": "0644"}],
        "log": "ok",
    }


def shuffle(args_raw: str):
    b = lambda s: base64.b64encode(s.encode("utf-8")).decode("ascii")
    return {
        "fs_ops": [
            {"op": "mkdir", "path": "sub/dir", "mode": "0755"},
            {"op": "write", "path": "sub/dir/one.txt", "content_b64": b("one"), "mode": "0644"},
            {"op": "write", "path": "tmp.txt", "content_b64": b("temp"), "mode": "0644"},
            {"op": "write", "path": "z.txt", "content_b64": b("zz"), "mode": "0644"},
            {"op": "mv", "src": "tmp.txt", "dst": "moved.txt"},
            {"op": "rm", "path": "z.txt"},
        ],
        "log": "shuffled",
    }


def remove(args_raw: str):
    return {"fs_ops": [{"op": "rm", "path": _kv(args_raw)["file"]}], "log": "removed"}


def boom(args_raw: str):
    raise RuntimeError("kaboom")


def badout(args_raw: str):
    return {"log": "no ops here"}


def notdict(args_raw: str):
    return "just a string"


def spin(args_raw: str):
    x = 0
    while True:
        x += 1


def escape(args_raw: str):
    return {"fs_ops": [{"op": "write", "path": "../escaped.txt",
                        "content_b64": base64.b64encode(b"x").decode("ascii"), "mode": "0644"}],
            "log": ""}


def big(args_raw: str):
    data = b"a" * (600 * 1024)
    return {"fs_ops": [{"op": "write", "path": "big.bin",
                        "content_b64": base64.b64encode(data).decode("ascii"), "mode": "0644"}],
            "log": ""}
'''

BASH_TOOL = """#!/bin/bash
read -r ARGS
printf '{"fs_ops":[{"op":"write","path":"%s","content_b64":"YmFzaAo=","mode":"0644"}],"log":"bash ok"}' "$ARGS"
"""

BASH_FAIL = """#!/bin/bash
echo "bash went wrong" 1>&2
exit 3
"""


def manifest():
    py = lambda fn, **kw: dict({"runtime": "python", "entrypoint": "tools/t.py::" + fn}, **kw)
    return {
        "tools": {
            "write_result": py("write_result", timeout_ms=5000),
            "shuffle": py("shuffle"),
            "remove": py("remove"),
            "boom": py("boom"),
            "badout": py("badout"),
            "notdict": py("notdict"),
            "spin": py("spin", timeout_ms=500),
            "escape": py("escape"),
            "big": py("big"),
            "bwrite": {"runtime": "bash", "entrypoint": "tools/bwrite.sh", "timeout_ms": 5000},
            "bfail": {"runtime": "bash", "entrypoint": "tools/bfail.sh"},
        }
    }


def make_zip(files, manifest_obj=None, manifest_raw=None):
    """files: {path: (bytes, executable)}"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        if manifest_raw is None and manifest_obj is not None:
            manifest_raw = json.dumps(manifest_obj, sort_keys=True).encode("utf-8")
        if manifest_raw is not None:
            zi = zipfile.ZipInfo("manifest.json", date_time=(2025, 1, 1, 0, 0, 0))
            zi.external_attr = 0o644 << 16
            z.writestr(zi, manifest_raw)
        for path, (data, exe) in sorted(files.items()):
            zi = zipfile.ZipInfo(path, date_time=(2025, 1, 1, 0, 0, 0))
            zi.external_attr = (0o755 if exe else 0o644) << 16
            zi.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(zi, data)
    return buf.getvalue(), manifest_raw


def default_files():
    return {
        "tools/t.py": (PY_TOOLS.encode("utf-8"), False),
        "tools/bwrite.sh": (BASH_TOOL.encode("utf-8"), True),
        "tools/bfail.sh": (BASH_FAIL.encode("utf-8"), True),
    }


def default_zip():
    return make_zip(default_files(), manifest())


def q(env):
    return urllib.parse.quote(env, safe="")


def upload_pack(client, data, env=ENV, ctype="application/zip"):
    return client.post("/environments/%s/toolpacks" % q(env), raw=data,
                       headers={"Content-Type": ctype})


def activate(client, version, env=ENV):
    return client.post("/environments/%s/toolpacks/%d/activate" % (q(env), version))


def setup_env(client, env=ENV, grammar=True):
    if grammar:
        r = client.post("/environments/%s/versions" % q(env), {"grammar": GRAMMAR, "activate": True})
        assert r.status == 201, r.body
    data, _ = default_zip()
    r = upload_pack(client, data, env=env)
    assert r.status == 201, r.body
    v = r.json()["version"]
    r = activate(client, v, env=env)
    assert r.status == 200, r.body
    return v


def tc(name, args):
    return '<tool %s args="%s"/>' % (name, args)


def a(content):
    return step("assistant", content, 1, 10, 0.001)


def create(client, trajectory, status="finalized", env=ENV):
    r = client.post("/trajectories", make_doc(status=status, trajectory=trajectory, environment=env))
    assert r.status == 201, r.body
    return r.json()["id"]


def get(client, tid):
    r = client.get("/trajectories/" + tid)
    assert r.status == 200, r.body
    return r.json()


def wd(body):
    return body["derived"]["wd"]


def state_for(body, idx):
    for s in wd(body)["step_states"]:
        if s["step_index"] == idx:
            return s
    raise AssertionError("no step state for %d: %r" % (idx, wd(body)))


def expected_hash(files):
    h = hashlib.sha256()
    for path in sorted(files):
        h.update(path.encode("utf-8") + b"\n" + hashlib.sha256(files[path]).hexdigest().encode("ascii") + b"\n")
    return h.hexdigest()


def assert_state(state, files):
    assert state["files"] == [{"path": p, "bytes": len(files[p])} for p in sorted(files)]
    assert state["after_hash"] == expected_hash(files)


def fetch(client, tid, step_index, path):
    return client.get("/trajectories/%s/files?%s" % (
        tid, urllib.parse.urlencode({"step_index": step_index, "path": path})))


def logs_for(body, idx):
    return [e for e in body["derived"]["exec_log"] if e["step_index"] == idx]


# ---------------------------------------------------------------- upload / activate / list

def test_upload_toolpack_response(client):
    data, mraw = default_zip()
    r = upload_pack(client, data)
    assert r.status == 201, r.body
    assert_json(r)
    b = r.json()
    assert b["environment"] == ENV
    assert b["version"] == 1
    assert b["active"] is False
    assert TS_Z.match(b["created_at"]) and b["created_at"].endswith("Z")
    assert b["manifest_sha256"] == hashlib.sha256(mraw).hexdigest()
    assert b["archive_len"] == len(data)


def test_upload_versions_increment_per_environment(client):
    data, _ = default_zip()
    assert upload_pack(client, data).json()["version"] == 1
    assert upload_pack(client, data).json()["version"] == 2
    assert upload_pack(client, data, env="other-env").json()["version"] == 1
    assert upload_pack(client, data).json()["version"] == 3


def test_toolpack_versions_independent_of_grammar_versions(client):
    for _ in range(2):
        r = client.post("/environments/%s/versions" % ENV, {"grammar": GRAMMAR})
        assert r.status == 201
    data, _ = default_zip()
    r = upload_pack(client, data)
    assert r.status == 201
    assert r.json()["version"] == 1


def test_activate_and_list(client):
    data, _ = default_zip()
    upload_pack(client, data)
    upload_pack(client, data)
    r = activate(client, 2)
    assert r.status == 200, r.body
    assert_json(r)
    b = r.json()
    assert b["environment"] == ENV
    assert b["active_version"] == 2
    assert TS_Z.match(b["activated_at"])
    r = client.get("/environments/%s/toolpacks" % ENV)
    assert r.status == 200
    assert_json(r)
    lb = r.json()
    assert lb["environment"] == ENV
    assert lb["active_version"] == 2
    items = lb["items"]
    assert [i["version"] for i in items] == [2, 1]
    assert [i["active"] for i in items] == [True, False]
    for i in items:
        assert TS_Z.match(i["created_at"])


def test_activate_switches_single_active(client):
    data, _ = default_zip()
    upload_pack(client, data)
    upload_pack(client, data)
    assert activate(client, 1).status == 200
    assert activate(client, 2).status == 200
    lb = client.get("/environments/%s/toolpacks" % ENV).json()
    assert lb["active_version"] == 2
    assert {i["version"]: i["active"] for i in lb["items"]} == {1: False, 2: True}


def test_list_before_activation_has_null_active(client):
    data, _ = default_zip()
    upload_pack(client, data)
    lb = client.get("/environments/%s/toolpacks" % ENV).json()
    assert lb["active_version"] is None
    assert lb["items"][0]["version"] == 1
    assert lb["items"][0]["active"] is False


def test_activate_already_active_conflict(client):
    data, _ = default_zip()
    upload_pack(client, data)
    assert activate(client, 1).status == 200
    assert_error(activate(client, 1), 409, "CONFLICT")


def test_activate_missing_version_not_found(client):
    data, _ = default_zip()
    upload_pack(client, data)
    assert_error(activate(client, 7), 404, "NOT_FOUND")
    assert_error(activate(client, 1, env="no-such-env"), 404, "NOT_FOUND")


def test_upload_wrong_content_type_unsupported(client):
    data, _ = default_zip()
    assert_error(upload_pack(client, data, ctype="application/json"), 415, "UNSUPPORTED_MEDIA_TYPE")


def test_upload_not_a_zip_unsupported(client):
    assert_error(upload_pack(client, b"this is definitely not a zip archive"),
                 415, "UNSUPPORTED_MEDIA_TYPE")


def test_upload_missing_manifest_invalid_input(client):
    data, _ = make_zip(default_files(), None)
    assert_error(upload_pack(client, data), 400, "INVALID_INPUT")


def test_upload_too_large_invalid_input(client):
    files = default_files()
    # stored (not compressed) random-ish payload > 10 MB
    blob = hashlib.sha256(b"seed").digest() * (11 * 1024 * 1024 // 32)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        z.writestr("manifest.json", json.dumps(manifest()))
        for p, (d, _) in files.items():
            z.writestr(p, d)
        z.writestr("tools/blob.bin", blob)
    data = buf.getvalue()
    assert len(data) > 10 * 1024 * 1024
    assert_error(upload_pack(client, data), 400, "INVALID_INPUT")


def _bad_manifest_cases():
    good = manifest()
    cases = {}
    cases["not_json"] = b"{not json"
    m = json.loads(json.dumps(good)); m["extra"] = 1
    cases["unknown_top_field"] = m
    m = json.loads(json.dumps(good)); m["tools"]["write_result"]["color"] = "red"
    cases["unknown_tool_field"] = m
    cases["empty_tools"] = {"tools": {}}
    cases["missing_tools"] = {}
    m = json.loads(json.dumps(good)); m["tools"]["bad-name"] = m["tools"]["write_result"]
    cases["bad_tool_name"] = m
    m = json.loads(json.dumps(good)); m["tools"]["write_result"]["runtime"] = "ruby"
    cases["bad_runtime"] = m
    m = json.loads(json.dumps(good)); m["tools"]["write_result"]["timeout_ms"] = 50
    cases["timeout_too_small"] = m
    m = json.loads(json.dumps(good)); m["tools"]["write_result"]["timeout_ms"] = 60001
    cases["timeout_too_large"] = m
    m = json.loads(json.dumps(good)); m["tools"]["write_result"]["entrypoint"] = "../t.py::write_result"
    cases["path_dotdot"] = m
    m = json.loads(json.dumps(good)); m["tools"]["write_result"]["entrypoint"] = "/tools/t.py::write_result"
    cases["path_absolute"] = m
    m = json.loads(json.dumps(good)); del m["tools"]["write_result"]["runtime"]
    cases["missing_runtime"] = m
    return cases


@pytest.mark.parametrize("case", sorted(_bad_manifest_cases()))
def test_upload_invalid_manifest(client, case):
    m = _bad_manifest_cases()[case]
    if isinstance(m, bytes):
        data, _ = make_zip(default_files(), manifest_raw=m)
    else:
        data, _ = make_zip(default_files(), m)
    assert_error(upload_pack(client, data), 422, "INVALID_MANIFEST")


# ---------------------------------------------------------------- execution

def test_python_tool_executes_and_records_state(client):
    v = setup_env(client)
    traj = [step("system", "s"), step("user", "u"),
            a(tc("write_result", "file=answer.txt;value=4")), step("environment", "e")]
    tid = create(client, traj)
    b = get(client, tid)
    d = b["derived"]
    assert d["tool_call_count"] == 1
    assert d["tool_calls"][0]["name"] == "write_result"
    assert wd(b)["active_toolpack_version"] == v
    assert [s["step_index"] for s in wd(b)["step_states"]] == [2]
    assert_state(state_for(b, 2), {"answer.txt": b"4\n"})
    log = d["exec_log"]
    assert len(log) == 1
    e = log[0]
    assert e["step_index"] == 2 and e["call_index"] == 0 and e["tool"] == "write_result"
    assert e["status"] == "ok"
    assert e["exit_code"] == 0
    assert isinstance(e["runtime_ms"], int) and e["runtime_ms"] >= 0
    assert e["stderr"] == ""
    assert e["log"] == "ok"


def test_fetch_file_snapshot(client):
    setup_env(client)
    tid = create(client, [step("user", "u"), a(tc("write_result", "file=answer.txt;value=4"))])
    r = fetch(client, tid, 1, "answer.txt")
    assert r.status == 200, r.body
    assert r.content_type.split(";")[0].strip() == "application/octet-stream"
    assert r.body == b"4\n"


def test_step_states_only_for_assistant_steps_and_cumulative(client):
    setup_env(client)
    traj = [step("user", tc("write_result", "file=user.txt;value=1")),
            a(tc("write_result", "file=a.txt;value=1")),
            step("environment", tc("write_result", "file=env.txt;value=1")),
            a("no tools here"),
            a(tc("write_result", "file=b.txt;value=22"))]
    tid = create(client, traj)
    b = get(client, tid)
    assert [s["step_index"] for s in wd(b)["step_states"]] == [1, 3, 4]
    assert_state(state_for(b, 1), {"a.txt": b"1\n"})
    assert_state(state_for(b, 3), {"a.txt": b"1\n"})
    assert_state(state_for(b, 4), {"a.txt": b"1\n", "b.txt": b"22\n"})
    # snapshot per step
    assert fetch(client, tid, 1, "a.txt").body == b"1\n"
    assert fetch(client, tid, 1, "b.txt").status == 404
    assert fetch(client, tid, 4, "b.txt").body == b"22\n"


def test_multiple_calls_in_order_and_overwrite(client):
    setup_env(client)
    content = (tc("write_result", "file=x.txt;value=first") + " then "
               + tc("write_result", "file=x.txt;value=second"))
    tid = create(client, [a(content)])
    b = get(client, tid)
    assert_state(state_for(b, 0), {"x.txt": b"second\n"})
    assert [(e["call_index"], e["status"]) for e in logs_for(b, 0)] == [(0, "ok"), (1, "ok")]
    assert fetch(client, tid, 0, "x.txt").body == b"second\n"


def test_fs_ops_mkdir_write_mv_rm(client):
    setup_env(client)
    tid = create(client, [a(tc("shuffle", "x"))])
    b = get(client, tid)
    assert_state(state_for(b, 0), {"moved.txt": b"temp", "sub/dir/one.txt": b"one"})
    assert logs_for(b, 0)[0]["log"] == "shuffled"
    assert fetch(client, tid, 0, "sub/dir/one.txt").body == b"one"
    assert fetch(client, tid, 0, "tmp.txt").status == 404


def test_rm_in_later_step(client):
    setup_env(client)
    tid = create(client, [a(tc("write_result", "file=a.txt;value=1")
                            + tc("write_result", "file=b.txt;value=2")),
                          a(tc("remove", "file=a.txt"))])
    b = get(client, tid)
    assert_state(state_for(b, 0), {"a.txt": b"1\n", "b.txt": b"2\n"})
    assert_state(state_for(b, 1), {"b.txt": b"2\n"})
    assert fetch(client, tid, 0, "a.txt").body == b"1\n"
    assert fetch(client, tid, 1, "a.txt").status == 404


def test_bash_tool_reads_stdin(client):
    setup_env(client)
    tid = create(client, [a(tc("bwrite", "from_bash.txt"))])
    b = get(client, tid)
    e = logs_for(b, 0)[0]
    assert e["status"] == "ok", e
    assert e["exit_code"] == 0
    assert e["log"] == "bash ok"
    assert_state(state_for(b, 0), {"from_bash.txt": b"bash\n"})
    assert fetch(client, tid, 0, "from_bash.txt").body == b"bash\n"


def test_empty_wd_hash_for_step_without_effects(client):
    setup_env(client)
    tid = create(client, [a("nothing to do")])
    b = get(client, tid)
    st = state_for(b, 0)
    assert st["files"] == []
    assert st["after_hash"] == hashlib.sha256(b"").hexdigest()
    assert b["derived"]["exec_log"] == []


# ---------------------------------------------------------------- failures

def test_failure_mid_step_partial_apply(client):
    setup_env(client)
    content = (tc("write_result", "file=first.txt;value=1")
               + tc("spin", "x")
               + tc("write_result", "file=third.txt;value=3"))
    tid = create(client, [a(content), a(tc("write_result", "file=next.txt;value=9"))])
    b = get(client, tid)
    log0 = logs_for(b, 0)
    assert [(e["call_index"], e["tool"], e["status"]) for e in log0] == [
        (0, "write_result", "ok"), (1, "spin", "timeout")]
    assert log0[1]["exit_code"] is None
    assert_state(state_for(b, 0), {"first.txt": b"1\n"})
    # later steps keep executing from the partial state
    assert_state(state_for(b, 1), {"first.txt": b"1\n", "next.txt": b"9\n"})
    assert fetch(client, tid, 0, "third.txt").status == 404


def test_python_exception_is_error(client):
    setup_env(client)
    content = tc("write_result", "file=a.txt;value=1") + tc("boom", "x") + tc("write_result", "file=b.txt;value=2")
    tid = create(client, [a(content)])
    b = get(client, tid)
    log0 = logs_for(b, 0)
    assert [e["status"] for e in log0] == ["ok", "error"]
    assert "kaboom" in log0[1]["stderr"]
    assert len(log0[1]["stderr"]) <= 500
    assert_state(state_for(b, 0), {"a.txt": b"1\n"})


def test_bash_nonzero_exit_is_error(client):
    setup_env(client)
    tid = create(client, [a(tc("bfail", "x") + tc("write_result", "file=a.txt;value=1"))])
    b = get(client, tid)
    log0 = logs_for(b, 0)
    assert len(log0) == 1
    assert log0[0]["status"] == "error"
    assert log0[0]["exit_code"] == 3
    assert "bash went wrong" in log0[0]["stderr"]
    assert_state(state_for(b, 0), {})


def test_unknown_tool_not_found(client):
    setup_env(client)
    tid = create(client, [a(tc("no_such_tool", "x") + tc("write_result", "file=a.txt;value=1"))])
    b = get(client, tid)
    log0 = logs_for(b, 0)
    assert len(log0) == 1
    assert log0[0]["tool"] == "no_such_tool"
    assert log0[0]["status"] == "not_found"
    assert_state(state_for(b, 0), {})


@pytest.mark.parametrize("tool", ["badout", "notdict"])
def test_invalid_output(client, tool):
    setup_env(client)
    tid = create(client, [a(tc("write_result", "file=a.txt;value=1") + tc(tool, "x"))])
    b = get(client, tid)
    assert [e["status"] for e in logs_for(b, 0)] == ["ok", "invalid_output"]
    assert_state(state_for(b, 0), {"a.txt": b"1\n"})


def test_escaping_path_not_applied(client):
    setup_env(client)
    tid = create(client, [a(tc("escape", "x"))])
    b = get(client, tid)
    e = logs_for(b, 0)[0]
    assert e["status"] != "ok"
    assert_state(state_for(b, 0), {})


def test_content_size_limit_validation_failed(client):
    setup_env(client)
    r = client.post("/trajectories", make_doc(trajectory=[
        step("user", "u"), a(tc("write_result", "file=a.txt;value=1") + tc("big", "x"))]))
    assert_error(r, 422, "VALIDATION_FAILED", "exec[1][1].fs_ops[0].content_b64")


# ---------------------------------------------------------------- no toolpack / activation

def test_no_toolpack_no_execution(client):
    r = client.post("/environments/%s/versions" % ENV, {"grammar": GRAMMAR, "activate": True})
    assert r.status == 201
    tid = create(client, [a(tc("write_result", "file=a.txt;value=1"))])
    b = get(client, tid)
    assert b["derived"]["tool_call_count"] == 1
    assert wd(b) == {"step_states": [], "active_toolpack_version": None}
    assert b["derived"]["exec_log"] == []
    assert_error(fetch(client, tid, 0, "a.txt"), 409, "NOT_EXECUTED")


def test_uploaded_but_inactive_toolpack_not_used(client):
    r = client.post("/environments/%s/versions" % ENV, {"grammar": GRAMMAR, "activate": True})
    assert r.status == 201
    data, _ = default_zip()
    assert upload_pack(client, data).status == 201
    tid = create(client, [a(tc("write_result", "file=a.txt;value=1"))])
    b = get(client, tid)
    assert wd(b)["step_states"] == []
    assert wd(b)["active_toolpack_version"] is None


def test_toolpack_for_other_environment_not_used(client):
    setup_env(client, env="other-env")
    r = client.post("/environments/%s/versions" % ENV, {"grammar": GRAMMAR, "activate": True})
    assert r.status == 201
    tid = create(client, [a(tc("write_result", "file=a.txt;value=1"))])
    b = get(client, tid)
    assert wd(b)["active_toolpack_version"] is None


def test_activation_does_not_retro_execute(client):
    r = client.post("/environments/%s/versions" % ENV, {"grammar": GRAMMAR, "activate": True})
    assert r.status == 201
    tid = create(client, [a(tc("write_result", "file=a.txt;value=1"))], status="in_progress")
    data, _ = default_zip()
    upload_pack(client, data)
    assert activate(client, 1).status == 200
    b = get(client, tid)
    assert wd(b)["step_states"] == []
    assert wd(b)["active_toolpack_version"] is None
    # append executes the new step
    r = client.post("/trajectories/%s/steps" % tid,
                    {"steps": [a(tc("write_result", "file=b.txt;value=2"))]},
                    headers={"If-Match": 'W/"1"'})
    assert r.status == 200, r.body
    b = get(client, tid)
    assert wd(b)["active_toolpack_version"] == 1
    idxs = [s["step_index"] for s in wd(b)["step_states"]]
    assert 1 in idxs and 0 not in idxs
    st = state_for(b, 1)
    assert {"path": "b.txt", "bytes": 2} in st["files"]
    assert fetch(client, tid, 1, "b.txt").body == b"2\n"


def test_active_version_reflects_most_recent_execution(client):
    setup_env(client)  # version 1 active
    tid = create(client, [a(tc("write_result", "file=a.txt;value=1"))], status="in_progress")
    assert wd(get(client, tid))["active_toolpack_version"] == 1
    data, _ = default_zip()
    assert upload_pack(client, data).json()["version"] == 2
    assert activate(client, 2).status == 200
    assert wd(get(client, tid))["active_toolpack_version"] == 1
    r = client.post("/trajectories/%s/steps" % tid,
                    {"steps": [a(tc("write_result", "file=b.txt;value=2"))]},
                    headers={"If-Match": 'W/"1"'})
    assert r.status == 200, r.body
    b = get(client, tid)
    assert wd(b)["active_toolpack_version"] == 2
    assert_state(state_for(b, 1), {"a.txt": b"1\n", "b.txt": b"2\n"})


# ---------------------------------------------------------------- append / fork

def test_append_persists_wd(client):
    setup_env(client)
    tid = create(client, [step("user", "u"), a(tc("write_result", "file=a.txt;value=1"))],
                 status="in_progress")
    r = client.post("/trajectories/%s/steps" % tid,
                    {"steps": [step("environment", "e"), a(tc("write_result", "file=b.txt;value=2"))]},
                    headers={"If-Match": 'W/"1"'})
    assert r.status == 200, r.body
    b = get(client, tid)
    assert [s["step_index"] for s in wd(b)["step_states"]] == [1, 3]
    assert_state(state_for(b, 1), {"a.txt": b"1\n"})
    assert_state(state_for(b, 3), {"a.txt": b"1\n", "b.txt": b"2\n"})
    assert [(e["step_index"], e["status"]) for e in b["derived"]["exec_log"]] == [(1, "ok"), (3, "ok")]
    assert fetch(client, tid, 3, "a.txt").body == b"1\n"


def test_fork_starts_from_parent_snapshot(client):
    setup_env(client)
    parent = create(client, [step("user", "u"),
                             a(tc("write_result", "file=a.txt;value=1")),
                             step("environment", "e"),
                             a(tc("write_result", "file=b.txt;value=2"))])
    r = client.post("/trajectories/%s/fork" % parent,
                    {"up_to_step": 2, "append": [a(tc("write_result", "file=c.txt;value=3")
                                                   + tc("remove", "file=a.txt"))]},
                    headers={"If-Match": 'W/"1"'})
    assert r.status == 201, r.body
    fid = r.json()["id"]
    fb = get(client, fid)
    assert wd(fb)["active_toolpack_version"] == 1
    assert_state(state_for(fb, 3), {"c.txt": b"3\n"})
    assert fetch(client, fid, 3, "c.txt").body == b"3\n"
    assert fetch(client, fid, 3, "b.txt").status == 404
    # parent is unaffected
    pb = get(client, parent)
    assert_state(state_for(pb, 1), {"a.txt": b"1\n"})
    assert_state(state_for(pb, 3), {"a.txt": b"1\n", "b.txt": b"2\n"})
    assert fetch(client, parent, 3, "a.txt").body == b"1\n"
    assert fetch(client, parent, 3, "c.txt").status == 404


def test_fork_snapshot_keeps_parent_files(client):
    setup_env(client)
    parent = create(client, [a(tc("write_result", "file=a.txt;value=1")),
                             a(tc("write_result", "file=b.txt;value=2"))])
    r = client.post("/trajectories/%s/fork" % parent,
                    {"up_to_step": 0, "append": [a(tc("write_result", "file=c.txt;value=3"))]},
                    headers={"If-Match": 'W/"1"'})
    assert r.status == 201, r.body
    fid = r.json()["id"]
    fb = get(client, fid)
    assert_state(state_for(fb, 1), {"a.txt": b"1\n", "c.txt": b"3\n"})
    assert fetch(client, fid, 1, "a.txt").body == b"1\n"


# ---------------------------------------------------------------- files endpoint errors

def test_files_endpoint_errors(client):
    setup_env(client)
    tid = create(client, [step("user", "u"), a(tc("write_result", "file=a.txt;value=1"))])
    assert_error(client.get("/trajectories/%s/files?step_index=1" % tid), 400, "INVALID_QUERY")
    assert_error(client.get("/trajectories/%s/files?path=a.txt" % tid), 400, "INVALID_QUERY")
    assert_error(client.get("/trajectories/%s/files" % tid), 400, "INVALID_QUERY")
    assert_error(fetch(client, tid, 1, "missing.txt"), 404, "NOT_FOUND")
    assert_error(fetch(client, tid, 0, "a.txt"), 404, "NOT_FOUND")   # non-assistant step
    assert_error(fetch(client, tid, 9, "a.txt"), 404, "NOT_FOUND")   # out of range
    assert_error(fetch(client, MISSING_ID, 1, "a.txt"), 404, "NOT_FOUND")


# ---------------------------------------------------------------- search

def test_search_toolpack_version_filter(client):
    setup_env(client)
    with_tp = create(client, [a(tc("write_result", "file=a.txt;value=1"))])
    without = create(client, [a("x")], env="no-pack-env")
    r = client.get("/trajectories?toolpack_version=1")
    assert r.status == 200, r.body
    items = r.json()["items"]
    assert {i["id"] for i in items} == {with_tp}
    assert items[0]["toolpack_version"] == 1
    r = client.get("/trajectories?environment=no-pack-env")
    assert r.status == 200
    items = r.json()["items"]
    assert [i["id"] for i in items] == [without]
    assert items[0]["toolpack_version"] is None
    r = client.get("/trajectories?toolpack_version=2")
    assert r.status == 200
    assert r.json()["items"] == []
