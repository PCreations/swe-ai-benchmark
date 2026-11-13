"""Acceptance tests: one-shot operations (task, snapshot, recovery)."""

import json
import re

import pytest

from conftest import errors_of, has_error

TERMINAL = {
    "task": {"Succeeded", "Failed"},
    "snapshot": {"Succeeded", "Failed", "Unknown"},
    "recovery": {"Succeeded", "Failed", "Unknown"},
}


def ok(out):
    assert isinstance(out, dict) and "errors" not in out, out
    return out


def mesh_doc(name):
    return f"metadata:\n  name: {name}\nspec: {{}}\n"


def doc(name, spec_body=""):
    if spec_body:
        return f"metadata:\n  name: {name}\nspec:\n{spec_body}"
    return f"metadata:\n  name: {name}\nspec: {{}}\n"


def create(cli, kind, text):
    return cli.json(kind, "create", "-f", str(cli.write(text)))


def update(cli, kind, text):
    return cli.json(kind, "update", "-f", str(cli.write(text)))


def describe(cli, kind, name):
    return cli.json(kind, "describe", name)


def run(cli, kind, name):
    proc = cli.run(kind, "run", name)
    assert proc.stderr == "", proc.stderr
    try:
        out = json.loads(proc.stdout)
    except ValueError:
        pytest.fail(f"stdout is not JSON: {proc.stdout!r}")
    return proc, out


def list_names(cli, kind):
    data = cli.json(kind, "list")
    assert isinstance(data, list), data
    names = []
    for item in data:
        if "name" in item:
            names.append(item["name"])
        else:
            names.append(item["metadata"]["name"])
    return names


def task_inline(name, mesh, lines):
    body = "".join(f"    {line}\n" for line in lines)
    return doc(name, f"  meshRef: {mesh}\n  inline: |\n{body}")


def snap_doc(name, mesh, extra=""):
    return doc(name, f"  meshRef: {mesh}\n{extra}")


def rec_doc(name, mesh, snap, extra=""):
    return doc(name, f"  meshRef: {mesh}\n  snapshotRef: {snap}\n{extra}")


@pytest.fixture
def mesh(cli):
    ok(cli.create(mesh_doc("m1")))
    return "m1"


# ================================================================ task create

def test_task_create_inline_initializing(cli, mesh):
    out = ok(create(cli, "task", task_inline("t1", mesh, ["echo hi"])))
    assert out["metadata"]["name"] == "t1"
    assert out["spec"]["meshRef"] == "m1"
    assert "echo hi" in out["spec"]["inline"]
    assert "bundleRef" not in out["spec"]
    assert out["status"]["state"] == "Initializing"
    assert "detail" not in out["status"]
    assert "storageRef" not in out["status"]


def test_task_create_bundle_ref(cli, mesh):
    out = ok(create(cli, "task", doc("t1", f"  meshRef: {mesh}\n  bundleRef: b-1\n")))
    assert out["spec"]["bundleRef"] == "b-1"
    assert "inline" not in out["spec"]
    assert out["status"]["state"] == "Initializing"


def test_task_create_exit_code_zero(cli, mesh):
    proc = cli.run("task", "create", "-f",
                   str(cli.write(task_inline("t1", mesh, ["echo"]))))
    assert proc.returncode == 0, proc.stdout
    assert proc.stderr == ""


def test_task_describe_matches_create(cli, mesh):
    created = ok(create(cli, "task", task_inline("t1", mesh, ["a", "b"])))
    assert describe(cli, "task", "t1") == created


def test_task_missing_mesh(cli):
    proc = cli.run("task", "create", "-f",
                   str(cli.write(task_inline("t1", "ghost", ["echo"]))))
    assert proc.returncode != 0
    out = json.loads(proc.stdout)
    assert has_error(out, "spec.meshRef", "invalid"), out
    assert has_error(describe(cli, "task", "t1"), "metadata.name", "not_found")


def test_task_mesh_ref_required(cli, mesh):
    out = create(cli, "task", doc("t1", "  inline: echo\n"))
    assert has_error(out, "spec.meshRef", "invalid"), out


EXCL_MSG = "exactly one of 'spec.inline' or 'spec.bundleRef' must be set"


def test_task_both_inline_and_bundle(cli, mesh):
    out = create(cli, "task", doc("t1", f"  meshRef: {mesh}\n  inline: echo\n  bundleRef: b\n"))
    errs = errors_of(out)
    assert any(e["field"] == "spec" and e["type"] == "invalid" and e["message"] == EXCL_MSG
               for e in errs), out


def test_task_neither_inline_nor_bundle(cli, mesh):
    out = create(cli, "task", doc("t1", f"  meshRef: {mesh}\n"))
    errs = errors_of(out)
    assert any(e["field"] == "spec" and e["type"] == "invalid" and e["message"] == EXCL_MSG
               for e in errs), out
    assert has_error(describe(cli, "task", "t1"), "metadata.name", "not_found")


def test_task_empty_inline_invalid(cli, mesh):
    out = create(cli, "task", doc("t1", f"  meshRef: {mesh}\n  inline: ''\n"))
    errors_of(out)
    assert has_error(describe(cli, "task", "t1"), "metadata.name", "not_found")


def test_task_empty_bundle_ref_invalid(cli, mesh):
    out = create(cli, "task", doc("t1", f"  meshRef: {mesh}\n  bundleRef: ''\n"))
    errors_of(out)
    assert has_error(describe(cli, "task", "t1"), "metadata.name", "not_found")


@pytest.mark.parametrize("kind", ["task", "snapshot", "recovery"])
@pytest.mark.parametrize("name", ["Bad", "-x", "a_b"])
def test_invalid_name(cli, mesh, kind, name):
    if kind == "task":
        text = task_inline(name, mesh, ["echo"])
    elif kind == "snapshot":
        text = snap_doc(name, mesh)
    else:
        ok(create(cli, "snapshot", snap_doc("s0", mesh)))
        text = rec_doc(name, mesh, "s0")
    out = create(cli, kind, text)
    assert has_error(out, "metadata.name", "invalid"), out


@pytest.mark.parametrize("kind", ["task", "snapshot", "recovery"])
def test_not_found_operations(cli, kind):
    assert has_error(describe(cli, kind, "nope"), "metadata.name", "not_found")
    assert has_error(cli.json(kind, "delete", "nope"), "metadata.name", "not_found")
    proc, out = run(cli, kind, "nope")
    assert proc.returncode != 0
    assert has_error(out, "metadata.name", "not_found"), out


# ================================================================ task run

def test_task_run_inline_succeeds(cli, mesh):
    ok(create(cli, "task", task_inline("t1", mesh, ["echo one", "echo two"])))
    proc, out = run(cli, "task", "t1")
    assert proc.returncode == 0, proc.stdout
    ok(out)
    d = describe(cli, "task", "t1")
    assert d["status"]["state"] == "Succeeded"
    assert "detail" not in d["status"]
    assert "storageRef" not in d["status"]


def test_task_run_bundle_succeeds(cli, mesh):
    ok(create(cli, "task", doc("t1", f"  meshRef: {mesh}\n  bundleRef: b-1\n")))
    proc, out = run(cli, "task", "t1")
    assert proc.returncode == 0, proc.stdout
    assert describe(cli, "task", "t1")["status"]["state"] in TERMINAL["task"]


def test_task_run_fail_line(cli, mesh):
    ok(create(cli, "task", task_inline("t1", mesh, ["echo ok", "FAIL: disk full", "echo after"])))
    run(cli, "task", "t1")
    st = describe(cli, "task", "t1")["status"]
    assert st["state"] == "Failed"
    assert re.fullmatch(r"command \d+ failed: \s*disk full", st["detail"]), st


def test_task_fail_index_reflects_line_position(cli, mesh):
    ok(create(cli, "task", task_inline("ta", mesh, ["FAIL: boom"])))
    ok(create(cli, "task", task_inline("tb", mesh, ["echo 1", "echo 2", "FAIL: boom"])))
    run(cli, "task", "ta")
    run(cli, "task", "tb")
    da = describe(cli, "task", "ta")["status"]["detail"]
    db = describe(cli, "task", "tb")["status"]["detail"]
    ia = int(re.match(r"command (\d+) failed: ", da).group(1))
    ib = int(re.match(r"command (\d+) failed: ", db).group(1))
    assert ib - ia == 2, (da, db)


def test_task_first_fail_line_reported(cli, mesh):
    ok(create(cli, "task", task_inline("t1", mesh, ["FAIL: first", "FAIL: second"])))
    run(cli, "task", "t1")
    st = describe(cli, "task", "t1")["status"]
    assert st["state"] == "Failed"
    assert st["detail"].endswith("first"), st


def test_task_run_twice_rejected(cli, mesh):
    ok(create(cli, "task", task_inline("t1", mesh, ["echo"])))
    run(cli, "task", "t1")
    proc, out = run(cli, "task", "t1")
    assert proc.returncode != 0
    errs = errors_of(out)
    assert any(e["field"] == "status.state" and e["type"] == "invalid"
               and e["message"] == "resource is in state 'Succeeded', expected 'Initializing'"
               for e in errs), out
    assert describe(cli, "task", "t1")["status"]["state"] == "Succeeded"


def test_task_run_after_failed_rejected(cli, mesh):
    ok(create(cli, "task", task_inline("t1", mesh, ["FAIL: x"])))
    run(cli, "task", "t1")
    proc, out = run(cli, "task", "t1")
    errs = errors_of(out)
    assert any(e["field"] == "status.state" and e["type"] == "invalid"
               and e["message"] == "resource is in state 'Failed', expected 'Initializing'"
               for e in errs), out
    assert describe(cli, "task", "t1")["status"]["state"] == "Failed"


# ================================================================ list / delete

@pytest.mark.parametrize("kind", ["task", "snapshot"])
def test_list_sorted(cli, mesh, kind):
    for n in ["zeta", "alpha", "mid"]:
        ok(create(cli, kind, doc(n, f"  meshRef: {mesh}\n" +
                                 ("  inline: echo\n" if kind == "task" else ""))))
    assert list_names(cli, kind) == ["alpha", "mid", "zeta"]


def test_list_empty(cli):
    for kind in ("task", "snapshot", "recovery"):
        assert cli.json(kind, "list") == []


def test_kinds_are_separate(cli, mesh):
    ok(create(cli, "task", task_inline("t1", mesh, ["echo"])))
    ok(create(cli, "snapshot", snap_doc("s1", mesh)))
    assert list_names(cli, "task") == ["t1"]
    assert list_names(cli, "snapshot") == ["s1"]
    assert list_names(cli, "recovery") == []
    assert [m["name"] for m in cli.json("mesh", "list")] == ["m1"]


def test_task_delete(cli, mesh):
    ok(create(cli, "task", task_inline("t1", mesh, ["echo"])))
    ok(create(cli, "task", task_inline("t2", mesh, ["echo"])))
    ok(cli.json("task", "delete", "t1"))
    assert list_names(cli, "task") == ["t2"]
    assert has_error(describe(cli, "task", "t1"), "metadata.name", "not_found")


# ================================================================ snapshot

def test_snapshot_create_defaults(cli, mesh):
    out = ok(create(cli, "snapshot", snap_doc("s1", mesh)))
    assert out["spec"]["meshRef"] == "m1"
    assert out["spec"]["resources"]["memory"] == {"limit": "1Gi", "request": "1Gi"}
    assert out["status"]["state"] == "Initializing"
    assert "storageRef" not in out["status"]
    assert "detail" not in out["status"]
    assert describe(cli, "snapshot", "s1") == out


def test_snapshot_create_full_spec(cli, mesh):
    extra = ("  storage:\n    size: 10Gi\n    className: fast\n"
             "  scope:\n    stores:\n      - a\n    tallies:\n      - c\n"
             "  resources:\n    memory:\n      limit: 2Gi\n      request: 512Mi\n"
             "    cpu:\n      limit: 1000m\n      request: 500m\n")
    out = ok(create(cli, "snapshot", snap_doc("s1", mesh, extra)))
    s = out["spec"]
    assert s["storage"] == {"size": "10Gi", "className": "fast"}
    assert s["scope"]["stores"] == ["a"]
    assert s["scope"]["tallies"] == ["c"]
    assert s["resources"]["memory"] == {"limit": "2Gi", "request": "512Mi"}
    assert s["resources"]["cpu"] == {"limit": "1000m", "request": "500m"}


def test_snapshot_missing_mesh(cli):
    out = create(cli, "snapshot", snap_doc("s1", "ghost"))
    assert has_error(out, "spec.meshRef", "invalid"), out
    assert has_error(describe(cli, "snapshot", "s1"), "metadata.name", "not_found")


def test_snapshot_mesh_ref_required(cli, mesh):
    out = create(cli, "snapshot", doc("s1"))
    assert has_error(out, "spec.meshRef", "invalid"), out


@pytest.mark.parametrize("extra,field,type_", [
    ("  resources:\n    memory:\n      limit: lots\n", "spec.resources.memory.limit", "invalid"),
    ("  resources:\n    memory:\n      limit: 1Gi\n      request: 2Gi\n",
     "spec.resources.memory.request", "invalid"),
    ("  resources:\n    cpu:\n      limit: abc\n", "spec.resources.cpu.limit", "invalid"),
    ("  resources:\n    cpu:\n      request: 500m\n", "spec.resources.cpu.limit", "required"),
])
@pytest.mark.parametrize("kind", ["snapshot", "recovery"])
def test_resource_validation(cli, mesh, kind, extra, field, type_):
    if kind == "recovery":
        ok(create(cli, "snapshot", snap_doc("s0", mesh)))
        text = rec_doc("r1", mesh, "s0", extra)
    else:
        text = snap_doc("s1", mesh, extra)
    out = create(cli, kind, text)
    assert has_error(out, field, type_), out


def test_snapshot_run_succeeds_with_storage_ref(cli, mesh):
    ok(create(cli, "snapshot", snap_doc("s1", mesh)))
    proc, out = run(cli, "snapshot", "s1")
    assert proc.returncode == 0, proc.stdout
    ok(out)
    st = describe(cli, "snapshot", "s1")["status"]
    assert st["state"] == "Succeeded"
    assert isinstance(st["storageRef"], str) and st["storageRef"]
    assert "detail" not in st
    assert describe(cli, "snapshot", "s1")["status"]["storageRef"] == st["storageRef"]


def test_snapshot_run_twice_rejected(cli, mesh):
    ok(create(cli, "snapshot", snap_doc("s1", mesh)))
    run(cli, "snapshot", "s1")
    proc, out = run(cli, "snapshot", "s1")
    assert proc.returncode != 0
    errs = errors_of(out)
    assert any(e["field"] == "status.state" and e["type"] == "invalid"
               and e["message"] == "resource is in state 'Succeeded', expected 'Initializing'"
               for e in errs), out


# ================================================================ recovery

def test_recovery_create(cli, mesh):
    ok(create(cli, "snapshot", snap_doc("s1", mesh)))
    out = ok(create(cli, "recovery", rec_doc("r1", mesh, "s1")))
    assert out["spec"]["meshRef"] == "m1"
    assert out["spec"]["snapshotRef"] == "s1"
    assert out["spec"]["resources"]["memory"] == {"limit": "1Gi", "request": "1Gi"}
    assert out["status"]["state"] == "Initializing"
    assert "detail" not in out["status"]
    assert describe(cli, "recovery", "r1") == out


def test_recovery_missing_mesh(cli, mesh):
    ok(create(cli, "snapshot", snap_doc("s1", mesh)))
    out = create(cli, "recovery", rec_doc("r1", "ghost", "s1"))
    assert has_error(out, "spec.meshRef", "invalid"), out


def test_recovery_missing_snapshot(cli, mesh):
    out = create(cli, "recovery", rec_doc("r1", mesh, "nosnap"))
    assert has_error(out, "spec.snapshotRef", "invalid"), out
    assert has_error(describe(cli, "recovery", "r1"), "metadata.name", "not_found")


def test_recovery_snapshot_ref_required(cli, mesh):
    out = create(cli, "recovery", doc("r1", f"  meshRef: {mesh}\n"))
    assert has_error(out, "spec.snapshotRef", "invalid"), out


def test_recovery_snapshot_mesh_mismatch(cli, mesh):
    ok(cli.create(mesh_doc("m2")))
    ok(create(cli, "snapshot", snap_doc("s1", "m1")))
    out = create(cli, "recovery", rec_doc("r1", "m2", "s1"))
    errs = errors_of(out)
    assert any(e["field"] == "spec.snapshotRef" and e["type"] == "invalid"
               and e["message"] == "snapshot 's1' belongs to mesh 'm1', not 'm2'"
               for e in errs), out


def test_recovery_run_succeeds(cli, mesh):
    ok(create(cli, "snapshot", snap_doc("s1", mesh)))
    run(cli, "snapshot", "s1")
    ok(create(cli, "recovery", rec_doc("r1", mesh, "s1",
                                       "  scope:\n    stores:\n      - a\n")))
    proc, out = run(cli, "recovery", "r1")
    assert proc.returncode == 0, proc.stdout
    ok(out)
    st = describe(cli, "recovery", "r1")["status"]
    assert st["state"] == "Succeeded"
    assert "detail" not in st
    assert "storageRef" not in st


def test_recovery_run_twice_rejected(cli, mesh):
    ok(create(cli, "snapshot", snap_doc("s1", mesh)))
    ok(create(cli, "recovery", rec_doc("r1", mesh, "s1")))
    run(cli, "recovery", "r1")
    proc, out = run(cli, "recovery", "r1")
    assert proc.returncode != 0
    errs = errors_of(out)
    assert any(e["field"] == "status.state" and e["type"] == "invalid"
               and e["message"] == "resource is in state 'Succeeded', expected 'Initializing'"
               for e in errs), out


# ================================================================ immutability

def _has_type(out, type_):
    return any(e["type"] == type_ for e in errors_of(out))


def test_task_update_change_rejected(cli, mesh):
    ok(create(cli, "task", task_inline("t1", mesh, ["echo a"])))
    out = update(cli, "task", task_inline("t1", mesh, ["echo b"]))
    assert _has_type(out, "immutable"), out
    assert "echo a" in describe(cli, "task", "t1")["spec"]["inline"]


def test_task_update_mesh_ref_rejected(cli, mesh):
    ok(cli.create(mesh_doc("m2")))
    ok(create(cli, "task", task_inline("t1", mesh, ["echo a"])))
    out = update(cli, "task", task_inline("t1", "m2", ["echo a"]))
    assert _has_type(out, "immutable"), out
    assert describe(cli, "task", "t1")["spec"]["meshRef"] == "m1"


def test_snapshot_update_add_omitted_field_rejected(cli, mesh):
    ok(create(cli, "snapshot", snap_doc("s1", mesh)))
    out = update(cli, "snapshot",
                 snap_doc("s1", mesh, "  storage:\n    size: 5Gi\n"))
    assert _has_type(out, "immutable"), out
    assert "storage" not in describe(cli, "snapshot", "s1")["spec"]


def test_snapshot_update_change_rejected(cli, mesh):
    ok(create(cli, "snapshot", snap_doc("s1", mesh, "  storage:\n    className: slow\n")))
    out = update(cli, "snapshot", snap_doc("s1", mesh, "  storage:\n    className: fast\n"))
    assert _has_type(out, "immutable"), out
    assert describe(cli, "snapshot", "s1")["spec"]["storage"]["className"] == "slow"


def test_recovery_update_add_scope_rejected(cli, mesh):
    ok(create(cli, "snapshot", snap_doc("s1", mesh)))
    ok(create(cli, "recovery", rec_doc("r1", mesh, "s1")))
    out = update(cli, "recovery",
                 rec_doc("r1", mesh, "s1", "  scope:\n    stores:\n      - x\n"))
    assert _has_type(out, "immutable"), out
    assert "scope" not in describe(cli, "recovery", "r1")["spec"]


def test_update_not_found(cli, mesh):
    out = update(cli, "task", task_inline("ghost", mesh, ["echo"]))
    assert has_error(out, "metadata.name", "not_found"), out


# ================================================================ dependency protection

def test_snapshot_delete_blocked_by_recoveries(cli, mesh):
    ok(create(cli, "snapshot", snap_doc("s1", mesh)))
    ok(create(cli, "recovery", rec_doc("rec-one", mesh, "s1")))
    ok(create(cli, "recovery", rec_doc("rec-two", mesh, "s1")))
    proc = cli.run("snapshot", "delete", "s1")
    assert proc.returncode != 0
    assert proc.stderr == ""
    out = json.loads(proc.stdout)
    assert has_error(out, "metadata.name", "conflict"), out
    msgs = " ".join(e["message"] for e in errors_of(out))
    assert "rec-one" in msgs and "rec-two" in msgs, msgs
    assert describe(cli, "snapshot", "s1")["metadata"]["name"] == "s1"


def test_snapshot_delete_allowed_after_recovery_removed(cli, mesh):
    ok(create(cli, "snapshot", snap_doc("s1", mesh)))
    ok(create(cli, "snapshot", snap_doc("s2", mesh)))
    ok(create(cli, "recovery", rec_doc("r1", mesh, "s1")))
    ok(cli.json("snapshot", "delete", "s2"))
    ok(cli.json("recovery", "delete", "r1"))
    ok(cli.json("snapshot", "delete", "s1"))
    assert list_names(cli, "snapshot") == []
