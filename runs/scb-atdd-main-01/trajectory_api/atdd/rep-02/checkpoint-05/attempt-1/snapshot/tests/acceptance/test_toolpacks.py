"""Acceptance tests for Part 5: environment toolpacks and step-wise tool execution."""
import base64
import copy
import hashlib
import io
import json
import os
import urllib.parse
import zipfile

import pytest

from conftest import Server
from traj_helpers import ZTS_RE, asst, assert_error, simple_doc, step

SPEC_GRAMMAR = ("TOOL_CALL = '<tool ', TOOL_NAME, ' args=\"', TOOL_ARGS, '\"/>'; "
                "TOOL_NAME = letter , { letter | digit | '_' }; "
                "TOOL_ARGS = { ? any char except '\"' ? };")

EMPTY_HASH = hashlib.sha256(b"").hexdigest()

PY_TOOLS = r'''
import base64
import os


def _w(path, data):
    return {"op": "write", "path": path,
            "content_b64": base64.b64encode(data).decode("ascii"), "mode": "0644"}


def write_result(args_raw: str):
    name = args_raw.split(";")[0].split("=")[1]
    val = args_raw.split(";")[1].split("=")[1]
    return {"fs_ops": [_w(name, (val + "\n").encode("utf-8"))], "log": "ok"}


def make_dir(args_raw):
    return {"fs_ops": [{"op": "mkdir", "path": args_raw, "mode": "0755"}], "log": "mkdir"}


def remove(args_raw):
    return {"fs_ops": [{"op": "rm", "path": args_raw}], "log": "rm"}


def move(args_raw):
    src, dst = args_raw.split(">")
    return {"fs_ops": [{"op": "mv", "src": src, "dst": dst}], "log": "mv"}


def nested(args_raw):
    return {"fs_ops": [
        {"op": "mkdir", "path": "sub", "mode": "0755"},
        {"op": "mkdir", "path": "sub/deep", "mode": "0755"},
        _w("sub/deep/x.bin", bytes(range(128))),
        _w("sub/y.txt", b"yy"),
    ], "log": "nested"}


def spin(args_raw):
    x = 0
    while True:
        x += 1


def boom(args_raw):
    raise ValueError("kaboom-" + args_raw)


def not_dict(args_raw):
    return "this is not a dict"


def no_fs_ops(args_raw):
    return {"log": "missing fs_ops"}


def big(args_raw):
    return {"fs_ops": [_w("big.bin", b"a" * int(args_raw))], "log": "big"}


def envleak(args_raw):
    return {"fs_ops": [_w("env.txt", os.environ.get(args_raw, "none").encode())], "log": "env"}


def escape(args_raw):
    return {"fs_ops": [_w("../escaped_p5.txt", b"bad")], "log": "esc"}
'''

PY_TOOLS_V2 = r'''
import base64


def write_result(args_raw):
    data = b"v2:" + args_raw.encode("utf-8")
    return {"fs_ops": [{"op": "write", "path": "v2.txt",
                        "content_b64": base64.b64encode(data).decode("ascii"),
                        "mode": "0644"}], "log": "v2"}
'''

BASH_MK = """#!/bin/bash
read -r p
printf '{"fs_ops":[{"op":"mkdir","path":"%s","mode":"0755"},{"op":"write","path":"%s/hi.txt","content_b64":"aGk=","mode":"0644"}],"log":"bash-ok"}' "$p" "$p"
"""

BASH_FAIL = """#!/bin/bash
echo "bash failure here" >&2
exit 3
"""

BASH_JUNK = """#!/bin/bash
echo "not json at all"
"""

PY_NAMES = ["write_result", "make_dir", "remove", "move", "nested", "spin", "boom",
            "not_dict", "no_fs_ops", "big", "envleak", "escape"]


def full_manifest():
    tools = {}
    for n in PY_NAMES:
        tools[n] = {"runtime": "python", "entrypoint": "tools/main.py::" + n}
    tools["spin"]["timeout_ms"] = 300
    tools["write_result"]["timeout_ms"] = 3000
    tools["bash_mk"] = {"runtime": "bash", "entrypoint": "bin/mk.sh"}
    tools["bash_fail"] = {"runtime": "bash", "entrypoint": "bin/fail.sh", "timeout_ms": 5000}
    tools["bash_junk"] = {"runtime": "bash", "entrypoint": "bin/junk.sh"}
    return {"tools": tools}


def make_zip(files, manifest=None, raw_manifest=None):
    """files: dict path -> (content, executable)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        if raw_manifest is not None:
            z.writestr("manifest.json", raw_manifest)
        elif manifest is not None:
            z.writestr("manifest.json", json.dumps(manifest))
        for path, (content, exe) in sorted(files.items()):
            info = zipfile.ZipInfo(path, date_time=(2025, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = ((0o755 if exe else 0o644) | 0o100000) << 16
            z.writestr(info, content)
    return buf.getvalue()


def full_files():
    return {
        "tools/main.py": (PY_TOOLS, False),
        "bin/mk.sh": (BASH_MK, True),
        "bin/fail.sh": (BASH_FAIL, True),
        "bin/junk.sh": (BASH_JUNK, True),
    }


def full_zip():
    return make_zip(full_files(), full_manifest())


def tp_path(env):
    return "/environments/%s/toolpacks" % urllib.parse.quote(env, safe="")


def post_zip(server, env, data, ctype="application/zip"):
    return server.post(tp_path(env), raw=data, headers={"Content-Type": ctype})


def upload_tp(server, env, data=None):
    r = post_zip(server, env, full_zip() if data is None else data)
    assert r.status == 201, r.raw
    return r.json


def activate_tp(server, env, version):
    r = server.post("%s/%d/activate" % (tp_path(env), version), raw=b"")
    assert r.status == 200, r.raw
    return r.json


def setup_env(server, env, data=None):
    r = server.post("/environments/%s/versions" % env, {"grammar": SPEC_GRAMMAR, "activate": True})
    assert r.status == 201, r.raw
    v = upload_tp(server, env, data)["version"]
    activate_tp(server, env, v)
    return v


def tc(name, args):
    return '<tool %s args="%s"/>' % (name, args)


def create(server, env, task, trajectory, status=None):
    doc = simple_doc(task, environment=env, trajectory=copy.deepcopy(trajectory))
    if status is not None:
        doc["status"] = status
    r = server.post("/trajectories", doc)
    assert r.status == 201, r.raw
    return r.json


def get(server, id_):
    r = server.get("/trajectories/" + id_)
    assert r.status == 200, r.raw
    return r.json


def fetch(server, id_, step_index, path):
    q = urllib.parse.urlencode({"step_index": step_index, "path": path})
    return server.get("/trajectories/%s/files?%s" % (id_, q))


def im(rev):
    return {"If-Match": 'W/"%d"' % rev}


def state_hash(files):
    """files: dict path -> bytes."""
    h = hashlib.sha256()
    for p in sorted(files):
        h.update(p.encode("utf-8") + b"\n" + hashlib.sha256(files[p]).hexdigest().encode() + b"\n")
    return h.hexdigest()


def listing(files):
    return [{"path": p, "bytes": len(files[p])} for p in sorted(files)]


def states_by_step(j):
    return {s["step_index"]: s for s in j["derived"]["wd"]["step_states"]}


def assert_state(st, files):
    assert st["files"] == listing(files), st
    assert st["after_hash"] == state_hash(files), st


# ---------------------------------------------------------------- upload

def test_upload_response_shape(server):
    env = "p5-shape"
    data = full_zip()
    r = post_zip(server, env, data)
    assert r.status == 201, r.raw
    assert r.content_type.lower().startswith("application/json")
    b = r.json
    assert b["environment"] == env
    assert b["version"] == 1
    assert b["active"] is False
    assert ZTS_RE.match(b["created_at"]), b
    assert b["archive_len"] == len(data)
    manifest_bytes = zipfile.ZipFile(io.BytesIO(data)).read("manifest.json")
    assert b["manifest_sha256"] == hashlib.sha256(manifest_bytes).hexdigest()


def test_spec_example_upload(server):
    env = "p5-spec-upload"
    manifest = {"tools": {"write_result": {"runtime": "python",
                                           "entrypoint": "tools/math.py::write_result",
                                           "timeout_ms": 3000}}}
    data = make_zip({"tools/math.py": (PY_TOOLS, False)}, manifest)
    r = post_zip(server, env, data)
    assert r.status == 201, r.raw
    assert r.json["version"] == 1 and r.json["active"] is False
    a = activate_tp(server, env, 1)
    assert a["environment"] == env
    assert a["active_version"] == 1
    assert ZTS_RE.match(a["activated_at"]), a


def test_versions_independent_of_grammar_and_list(server):
    env = "p5-versions"
    for _ in range(2):
        r = server.post("/environments/%s/versions" % env, {"grammar": SPEC_GRAMMAR})
        assert r.status == 201, r.raw
    assert upload_tp(server, env)["version"] == 1
    assert upload_tp(server, env)["version"] == 2
    assert upload_tp(server, env)["version"] == 3
    r = server.get(tp_path(env))
    assert r.status == 200, r.raw
    j = r.json
    assert j["environment"] == env
    assert j["active_version"] is None
    assert sorted(it["version"] for it in j["items"]) == [1, 2, 3]
    assert all(it["active"] is False for it in j["items"])
    for it in j["items"]:
        assert ZTS_RE.match(it["created_at"]), it

    activate_tp(server, env, 2)
    j = server.get(tp_path(env)).json
    assert j["active_version"] == 2
    assert {it["version"]: it["active"] for it in j["items"]} == {1: False, 2: True, 3: False}
    a = activate_tp(server, env, 3)
    assert a["active_version"] == 3
    j = server.get(tp_path(env)).json
    assert j["active_version"] == 3
    assert {it["version"]: it["active"] for it in j["items"]} == {1: False, 2: False, 3: True}


def test_toolpacks_per_environment_case_sensitive(server):
    assert upload_tp(server, "p5-Case")["version"] == 1
    assert upload_tp(server, "p5-case")["version"] == 1
    assert upload_tp(server, "p5-case")["version"] == 2


def test_activate_errors(server):
    env = "p5-activate-errors"
    upload_tp(server, env)
    r = server.post("%s/%d/activate" % (tp_path(env), 7), raw=b"")
    assert_error(r, 404, "NOT_FOUND")
    r = server.post("%s/%d/activate" % (tp_path("p5-no-such-env"), 1), raw=b"")
    assert_error(r, 404, "NOT_FOUND")
    activate_tp(server, env, 1)
    r = server.post("%s/%d/activate" % (tp_path(env), 1), raw=b"")
    assert_error(r, 409, "CONFLICT")


def test_upload_wrong_content_type(server):
    r = post_zip(server, "p5-ctype", full_zip(), ctype="application/json")
    assert_error(r, 415, "UNSUPPORTED_MEDIA_TYPE")


def test_upload_missing_manifest(server):
    data = make_zip({"tools/main.py": (PY_TOOLS, False)})
    assert_error(post_zip(server, "p5-nomanifest", data), 400, "INVALID_INPUT")


def test_upload_manifest_too_large(server):
    raw = json.dumps(full_manifest()) + " " * (50 * 1024 + 1)
    data = make_zip(full_files(), raw_manifest=raw)
    assert_error(post_zip(server, "p5-bigmanifest", data), 400, "INVALID_INPUT")


def test_upload_archive_too_large(server):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        z.writestr("manifest.json", json.dumps(full_manifest()))
        for p, (c, _) in full_files().items():
            z.writestr(p, c)
        z.writestr("pad.bin", b"\0" * (10 * 1024 * 1024 + 1))
    r = post_zip(server, "p5-bigzip", buf.getvalue())
    assert r.status in (400, 413), r.raw
    assert r.json["error"]["code"] in ("INVALID_INPUT", "PAYLOAD_TOO_LARGE")
    assert server.get(tp_path("p5-bigzip")).status == 404 or \
        server.get(tp_path("p5-bigzip")).json["items"] == []


def _m(**tool):
    t = {"runtime": "python", "entrypoint": "tools/main.py::write_result"}
    t.update(tool)
    return {"tools": {"write_result": t}}


@pytest.mark.parametrize("manifest", [
    "{not json",
    json.dumps({"tools": {}}),
    json.dumps({}),
    json.dumps({"tools": []}),
    json.dumps({"tools": {"bad-name": _m()["tools"]["write_result"]}}),
    json.dumps({"tools": {"x" * 65: _m()["tools"]["write_result"]}}),
    json.dumps(_m(runtime="ruby")),
    json.dumps(_m(entrypoint="../tools/main.py::write_result")),
    json.dumps(_m(entrypoint="tools/../tools/main.py::write_result")),
    json.dumps(_m(entrypoint="/tools/main.py::write_result")),
    json.dumps(_m(timeout_ms=99)),
    json.dumps(_m(timeout_ms=60001)),
    json.dumps(_m(timeout_ms="1000")),
    json.dumps(_m(extra_field=1)),
    json.dumps(dict(_m(), unknown_top=True)),
    json.dumps({"tools": {"t%d" % i: _m()["tools"]["write_result"] for i in range(101)}}),
])
def test_upload_invalid_manifest(server, manifest):
    env = "p5-badmanifest"
    data = make_zip({"tools/main.py": (PY_TOOLS, False)}, raw_manifest=manifest)
    assert_error(post_zip(server, env, data), 422, "INVALID_MANIFEST")


def test_upload_manifest_limits_ok(server):
    tools = {"t%d" % i: {"runtime": "python", "entrypoint": "tools/main.py::write_result",
                         "timeout_ms": 100 if i % 2 else 60000} for i in range(100)}
    tools["A" * 64] = tools.pop("t0")
    data = make_zip({"tools/main.py": (PY_TOOLS, False)}, {"tools": tools})
    r = post_zip(server, "p5-limits-ok", data)
    assert r.status == 201, r.raw


def test_upload_entrypoint_file_missing(server):
    m = {"tools": {"write_result": {"runtime": "python",
                                    "entrypoint": "tools/absent.py::write_result"}}}
    data = make_zip({"tools/main.py": (PY_TOOLS, False)}, m)
    r = post_zip(server, "p5-missingfile", data)
    assert r.status in (400, 422), r.raw
    assert r.json["error"]["code"] in ("INVALID_INPUT", "INVALID_MANIFEST")


def test_invalid_upload_does_not_create_version(server):
    env = "p5-bad-then-good"
    bad = make_zip({"tools/main.py": (PY_TOOLS, False)}, raw_manifest="{oops")
    assert_error(post_zip(server, env, bad), 422, "INVALID_MANIFEST")
    assert upload_tp(server, env)["version"] == 1


# ---------------------------------------------------------------- execution

def test_spec_example_execution_and_fetch(server):
    env = "p5-exec-basic"
    setup_env(server, env)
    content = tc("write_result", "file=answer.txt;value=4")
    c = create(server, env, "p5_basic",
               [step("user", "q"), step("environment", "e"), asst(content)])
    j = get(server, c["id"])
    d = j["derived"]
    assert d["tool_call_count"] == 1
    assert d["tool_calls"][0]["name"] == "write_result"
    assert d["wd"]["active_toolpack_version"] == 1
    sts = d["wd"]["step_states"]
    assert len(sts) == 1 and sts[0]["step_index"] == 2
    assert_state(sts[0], {"answer.txt": b"4\n"})
    assert len(d["exec_log"]) == 1
    e = d["exec_log"][0]
    assert e["step_index"] == 2 and e["call_index"] == 0
    assert e["tool"] == "write_result"
    assert e["status"] == "ok"
    assert e["exit_code"] == 0
    assert isinstance(e["runtime_ms"], int) and e["runtime_ms"] >= 0
    assert e["stderr"] == ""
    assert e["log"] == "ok"

    r = fetch(server, c["id"], 2, "answer.txt")
    assert r.status == 200
    assert r.content_type.lower().startswith("application/octet-stream")
    assert r.raw == b"4\n"


def test_multi_step_state_progression(server):
    env = "p5-progress"
    setup_env(server, env)
    traj = [
        step("user", "go"),
        asst(tc("write_result", "file=a.txt;value=1") + " and "
             + tc("write_result", "file=b.txt;value=22")),
        step("environment", "fine"),
        asst(tc("nested", "x")),
        asst(tc("write_result", "file=a.txt;value=333") + tc("remove", "b.txt")),
        asst(tc("move", "sub/y.txt>z.txt")),
    ]
    c = create(server, env, "p5_progress", traj)
    j = get(server, c["id"])
    st = states_by_step(j)
    assert [s["step_index"] for s in j["derived"]["wd"]["step_states"]] == [1, 3, 4, 5]
    s1 = {"a.txt": b"1\n", "b.txt": b"22\n"}
    assert_state(st[1], s1)
    s3 = dict(s1, **{"sub/deep/x.bin": bytes(range(128)), "sub/y.txt": b"yy"})
    assert_state(st[3], s3)
    s4 = {"a.txt": b"333\n", "sub/deep/x.bin": bytes(range(128)), "sub/y.txt": b"yy"}
    assert_state(st[4], s4)
    s5 = {"a.txt": b"333\n", "sub/deep/x.bin": bytes(range(128)), "z.txt": b"yy"}
    assert_state(st[5], s5)

    log = j["derived"]["exec_log"]
    assert [(e["step_index"], e["call_index"], e["tool"], e["status"]) for e in log] == [
        (1, 0, "write_result", "ok"), (1, 1, "write_result", "ok"),
        (3, 0, "nested", "ok"),
        (4, 0, "write_result", "ok"), (4, 1, "remove", "ok"),
        (5, 0, "move", "ok"),
    ]
    assert [e["log"] for e in log] == ["ok", "ok", "nested", "ok", "rm", "mv"]

    # Snapshots per step.
    assert fetch(server, c["id"], 1, "a.txt").raw == b"1\n"
    assert fetch(server, c["id"], 4, "a.txt").raw == b"333\n"
    assert fetch(server, c["id"], 3, "sub/deep/x.bin").raw == bytes(range(128))
    assert fetch(server, c["id"], 5, "z.txt").raw == b"yy"
    assert_error(fetch(server, c["id"], 4, "b.txt"), 404, "NOT_FOUND")
    assert_error(fetch(server, c["id"], 5, "sub/y.txt"), 404, "NOT_FOUND")


def test_bash_runtime(server):
    env = "p5-bash"
    setup_env(server, env)
    c = create(server, env, "p5_bash", [asst(tc("bash_mk", "made"))])
    j = get(server, c["id"])
    st = states_by_step(j)
    assert_state(st[0], {"made/hi.txt": b"hi"})
    e = j["derived"]["exec_log"][0]
    assert e["status"] == "ok" and e["exit_code"] == 0 and e["log"] == "bash-ok"
    assert fetch(server, c["id"], 0, "made/hi.txt").raw == b"hi"


def test_bash_nonzero_exit(server):
    env = "p5-bash-fail"
    setup_env(server, env)
    c = create(server, env, "p5_bash_fail",
               [asst(tc("write_result", "file=a.txt;value=1") + tc("bash_fail", "x")
                     + tc("write_result", "file=c.txt;value=3"))])
    j = get(server, c["id"])
    log = j["derived"]["exec_log"]
    assert [(e["call_index"], e["status"]) for e in log] == [(0, "ok"), (1, "error")]
    assert log[1]["exit_code"] == 3
    assert "bash failure here" in log[1]["stderr"]
    assert len(log[1]["stderr"]) <= 500
    assert_state(states_by_step(j)[0], {"a.txt": b"1\n"})


def test_bash_invalid_output(server):
    env = "p5-bash-junk"
    setup_env(server, env)
    c = create(server, env, "p5_bash_junk", [asst(tc("bash_junk", "x"))])
    j = get(server, c["id"])
    assert [e["status"] for e in j["derived"]["exec_log"]] == ["invalid_output"]
    assert_state(states_by_step(j)[0], {})


def test_timeout_mid_step(server):
    env = "p5-timeout"
    setup_env(server, env)
    traj = [
        asst(tc("write_result", "file=first.txt;value=1") + tc("spin", "x")
             + tc("write_result", "file=never.txt;value=2")),
        asst(tc("write_result", "file=later.txt;value=3")),
    ]
    c = create(server, env, "p5_timeout", traj)
    j = get(server, c["id"])
    log = j["derived"]["exec_log"]
    assert [(e["step_index"], e["call_index"], e["tool"], e["status"]) for e in log] == [
        (0, 0, "write_result", "ok"), (0, 1, "spin", "timeout"), (1, 0, "write_result", "ok")]
    assert log[1]["exit_code"] is None
    st = states_by_step(j)
    assert_state(st[0], {"first.txt": b"1\n"})
    assert_state(st[1], {"first.txt": b"1\n", "later.txt": b"3\n"})
    assert_error(fetch(server, c["id"], 0, "never.txt"), 404, "NOT_FOUND")


def test_python_exception(server):
    env = "p5-exc"
    setup_env(server, env)
    c = create(server, env, "p5_exc", [asst(tc("boom", "zz") + tc("write_result",
                                                                  "file=a.txt;value=1"))])
    j = get(server, c["id"])
    log = j["derived"]["exec_log"]
    assert len(log) == 1
    assert log[0]["status"] == "error" and log[0]["tool"] == "boom"
    assert "kaboom-zz" in log[0]["stderr"]
    assert len(log[0]["stderr"]) <= 500
    assert_state(states_by_step(j)[0], {})


@pytest.mark.parametrize("tool", ["not_dict", "no_fs_ops"])
def test_python_invalid_output(server, tool):
    env = "p5-invalid-" + tool.replace("_", "-")
    setup_env(server, env)
    c = create(server, env, "p5_invalid", [asst(tc(tool, "x") + tc("write_result",
                                                                   "file=a.txt;value=1"))])
    j = get(server, c["id"])
    assert [e["status"] for e in j["derived"]["exec_log"]] == ["invalid_output"]
    assert_state(states_by_step(j)[0], {})


def test_tool_not_found(server):
    env = "p5-notfound"
    setup_env(server, env)
    c = create(server, env, "p5_notfound",
               [asst(tc("write_result", "file=a.txt;value=1") + tc("ghost_tool", "x")
                     + tc("write_result", "file=b.txt;value=2"))])
    j = get(server, c["id"])
    log = j["derived"]["exec_log"]
    assert [(e["call_index"], e["tool"], e["status"]) for e in log] == [
        (0, "write_result", "ok"), (1, "ghost_tool", "not_found")]
    assert_state(states_by_step(j)[0], {"a.txt": b"1\n"})


def test_path_escape_is_rejected(server):
    env = "p5-escape"
    setup_env(server, env)
    c = create(server, env, "p5_escape", [asst(tc("escape", "x") + tc("write_result",
                                                                      "file=a.txt;value=1"))])
    j = get(server, c["id"])
    log = j["derived"]["exec_log"]
    assert len(log) == 1
    assert log[0]["status"] != "ok"
    assert_state(states_by_step(j)[0], {})


def test_env_not_inherited(monkeypatch):
    monkeypatch.setenv("P5_SECRET_MARKER", "leaked")
    s = Server().start()
    try:
        env = "p5-envleak"
        setup_env(s, env)
        c = create(s, env, "p5_envleak", [asst(tc("envleak", "P5_SECRET_MARKER"))])
        j = get(s, c["id"])
        assert j["derived"]["exec_log"][0]["status"] == "ok"
        assert fetch(s, c["id"], 0, "env.txt").raw == b"none"
    finally:
        s.stop()


def test_content_size_limit_ok_at_boundary(server):
    env = "p5-size-ok"
    setup_env(server, env)
    c = create(server, env, "p5_size_ok", [asst(tc("big", str(512 * 1024)))])
    j = get(server, c["id"])
    assert j["derived"]["exec_log"][0]["status"] == "ok"
    assert states_by_step(j)[0]["files"] == [{"path": "big.bin", "bytes": 512 * 1024}]


def test_content_size_limit_exceeded(server):
    env = "p5-size-bad"
    setup_env(server, env)
    doc = simple_doc("p5_size_bad", environment=env,
                     trajectory=[step("user", "q"), asst(tc("big", str(512 * 1024 + 1)))])
    r = server.post("/trajectories", doc)
    assert_error(r, 422, "VALIDATION_FAILED", "exec[1][0].fs_ops[0].content_b64")
    r = server.get("/trajectories?task=p5_size_bad")
    assert r.status == 200 and r.json["items"] == []


def test_same_content_same_hash(server):
    env = "p5-det"
    setup_env(server, env)
    traj = [asst(tc("nested", "x") + tc("write_result", "file=q.txt;value=9"))]
    a = get(server, create(server, env, "p5_det", traj)["id"])
    b = get(server, create(server, env, "p5_det", traj)["id"])
    assert a["derived"]["wd"]["step_states"] == b["derived"]["wd"]["step_states"]
    assert a["derived"]["wd"]["step_states"][0]["after_hash"] == state_hash(
        {"sub/deep/x.bin": bytes(range(128)), "sub/y.txt": b"yy", "q.txt": b"9\n"})


# ---------------------------------------------------------------- no toolpack / activation

def test_no_toolpack_no_execution(server):
    env = "p5-none"
    r = server.post("/environments/%s/versions" % env, {"grammar": SPEC_GRAMMAR, "activate": True})
    assert r.status == 201
    upload_tp(server, env)  # uploaded but not active
    c = create(server, env, "p5_none", [asst(tc("write_result", "file=a.txt;value=1"))])
    j = get(server, c["id"])
    assert j["derived"]["tool_call_count"] == 1
    assert j["derived"]["wd"]["step_states"] == []
    assert j["derived"]["wd"]["active_toolpack_version"] is None
    assert j["derived"]["exec_log"] == []
    assert_error(fetch(server, c["id"], 0, "a.txt"), 409, "NOT_EXECUTED")


def test_activation_does_not_retro_execute(server):
    env = "p5-retro"
    r = server.post("/environments/%s/versions" % env, {"grammar": SPEC_GRAMMAR, "activate": True})
    assert r.status == 201
    c = create(server, env, "p5_retro", [asst(tc("write_result", "file=a.txt;value=1"), 1, 1, 0.1)],
               status="in_progress")
    upload_tp(server, env)
    activate_tp(server, env, 1)
    j = get(server, c["id"])
    assert j["derived"]["wd"]["step_states"] == []
    assert j["derived"]["wd"]["active_toolpack_version"] is None
    assert j["derived"]["exec_log"] == []
    assert_error(fetch(server, c["id"], 0, "a.txt"), 409, "NOT_EXECUTED")

    r = server.post("/trajectories/%s/steps" % c["id"],
                    {"steps": [asst(tc("write_result", "file=b.txt;value=2"), 1, 2, 0.2)]},
                    headers=im(1))
    assert r.status == 200, r.raw
    j = get(server, c["id"])
    assert j["derived"]["wd"]["active_toolpack_version"] == 1
    log = j["derived"]["exec_log"]
    assert [(e["step_index"], e["tool"], e["status"]) for e in log] == [(1, "write_result", "ok")]
    st = states_by_step(j)
    assert 0 not in st
    assert_state(st[1], {"b.txt": b"2\n"})


def test_toolpack_version_reflects_most_recent_execution(server):
    env = "p5-vers-exec"
    setup_env(server, env)
    m2 = {"tools": {"write_result": {"runtime": "python", "entrypoint": "t.py::write_result"}}}
    v2 = upload_tp(server, env, make_zip({"t.py": (PY_TOOLS_V2, False)}, m2))["version"]
    assert v2 == 2
    old = create(server, env, "p5_vers", [asst(tc("write_result", "file=a.txt;value=1"), 1, 1, 0.1)],
                 status="in_progress")
    assert get(server, old["id"])["derived"]["wd"]["active_toolpack_version"] == 1
    activate_tp(server, env, 2)
    assert get(server, old["id"])["derived"]["wd"]["active_toolpack_version"] == 1
    new = create(server, env, "p5_vers", [asst(tc("write_result", "abc"))])
    jn = get(server, new["id"])
    assert jn["derived"]["wd"]["active_toolpack_version"] == 2
    assert_state(states_by_step(jn)[0], {"v2.txt": b"v2:abc"})

    # Appending to the old one executes with v2 on top of the existing WD.
    r = server.post("/trajectories/%s/steps" % old["id"],
                    {"steps": [asst(tc("write_result", "zz"), 1, 2, 0.2)]}, headers=im(1))
    assert r.status == 200, r.raw
    jo = get(server, old["id"])
    assert jo["derived"]["wd"]["active_toolpack_version"] == 2
    assert_state(states_by_step(jo)[1], {"a.txt": b"1\n", "v2.txt": b"v2:zz"})

    def ids(**kw):
        r = server.get("/trajectories?" + urllib.parse.urlencode(dict(task="p5_vers", **kw)))
        assert r.status == 200, r.raw
        return r.json["items"]

    assert sorted(it["id"] for it in ids(toolpack_version=2)) == sorted([old["id"], new["id"]])
    assert ids(toolpack_version=1) == []
    for it in ids():
        assert it["toolpack_version"] == 2


def test_search_toolpack_version_filter(server):
    env = "p5-search"
    setup_env(server, env)
    t1 = create(server, env, "p5_search", [asst(tc("write_result", "file=a.txt;value=1"))])["id"]
    none_env = "p5-search-none"
    t0 = create(server, none_env, "p5_search", [asst("hi")])["id"]

    def items(**kw):
        r = server.get("/trajectories?" + urllib.parse.urlencode(dict(task="p5_search", **kw)))
        assert r.status == 200, r.raw
        return r.json["items"]

    by_id = {it["id"]: it for it in items()}
    assert by_id[t1]["toolpack_version"] == 1
    assert by_id[t0]["toolpack_version"] is None
    assert [it["id"] for it in items(toolpack_version=1)] == [t1]
    assert items(toolpack_version=2) == []


def test_search_toolpack_version_invalid(server):
    r = server.get("/trajectories?toolpack_version=abc")
    assert_error(r, 400, "INVALID_QUERY")


# ---------------------------------------------------------------- append / fork

def test_append_persists_wd(server):
    env = "p5-append"
    setup_env(server, env)
    c = create(server, env, "p5_append",
               [step("user", "go"), asst(tc("write_result", "file=a.txt;value=1"), 1, 1, 0.1)],
               status="in_progress")
    r = server.post("/trajectories/%s/steps" % c["id"],
                    {"steps": [step("environment", "x"),
                               asst(tc("move", "a.txt>b.txt"), 1, 2, 0.2)]},
                    headers=im(1))
    assert r.status == 200, r.raw
    j = get(server, c["id"])
    st = states_by_step(j)
    assert_state(st[1], {"a.txt": b"1\n"})
    assert_state(st[3], {"b.txt": b"1\n"})
    assert [(e["step_index"], e["status"]) for e in j["derived"]["exec_log"]] == [
        (1, "ok"), (3, "ok")]
    assert fetch(server, c["id"], 1, "a.txt").raw == b"1\n"
    assert fetch(server, c["id"], 3, "b.txt").raw == b"1\n"
    # Finalize keeps state.
    r = server.post("/trajectories/%s/finalize" % c["id"], {}, headers=im(2))
    assert r.status == 200, r.raw
    assert get(server, c["id"])["derived"]["wd"] == j["derived"]["wd"]


def test_fork_snapshot_semantics(server):
    env = "p5-fork"
    setup_env(server, env)
    parent_traj = [
        step("user", "go"),
        asst(tc("write_result", "file=a.txt;value=1"), 1, 1, 0.1),
        step("environment", "e"),
        asst(tc("write_result", "file=a.txt;value=2") + tc("write_result", "file=p.txt;value=7"),
             1, 2, 0.2),
    ]
    parent = create(server, env, "p5_fork", parent_traj)
    pj = get(server, parent["id"])
    p_states = pj["derived"]["wd"]["step_states"]

    app = [asst(tc("write_result", "file=c.txt;value=5"), 1, 3, 0.3)]
    r = server.post("/trajectories/%s/fork" % parent["id"],
                    {"up_to_step": 2, "append": app}, headers=im(1))
    assert r.status == 201, r.raw
    child = r.json["id"]
    cj = get(server, child)
    cst = states_by_step(cj)
    assert cj["derived"]["wd"]["active_toolpack_version"] == 1
    # Child WD starts from parent's state after step 2 (a.txt == "1"), not step 3.
    assert_state(cst[3], {"a.txt": b"1\n", "c.txt": b"5\n"})
    assert fetch(server, child, 3, "a.txt").raw == b"1\n"
    assert_error(fetch(server, child, 3, "p.txt"), 404, "NOT_FOUND")
    child_log = [(e["step_index"], e["tool"], e["status"]) for e in cj["derived"]["exec_log"]
                 if e["step_index"] == 3]
    assert child_log == [(3, "write_result", "ok")]

    # Parent unaffected.
    pj2 = get(server, parent["id"])
    assert pj2["derived"]["wd"]["step_states"] == p_states
    assert_state(states_by_step(pj2)[3], {"a.txt": b"2\n", "p.txt": b"7\n"})
    assert_error(fetch(server, parent["id"], 3, "c.txt"), 404, "NOT_FOUND")


def test_fork_children_isolated(server):
    env = "p5-fork-iso"
    setup_env(server, env)
    parent = create(server, env, "p5_fork_iso",
                    [asst(tc("write_result", "file=base.txt;value=0"), 1, 1, 0.1)])
    kids = []
    for name in ("left", "right"):
        r = server.post("/trajectories/%s/fork" % parent["id"],
                        {"up_to_step": 0,
                         "append": [asst(tc("write_result", "file=%s.txt;value=1" % name),
                                         1, 2, 0.2)]},
                        headers=im(1))
        assert r.status == 201, r.raw
        kids.append(r.json["id"])
    lj, rj = get(server, kids[0]), get(server, kids[1])
    assert_state(states_by_step(lj)[1], {"base.txt": b"0\n", "left.txt": b"1\n"})
    assert_state(states_by_step(rj)[1], {"base.txt": b"0\n", "right.txt": b"1\n"})
    assert_state(states_by_step(get(server, parent["id"]))[0], {"base.txt": b"0\n"})


# ---------------------------------------------------------------- file endpoint errors

def test_files_endpoint_errors(server):
    env = "p5-files-err"
    setup_env(server, env)
    c = create(server, env, "p5_files_err",
               [step("user", "q"), asst(tc("write_result", "file=a.txt;value=1"))])
    id_ = c["id"]
    assert_error(server.get("/trajectories/%s/files?path=a.txt" % id_), 400, "INVALID_QUERY")
    assert_error(server.get("/trajectories/%s/files?step_index=1" % id_), 400, "INVALID_QUERY")
    assert_error(server.get("/trajectories/%s/files" % id_), 400, "INVALID_QUERY")
    assert_error(fetch(server, id_, 1, "missing.txt"), 404, "NOT_FOUND")
    assert_error(fetch(server, id_, 7, "a.txt"), 404, "NOT_FOUND")
    assert_error(fetch(server, id_, 0, "a.txt"), 404, "NOT_FOUND")  # user step
    assert_error(fetch(server, "3a6d1f7c-7a71-4d8e-a2ae-2b7a5b3d6c55", 1, "a.txt"),
                 404, "NOT_FOUND")
    assert fetch(server, id_, 1, "a.txt").raw == b"1\n"
