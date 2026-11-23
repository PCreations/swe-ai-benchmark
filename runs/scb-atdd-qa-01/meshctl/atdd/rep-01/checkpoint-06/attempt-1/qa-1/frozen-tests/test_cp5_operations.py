"""Acceptance tests for checkpoint 5: one-shot operations (task, snapshot,
recovery)."""
import re

import pytest

from conftest import assert_ok, get_errors, has_error

KINDS = ("task", "snapshot", "recovery")
PHASES = {"Initializing", "Running", "Succeeded", "Failed", "Unknown"}


def indent(text, n):
    pad = " " * n
    return "\n".join(pad + line for line in text.strip("\n").splitlines())


def doc(name, spec_yaml=None):
    text = f"metadata:\n  name: {name}\n"
    if spec_yaml is not None:
        text += f"spec:\n{indent(spec_yaml, 2)}\n"
    return text


def create(m, kind, text):
    return m.run(kind, "create", "-f", str(m.write(text)))


def update(m, kind, text):
    return m.run(kind, "update", "-f", str(m.write(text)))


def run(m, kind, name):
    return m.run(kind, "run", name)


def describe(m, kind, name):
    return m.run(kind, "describe", name)


def failed(res):
    assert res.returncode != 0, res
    return get_errors(res)


def ok(res):
    assert res.returncode == 0, res
    return assert_ok(res)


def task_inline(name, lines, mesh_ref="parent"):
    body = "\n".join(lines)
    return doc(name, f"meshRef: {mesh_ref}\ninline: |\n{indent(body, 2)}")


def task_doc(name, mesh_ref="parent"):
    return task_inline(name, ["echo hello"], mesh_ref)


def snap_doc(name, mesh_ref="parent", extra=""):
    return doc(name, f"meshRef: {mesh_ref}\n{extra}")


def rec_doc(name, snapshot="snap", mesh_ref="parent", extra=""):
    return doc(name, f"meshRef: {mesh_ref}\nsnapshotRef: {snapshot}\n{extra}")


@pytest.fixture
def m(mesh):
    ok(mesh.create("metadata:\n  name: parent\n"))
    return mesh


def make(m, kind, name):
    if kind == "task":
        return ok(create(m, "task", task_doc(name)))
    if kind == "snapshot":
        return ok(create(m, "snapshot", snap_doc(name)))
    if "snap" not in [i["name"] for i in ok(m.run("snapshot", "list"))]:
        ok(create(m, "snapshot", snap_doc("snap")))
    return ok(create(m, "recovery", rec_doc(name)))


def stop_parent(m):
    """Stop the parent mesh; it reports status.stable = false afterwards."""
    out = ok(m.update("metadata:\n  name: parent\nspec:\n  instances: 0\n"))
    assert out["status"]["stable"] is False


# ------------------------------------------------------------------ generic CRUD

@pytest.mark.parametrize("kind", KINDS)
def test_create_starts_initializing(m, kind):
    out = make(m, kind, "op1")
    assert out["metadata"]["name"] == "op1"
    assert out["spec"]["meshRef"] == "parent"
    assert out["status"]["state"] == "Initializing"
    assert "detail" not in out["status"]
    assert "storageRef" not in out["status"]


@pytest.mark.parametrize("kind", KINDS)
def test_describe_matches_create(m, kind):
    out = make(m, kind, "op1")
    assert ok(describe(m, kind, "op1")) == out


@pytest.mark.parametrize("kind", KINDS)
def test_list_sorted_by_name(m, kind):
    for name in ("zeta", "alpha", "mid"):
        make(m, kind, name)
    out = ok(m.run(kind, "list"))
    assert isinstance(out, list)
    names = [item["name"] for item in out]
    assert names == ["alpha", "mid", "zeta"]


@pytest.mark.parametrize("kind", KINDS)
def test_list_empty(m, kind):
    assert ok(m.run(kind, "list")) == []


@pytest.mark.parametrize("kind", KINDS)
def test_kinds_are_separate_from_mesh_list(m, kind):
    make(m, kind, "op1")
    assert [i["name"] for i in ok(m.list())] == ["parent"]


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("op", ["describe", "delete", "run"])
def test_not_found(m, kind, op):
    errors = failed(m.run(kind, op, "missing"))
    assert has_error(errors, "metadata.name", "not_found"), errors


@pytest.mark.parametrize("kind", KINDS)
def test_update_not_found(m, kind):
    text = {"task": task_doc("missing"), "snapshot": snap_doc("missing"),
            "recovery": rec_doc("missing")}[kind]
    if kind == "recovery":
        ok(create(m, "snapshot", snap_doc("snap")))
    errors = failed(update(m, kind, text))
    assert has_error(errors, "metadata.name", "not_found"), errors


@pytest.mark.parametrize("kind", KINDS)
def test_invalid_name(m, kind):
    text = {"task": task_doc("Bad_Name"), "snapshot": snap_doc("Bad_Name"),
            "recovery": rec_doc("Bad_Name")}[kind]
    if kind == "recovery":
        ok(create(m, "snapshot", snap_doc("snap")))
    errors = failed(create(m, kind, text))
    assert has_error(errors, "metadata.name", "invalid"), errors


@pytest.mark.parametrize("kind", KINDS)
def test_missing_name(m, kind):
    text = {"task": task_doc("x"), "snapshot": snap_doc("x"),
            "recovery": rec_doc("x")}[kind].replace("metadata:\n  name: x\n", "")
    if kind == "recovery":
        ok(create(m, "snapshot", snap_doc("snap")))
    errors = failed(create(m, kind, text))
    assert has_error(errors, "metadata.name", "required"), errors


@pytest.mark.parametrize("kind", KINDS)
def test_delete(m, kind):
    make(m, kind, "op1")
    res = ok(m.run(kind, "delete", "op1"))
    assert res is not None
    errors = failed(describe(m, kind, "op1"))
    assert has_error(errors, "metadata.name", "not_found"), errors
    assert "op1" not in [i["name"] for i in ok(m.run(kind, "list"))]


@pytest.mark.parametrize("kind", KINDS)
def test_missing_mesh_ref(m, kind):
    if kind == "task":
        text = doc("op1", "inline: echo hi")
    elif kind == "snapshot":
        text = doc("op1", "storage:\n  size: 1Gi")
    else:
        ok(create(m, "snapshot", snap_doc("snap")))
        text = doc("op1", "snapshotRef: snap")
    errors = failed(create(m, kind, text))
    assert has_error(errors, "spec.meshRef", "invalid"), errors


@pytest.mark.parametrize("kind", KINDS)
def test_unknown_mesh_ref(m, kind):
    if kind == "task":
        text = task_doc("op1", mesh_ref="nope")
    elif kind == "snapshot":
        text = snap_doc("op1", mesh_ref="nope")
    else:
        ok(create(m, "snapshot", snap_doc("snap")))
        text = rec_doc("op1", mesh_ref="nope")
    errors = failed(create(m, kind, text))
    assert has_error(errors, "spec.meshRef", "invalid"), errors


@pytest.mark.parametrize("kind", KINDS)
def test_failed_create_persists_nothing(m, kind):
    if kind == "recovery":
        ok(create(m, "snapshot", snap_doc("snap")))
        text = rec_doc("op1", mesh_ref="nope")
    elif kind == "task":
        text = task_doc("op1", mesh_ref="nope")
    else:
        text = snap_doc("op1", mesh_ref="nope")
    errors = failed(create(m, kind, text))
    assert has_error(errors, "spec.meshRef", "invalid"), errors
    errors = failed(describe(m, kind, "op1"))
    assert has_error(errors, "metadata.name", "not_found"), errors


# ------------------------------------------------------------------ run state machine

@pytest.mark.parametrize("kind", KINDS)
def test_run_reaches_succeeded(m, kind):
    make(m, kind, "op1")
    out = ok(run(m, kind, "op1"))
    assert out["metadata"]["name"] == "op1"
    assert out["status"]["state"] == "Succeeded"
    assert "detail" not in out["status"]
    after = ok(describe(m, kind, "op1"))
    assert after["status"]["state"] == "Succeeded"
    assert "detail" not in after["status"]
    listed = ok(m.run(kind, "list"))
    assert [i["name"] for i in listed if i["name"] == "op1"] == ["op1"]


@pytest.mark.parametrize("kind", KINDS)
def test_run_twice_rejected(m, kind):
    make(m, kind, "op1")
    ok(run(m, kind, "op1"))
    errors = failed(run(m, kind, "op1"))
    assert len(errors) >= 1
    match = [e for e in errors if e["field"] == "status.state" and e["type"] == "invalid"]
    assert match, errors
    assert match[0]["message"] == (
        "resource is in state 'Succeeded', expected 'Initializing'")
    # Terminal state is preserved.
    assert ok(describe(m, kind, "op1"))["status"]["state"] == "Succeeded"


def test_run_twice_after_failure_rejected(m):
    ok(create(m, "task", task_inline("t1", ["FAIL: boom"])))
    assert ok(run(m, "task", "t1"))["status"]["state"] == "Failed"
    errors = failed(run(m, "task", "t1"))
    match = [e for e in errors if e["field"] == "status.state" and e["type"] == "invalid"]
    assert match, errors
    assert match[0]["message"] == "resource is in state 'Failed', expected 'Initializing'"
    assert ok(describe(m, "task", "t1"))["status"]["state"] == "Failed"


@pytest.mark.parametrize("kind", ["snapshot", "recovery"])
def test_run_twice_after_unknown_rejected(m, kind):
    make(m, kind, "op1")
    stop_parent(m)
    assert ok(run(m, kind, "op1"))["status"]["state"] == "Unknown"
    errors = failed(run(m, kind, "op1"))
    match = [e for e in errors if e["field"] == "status.state" and e["type"] == "invalid"]
    assert match, errors
    assert match[0]["message"] == "resource is in state 'Unknown', expected 'Initializing'"


# ------------------------------------------------------------------ task

def test_task_with_bundle_ref(m):
    out = ok(create(m, "task", doc("t1", "meshRef: parent\nbundleRef: my-bundle")))
    assert out["spec"]["bundleRef"] == "my-bundle"
    assert "inline" not in out["spec"]
    assert out["status"]["state"] == "Initializing"
    assert ok(run(m, "task", "t1"))["status"]["state"] == "Succeeded"


EXCLUSIVE_MSG = "exactly one of 'spec.inline' or 'spec.bundleRef' must be set"


@pytest.mark.parametrize("spec", [
    "meshRef: parent",
    "meshRef: parent\ninline: echo hi\nbundleRef: b1",
    'meshRef: parent\ninline: ""',
    'meshRef: parent\nbundleRef: ""',
])
def test_task_exclusive_fields(m, spec):
    errors = failed(create(m, "task", doc("t1", spec)))
    match = [e for e in errors if e["field"] == "spec" and e["type"] == "invalid"]
    assert match, errors
    assert match[0]["message"] == EXCLUSIVE_MSG
    failed(describe(m, "task", "t1"))


def test_task_inline_success(m):
    ok(create(m, "task", task_inline("t1", ["echo a", "echo b", "echo c"])))
    out = ok(run(m, "task", "t1"))
    assert out["status"]["state"] == "Succeeded"
    assert "detail" not in out["status"]
    assert "storageRef" not in out["status"]


def _check_fail_detail(detail, positions, reason):
    m = re.fullmatch(r"command (\d+) failed: (.*)", detail)
    assert m, detail
    assert int(m.group(1)) in positions, detail
    assert reason in m.group(2), detail


def test_task_inline_failure_detail(m):
    ok(create(m, "task", task_inline("t1", ["echo a", "FAIL: disk full", "echo c"])))
    out = ok(run(m, "task", "t1"))
    assert out["status"]["state"] == "Failed"
    # The failing command is the second line (index 1 zero-based, 2 one-based).
    _check_fail_detail(out["status"]["detail"], {1, 2}, "disk full")
    after = ok(describe(m, "task", "t1"))
    assert after["status"]["state"] == "Failed"
    assert after["status"]["detail"] == out["status"]["detail"]


def test_task_first_failing_line_reported(m):
    ok(create(m, "task", task_inline(
        "t1", ["echo a", "echo b", "FAIL: first", "FAIL: second"])))
    out = ok(run(m, "task", "t1"))
    assert out["status"]["state"] == "Failed"
    _check_fail_detail(out["status"]["detail"], {2, 3}, "first")
    assert "second" not in out["status"]["detail"]


def test_task_failure_index_consistent(m):
    """Index base is consistent: line N+1 reports index one higher than line N."""
    ok(create(m, "task", task_inline("ta", ["FAIL: x"])))
    ok(create(m, "task", task_inline("tb", ["echo ok", "FAIL: x"])))
    da = ok(run(m, "task", "ta"))["status"]["detail"]
    db = ok(run(m, "task", "tb"))["status"]["detail"]
    ia = int(re.fullmatch(r"command (\d+) failed: .*", da).group(1))
    ib = int(re.fullmatch(r"command (\d+) failed: .*", db).group(1))
    assert ia in (0, 1)
    assert ib == ia + 1


def test_task_fail_only_at_line_start(m):
    ok(create(m, "task", task_inline("t1", ["echo FAIL: not really"])))
    assert ok(run(m, "task", "t1"))["status"]["state"] == "Succeeded"


def test_task_update_spec_immutable(m):
    ok(create(m, "task", task_doc("t1")))
    errors = failed(update(m, "task", task_inline("t1", ["echo changed"])))
    assert any(e["type"] == "immutable" for e in errors), errors
    assert ok(describe(m, "task", "t1"))["spec"]["inline"].strip() == "echo hello"


def test_task_update_adding_field_immutable(m):
    ok(create(m, "task", doc("t1", "meshRef: parent\nbundleRef: b1")))
    errors = failed(update(m, "task", doc(
        "t1", "meshRef: parent\nbundleRef: b1\ninline: echo hi")))
    assert any(e["type"] == "immutable" for e in errors), errors
    assert "inline" not in ok(describe(m, "task", "t1"))["spec"]


def test_task_update_identical_spec_ok(m):
    created = ok(create(m, "task", task_doc("t1")))
    out = ok(update(m, "task", task_doc("t1")))
    assert out["spec"] == created["spec"]
    assert out["status"]["state"] == "Initializing"


def test_task_update_mesh_ref_immutable(m):
    ok(m.create("metadata:\n  name: other\n"))
    ok(create(m, "task", task_doc("t1")))
    errors = failed(update(m, "task", task_doc("t1", mesh_ref="other")))
    assert any(e["type"] == "immutable" for e in errors), errors
    assert ok(describe(m, "task", "t1"))["spec"]["meshRef"] == "parent"


def test_task_duplicate_name(m):
    ok(create(m, "task", task_doc("t1")))
    errors = failed(create(m, "task", task_doc("t1")))
    assert has_error(errors, "metadata.name", "duplicate"), errors


# ------------------------------------------------------------------ snapshot

def test_snapshot_default_memory(m):
    out = ok(create(m, "snapshot", snap_doc("s1")))
    assert out["spec"]["resources"]["memory"] == {"limit": "1Gi", "request": "1Gi"}
    assert "cpu" not in out["spec"]["resources"]


def test_snapshot_explicit_resources(m):
    out = ok(create(m, "snapshot", snap_doc("s1", extra=(
        "resources:\n  memory:\n    limit: 2Gi\n    request: 512Mi\n"
        "  cpu:\n    limit: \"1\"\n    request: 250m"))))
    res = out["spec"]["resources"]
    assert res["memory"] == {"limit": "2Gi", "request": "512Mi"}
    assert res["cpu"] == {"limit": "1000m", "request": "250m"}


def test_snapshot_request_defaults_to_limit(m):
    out = ok(create(m, "snapshot", snap_doc("s1", extra=(
        "resources:\n  memory:\n    limit: 4Gi"))))
    assert out["spec"]["resources"]["memory"] == {"limit": "4Gi", "request": "4Gi"}


def test_snapshot_invalid_memory(m):
    errors = failed(create(m, "snapshot", snap_doc("s1", extra=(
        "resources:\n  memory:\n    limit: lots"))))
    assert has_error(errors, "spec.resources.memory.limit", "invalid"), errors


def test_snapshot_request_exceeds_limit(m):
    errors = failed(create(m, "snapshot", snap_doc("s1", extra=(
        "resources:\n  cpu:\n    limit: 500m\n    request: \"1\""))))
    assert has_error(errors, "spec.resources.cpu.request", "invalid"), errors


def test_snapshot_storage_and_scope_preserved(m):
    out = ok(create(m, "snapshot", snap_doc("s1", extra=(
        "storage:\n  size: 5Gi\n  className: fast\n"
        "scope:\n  stores:\n    - users\n  procedures:\n    - p1"))))
    assert out["spec"]["storage"] == {"size": "5Gi", "className": "fast"}
    assert out["spec"]["scope"] == {"stores": ["users"], "procedures": ["p1"]}
    assert ok(run(m, "snapshot", "s1"))["status"]["state"] == "Succeeded"


def test_snapshot_success_sets_storage_ref(m):
    ok(create(m, "snapshot", snap_doc("s1")))
    out = ok(run(m, "snapshot", "s1"))
    st = out["status"]
    assert st["state"] == "Succeeded"
    assert isinstance(st.get("storageRef"), str) and st["storageRef"]
    assert "detail" not in st
    first = ok(describe(m, "snapshot", "s1"))["status"]["storageRef"]
    second = ok(describe(m, "snapshot", "s1"))["status"]["storageRef"]
    assert first == second == st["storageRef"]


def test_snapshot_unknown_when_mesh_unstable(m):
    ok(create(m, "snapshot", snap_doc("s1")))
    stop_parent(m)
    out = ok(run(m, "snapshot", "s1"))
    st = out["status"]
    assert st["state"] == "Unknown"
    assert isinstance(st.get("detail"), str) and st["detail"]
    assert "storageRef" not in st
    after = ok(describe(m, "snapshot", "s1"))["status"]
    assert after["state"] == "Unknown"
    assert "storageRef" not in after


def test_snapshot_mesh_stability_checked_at_run_time(m):
    stop_parent(m)
    # Created while unstable, but by run time the mesh has been resumed and
    # observed settled.
    ok(create(m, "snapshot", snap_doc("s1")))
    ok(m.update("metadata:\n  name: parent\nspec:\n  instances: 1\n"))
    assert ok(m.describe("parent"))["status"]["stable"] is True
    assert ok(run(m, "snapshot", "s1"))["status"]["state"] == "Succeeded"


def test_snapshot_update_spec_immutable(m):
    ok(create(m, "snapshot", snap_doc("s1", extra="storage:\n  size: 1Gi")))
    errors = failed(update(m, "snapshot", snap_doc("s1", extra="storage:\n  size: 2Gi")))
    assert any(e["type"] == "immutable" for e in errors), errors
    assert ok(describe(m, "snapshot", "s1"))["spec"]["storage"]["size"] == "1Gi"


def test_snapshot_update_adding_omitted_field_immutable(m):
    ok(create(m, "snapshot", snap_doc("s1")))
    errors = failed(update(m, "snapshot", snap_doc("s1", extra="storage:\n  className: fast")))
    assert any(e["type"] == "immutable" for e in errors), errors
    assert "className" not in (ok(describe(m, "snapshot", "s1"))["spec"].get("storage") or {})


def test_snapshot_update_adding_scope_immutable(m):
    ok(create(m, "snapshot", snap_doc("s1")))
    errors = failed(update(m, "snapshot", snap_doc("s1", extra="scope:\n  stores:\n    - a")))
    assert any(e["type"] == "immutable" for e in errors), errors


def test_snapshot_update_resources_immutable(m):
    ok(create(m, "snapshot", snap_doc("s1")))
    errors = failed(update(m, "snapshot", snap_doc(
        "s1", extra="resources:\n  memory:\n    limit: 2Gi")))
    assert any(e["type"] == "immutable" for e in errors), errors
    assert ok(describe(m, "snapshot", "s1"))["spec"]["resources"]["memory"] == {
        "limit": "1Gi", "request": "1Gi"}


# ------------------------------------------------------------------ recovery

def test_recovery_create(m):
    ok(create(m, "snapshot", snap_doc("snap")))
    out = ok(create(m, "recovery", rec_doc("r1")))
    assert out["spec"]["snapshotRef"] == "snap"
    assert out["spec"]["resources"]["memory"] == {"limit": "1Gi", "request": "1Gi"}
    assert out["status"]["state"] == "Initializing"


def test_recovery_missing_snapshot_ref(m):
    errors = failed(create(m, "recovery", doc("r1", "meshRef: parent")))
    assert has_error(errors, "spec.snapshotRef", "invalid"), errors


def test_recovery_unknown_snapshot(m):
    errors = failed(create(m, "recovery", rec_doc("r1", snapshot="ghost")))
    assert has_error(errors, "spec.snapshotRef", "invalid"), errors
    failed(describe(m, "recovery", "r1"))


def test_recovery_snapshot_mesh_mismatch(m):
    ok(m.create("metadata:\n  name: other\n"))
    ok(create(m, "snapshot", snap_doc("snap", mesh_ref="other")))
    errors = failed(create(m, "recovery", rec_doc("r1", snapshot="snap")))
    match = [e for e in errors
             if e["field"] == "spec.snapshotRef" and e["type"] == "invalid"]
    assert match, errors
    assert match[0]["message"] == "snapshot 'snap' belongs to mesh 'other', not 'parent'"


def test_recovery_invalid_memory(m):
    ok(create(m, "snapshot", snap_doc("snap")))
    errors = failed(create(m, "recovery", rec_doc("r1", extra=(
        "resources:\n  memory:\n    limit: 1Gi\n    request: 2Gi"))))
    assert has_error(errors, "spec.resources.memory.request", "invalid"), errors


def test_recovery_with_scope(m):
    ok(create(m, "snapshot", snap_doc("snap")))
    out = ok(create(m, "recovery", rec_doc("r1", extra="scope:\n  tallies:\n    - t1")))
    assert out["spec"]["scope"] == {"tallies": ["t1"]}
    assert ok(run(m, "recovery", "r1"))["status"]["state"] == "Succeeded"


def test_recovery_succeeds_without_storage_ref(m):
    ok(create(m, "snapshot", snap_doc("snap")))
    ok(create(m, "recovery", rec_doc("r1")))
    st = ok(run(m, "recovery", "r1"))["status"]
    assert st["state"] == "Succeeded"
    assert "detail" not in st
    assert "storageRef" not in st


def test_recovery_unknown_when_mesh_unstable(m):
    ok(create(m, "snapshot", snap_doc("snap")))
    ok(create(m, "recovery", rec_doc("r1")))
    stop_parent(m)
    st = ok(run(m, "recovery", "r1"))["status"]
    assert st["state"] == "Unknown"
    assert isinstance(st.get("detail"), str) and st["detail"]
    assert ok(describe(m, "recovery", "r1"))["status"]["state"] == "Unknown"


def test_recovery_update_snapshot_ref_immutable(m):
    ok(create(m, "snapshot", snap_doc("snap")))
    ok(create(m, "snapshot", snap_doc("snap2")))
    ok(create(m, "recovery", rec_doc("r1")))
    errors = failed(update(m, "recovery", rec_doc("r1", snapshot="snap2")))
    assert any(e["type"] == "immutable" for e in errors), errors
    assert ok(describe(m, "recovery", "r1"))["spec"]["snapshotRef"] == "snap"


def test_recovery_update_adding_scope_immutable(m):
    ok(create(m, "snapshot", snap_doc("snap")))
    ok(create(m, "recovery", rec_doc("r1")))
    errors = failed(update(m, "recovery", rec_doc(
        "r1", extra="scope:\n  definitions:\n    - d1")))
    assert any(e["type"] == "immutable" for e in errors), errors
    assert "scope" not in ok(describe(m, "recovery", "r1"))["spec"]


# ------------------------------------------------------------------ dependency protection

def test_snapshot_delete_blocked_by_recoveries(m):
    ok(create(m, "snapshot", snap_doc("snap")))
    ok(create(m, "recovery", rec_doc("rec-b")))
    ok(create(m, "recovery", rec_doc("rec-a")))
    errors = failed(m.run("snapshot", "delete", "snap"))
    match = [e for e in errors
             if e["field"] == "metadata.name" and e["type"] == "conflict"]
    assert match, errors
    assert "rec-a" in match[0]["message"]
    assert "rec-b" in match[0]["message"]
    assert ok(describe(m, "snapshot", "snap"))["metadata"]["name"] == "snap"


def test_snapshot_delete_after_recoveries_removed(m):
    ok(create(m, "snapshot", snap_doc("snap")))
    ok(create(m, "recovery", rec_doc("r1")))
    failed(m.run("snapshot", "delete", "snap"))
    ok(m.run("recovery", "delete", "r1"))
    ok(m.run("snapshot", "delete", "snap"))
    failed(describe(m, "snapshot", "snap"))


def test_snapshot_delete_unaffected_by_other_snapshot_recoveries(m):
    ok(create(m, "snapshot", snap_doc("snap")))
    ok(create(m, "snapshot", snap_doc("lonely")))
    ok(create(m, "recovery", rec_doc("r1", snapshot="snap")))
    ok(m.run("snapshot", "delete", "lonely"))
    assert [i["name"] for i in ok(m.run("snapshot", "list"))] == ["snap"]


# ------------------------------------------------------------------ status shape

@pytest.mark.parametrize("kind", KINDS)
def test_phases_are_known_names(m, kind):
    make(m, kind, "op1")
    for item in ok(m.run(kind, "list")):
        if "status" in item:
            assert item["status"]["state"] in PHASES
    ok(run(m, kind, "op1"))
    assert ok(describe(m, kind, "op1"))["status"]["state"] in PHASES


def test_task_does_not_report_storage_ref(m):
    ok(create(m, "task", task_doc("t1")))
    assert "storageRef" not in ok(run(m, "task", "t1"))["status"]
