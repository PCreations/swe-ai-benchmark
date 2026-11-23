"""Checkpoint 5: one-shot operations (task, snapshot, recovery)."""
import json
import re
import subprocess
import sys

import pytest

from conftest import TIMEOUT, error_set

KINDS = ["task", "snapshot", "recovery"]
DEFAULT_MEMORY = {"limit": "1Gi", "request": "1Gi"}


def run_kind(mesh, kind, *args):
    proc = subprocess.run(
        [sys.executable, "meshctl.py", kind, *args],
        cwd=mesh.workdir,
        env=mesh.env,
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )
    assert proc.stderr == "", f"unexpected stderr: {proc.stderr!r}"
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        pytest.fail(f"stdout is not JSON: {proc.stdout!r}")
    return proc.returncode, data


_counter = {"n": 0}


def kcreate(mesh, kind, content):
    _counter["n"] += 1
    path = mesh.write(f"{kind}-create-{_counter['n']}.yaml", content)
    return run_kind(mesh, kind, "create", "-f", str(path))


def kupdate(mesh, kind, content):
    _counter["n"] += 1
    path = mesh.write(f"{kind}-update-{_counter['n']}.yaml", content)
    return run_kind(mesh, kind, "update", "-f", str(path))


def doc(name, body):
    return f"metadata:\n  name: {name}\nspec:\n{body}\n"


def make_mesh(mesh, name, instances=1):
    rc, data = mesh.create(
        f"metadata:\n  name: {name}\nspec:\n  instances: {instances}\n",
        filename=f"mesh-{name}.yaml",
    )
    assert rc == 0, data
    return data


def destabilize(mesh, name, instances):
    path = mesh.write(f"mesh-{name}-upd-{instances}.yaml",
                      f"metadata:\n  name: {name}\nspec:\n  instances: {instances}\n")
    rc, data = mesh.run("update", "-f", str(path))
    assert rc == 0, data
    assert data["status"]["stable"] is False, data


def task_yaml(name, mesh_ref="m1", inline=None, bundle=None):
    body = f"  meshRef: {mesh_ref}\n" if mesh_ref is not None else ""
    if inline is not None:
        body += "  inline: |\n" + "".join(f"    {line}\n" for line in inline.splitlines())
    if bundle is not None:
        body += f"  bundleRef: {bundle}\n"
    return doc(name, body.rstrip("\n") or "  {}")


def snap_yaml(name, mesh_ref="m1", extra=""):
    body = f"  meshRef: {mesh_ref}" + (("\n" + extra) if extra else "")
    return doc(name, body)


def rec_yaml(name, mesh_ref="m1", snap="s1", extra=""):
    body = f"  meshRef: {mesh_ref}\n  snapshotRef: {snap}" + (("\n" + extra) if extra else "")
    return doc(name, body)


def ok(rc_data):
    rc, data = rc_data
    assert rc == 0, data
    return data


def fail(rc_data):
    rc, data = rc_data
    assert rc != 0, data
    return data


def setup_kind(mesh, kind, name="r1"):
    """Create a valid resource of the given kind referencing mesh m1."""
    make_mesh(mesh, "m1")
    if kind == "task":
        return ok(kcreate(mesh, "task", task_yaml(name, inline="echo hi")))
    if kind == "snapshot":
        return ok(kcreate(mesh, "snapshot", snap_yaml(name)))
    ok(kcreate(mesh, "snapshot", snap_yaml("base-snap")))
    return ok(kcreate(mesh, "recovery", rec_yaml(name, snap="base-snap")))


def state_error_message(current):
    return f"resource is in state '{current}', expected 'Initializing'"


# ------------------------------------------------------------------ generic


@pytest.mark.parametrize("kind", KINDS)
def test_create_starts_initializing(mesh, kind):
    data = setup_kind(mesh, kind)
    assert data["metadata"]["name"] == "r1"
    assert data["status"]["state"] == "Initializing"
    assert "detail" not in data["status"]
    assert "storageRef" not in data["status"]
    rc, desc = run_kind(mesh, kind, "describe", "r1")
    assert rc == 0, desc
    assert desc == data


@pytest.mark.parametrize("kind", KINDS)
def test_list_empty(mesh, kind):
    rc, data = run_kind(mesh, kind, "list")
    assert rc == 0
    assert data == []


@pytest.mark.parametrize("kind", KINDS)
def test_list_sorted_by_name(mesh, kind):
    setup_kind(mesh, kind, name="zeta")
    names = ["zeta"]
    for n in ["alpha", "mid"]:
        if kind == "task":
            ok(kcreate(mesh, kind, task_yaml(n, inline="echo")))
        elif kind == "snapshot":
            ok(kcreate(mesh, kind, snap_yaml(n)))
        else:
            ok(kcreate(mesh, kind, rec_yaml(n, snap="base-snap")))
        names.append(n)
    rc, data = run_kind(mesh, kind, "list")
    assert rc == 0, data
    assert isinstance(data, list)
    assert [d["name"] for d in data] == ["alpha", "mid", "zeta"]


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("op", ["describe", "delete", "run"])
def test_not_found(mesh, kind, op):
    data = fail(run_kind(mesh, kind, op, "ghost"))
    assert error_set(data) == {("metadata.name", "not_found")}


@pytest.mark.parametrize("kind", KINDS)
def test_update_not_found(mesh, kind):
    make_mesh(mesh, "m1")
    data = fail(kupdate(mesh, kind, task_yaml("ghost", inline="echo")))
    assert ("metadata.name", "not_found") in error_set(data)


@pytest.mark.parametrize("kind", KINDS)
def test_invalid_name(mesh, kind):
    make_mesh(mesh, "m1")
    if kind == "task":
        y = task_yaml("Bad_Name", inline="echo")
    elif kind == "snapshot":
        y = snap_yaml("Bad_Name")
    else:
        ok(kcreate(mesh, "snapshot", snap_yaml("s1")))
        y = rec_yaml("Bad_Name")
    data = fail(kcreate(mesh, kind, y))
    assert ("metadata.name", "invalid") in error_set(data)
    _, lst = run_kind(mesh, kind, "list")
    assert lst == []


@pytest.mark.parametrize("kind", KINDS)
def test_missing_mesh_ref(mesh, kind):
    make_mesh(mesh, "m1")
    if kind == "task":
        y = task_yaml("r1", mesh_ref=None, inline="echo")
    elif kind == "snapshot":
        y = doc("r1", "  storage:\n    size: 1Gi")
    else:
        ok(kcreate(mesh, "snapshot", snap_yaml("s1")))
        y = doc("r1", "  snapshotRef: s1")
    data = fail(kcreate(mesh, kind, y))
    assert ("spec.meshRef", "invalid") in error_set(data)


@pytest.mark.parametrize("kind", KINDS)
def test_unknown_mesh_ref(mesh, kind):
    make_mesh(mesh, "m1")
    if kind == "task":
        y = task_yaml("r1", mesh_ref="nomesh", inline="echo")
    elif kind == "snapshot":
        y = snap_yaml("r1", mesh_ref="nomesh")
    else:
        ok(kcreate(mesh, "snapshot", snap_yaml("s1")))
        y = rec_yaml("r1", mesh_ref="nomesh")
    data = fail(kcreate(mesh, kind, y))
    assert ("spec.meshRef", "invalid") in error_set(data)
    _, lst = run_kind(mesh, kind, "list")
    assert lst == []


@pytest.mark.parametrize("kind", KINDS)
def test_delete_removes(mesh, kind):
    setup_kind(mesh, kind)
    rc, data = run_kind(mesh, kind, "delete", "r1")
    assert rc == 0, data
    data = fail(run_kind(mesh, kind, "describe", "r1"))
    assert error_set(data) == {("metadata.name", "not_found")}


@pytest.mark.parametrize("kind", KINDS)
def test_run_twice_rejected(mesh, kind):
    setup_kind(mesh, kind)
    first = ok(run_kind(mesh, kind, "run", "r1"))
    final = first["status"]["state"]
    assert final in ("Succeeded", "Failed", "Unknown")
    data = fail(run_kind(mesh, kind, "run", "r1"))
    assert error_set(data) == {("status.state", "invalid")}
    assert data["errors"][0]["message"] == state_error_message(final)
    # terminal state is irreversible
    _, desc = run_kind(mesh, kind, "describe", "r1")
    assert desc["status"]["state"] == final


@pytest.mark.parametrize("kind", KINDS)
def test_new_kinds_not_in_mesh_list(mesh, kind):
    setup_kind(mesh, kind)
    _, meshes = mesh.run("list")
    assert [m["name"] for m in meshes] == ["m1"]


# --------------------------------------------------------------------- task


def test_task_inline_stored(mesh):
    make_mesh(mesh, "m1")
    data = ok(kcreate(mesh, "task", task_yaml("t1", inline="echo a\necho b")))
    assert data["spec"]["meshRef"] == "m1"
    assert data["spec"]["inline"].splitlines() == ["echo a", "echo b"]
    assert "bundleRef" not in data["spec"]


def test_task_bundle_ref_ok(mesh):
    make_mesh(mesh, "m1")
    data = ok(kcreate(mesh, "task", task_yaml("t1", bundle="my-bundle")))
    assert data["spec"]["bundleRef"] == "my-bundle"
    assert data["status"]["state"] == "Initializing"


EXCLUSIVE_MSG = "exactly one of 'spec.inline' or 'spec.bundleRef' must be set"


def test_task_both_inline_and_bundle_rejected(mesh):
    make_mesh(mesh, "m1")
    data = fail(kcreate(mesh, "task", task_yaml("t1", inline="echo", bundle="b")))
    assert error_set(data) == {("spec", "invalid")}
    assert data["errors"][0]["message"] == EXCLUSIVE_MSG
    _, lst = run_kind(mesh, "task", "list")
    assert lst == []


def test_task_neither_inline_nor_bundle_rejected(mesh):
    make_mesh(mesh, "m1")
    data = fail(kcreate(mesh, "task", task_yaml("t1")))
    assert error_set(data) == {("spec", "invalid")}
    assert data["errors"][0]["message"] == EXCLUSIVE_MSG


@pytest.mark.parametrize("body", ['  inline: ""', '  bundleRef: ""'])
def test_task_empty_value_rejected(mesh, body):
    make_mesh(mesh, "m1")
    data = fail(kcreate(mesh, "task", doc("t1", "  meshRef: m1\n" + body)))
    assert ("spec", "invalid") in error_set(data)
    msgs = [e["message"] for e in data["errors"] if e["field"] == "spec"]
    assert EXCLUSIVE_MSG in msgs


def test_task_run_inline_succeeds(mesh):
    make_mesh(mesh, "m1")
    ok(kcreate(mesh, "task", task_yaml("t1", inline="echo a\necho b")))
    data = ok(run_kind(mesh, "task", "run", "t1"))
    assert data["status"]["state"] == "Succeeded"
    assert "detail" not in data["status"]
    assert "storageRef" not in data["status"]
    _, desc = run_kind(mesh, "task", "describe", "t1")
    assert desc["status"] == data["status"]
    _, lst = run_kind(mesh, "task", "list")
    assert lst[0]["status"]["state"] == "Succeeded"


def test_task_run_bundle_succeeds(mesh):
    make_mesh(mesh, "m1")
    ok(kcreate(mesh, "task", task_yaml("t1", bundle="b1")))
    data = ok(run_kind(mesh, "task", "run", "t1"))
    assert data["status"]["state"] == "Succeeded"


def _detail_match(detail, index_1based, reason):
    m = re.fullmatch(r"command (\d+) failed: (.*)", detail, re.S)
    assert m, detail
    # index base is not pinned by the spec; accept 0- or 1-based
    assert int(m.group(1)) in (index_1based - 1, index_1based), detail
    assert reason in m.group(2), detail
    return int(m.group(1))


def test_task_run_inline_fail_line(mesh):
    make_mesh(mesh, "m1")
    ok(kcreate(mesh, "task", task_yaml("t1", inline="echo a\nFAIL: disk full\necho c")))
    data = ok(run_kind(mesh, "task", "run", "t1"))
    assert data["status"]["state"] == "Failed"
    _detail_match(data["status"]["detail"], 2, "disk full")
    _, desc = run_kind(mesh, "task", "describe", "t1")
    assert desc["status"]["state"] == "Failed"
    assert desc["status"]["detail"] == data["status"]["detail"]


def test_task_run_reports_first_failing_line(mesh):
    make_mesh(mesh, "m1")
    ok(kcreate(mesh, "task", task_yaml("t1", inline="echo a\necho b\nFAIL: first\nFAIL: second")))
    data = ok(run_kind(mesh, "task", "run", "t1"))
    assert data["status"]["state"] == "Failed"
    _detail_match(data["status"]["detail"], 3, "first")
    assert "second" not in data["status"]["detail"]


def test_task_fail_index_consistent_base(mesh):
    make_mesh(mesh, "m1")
    ok(kcreate(mesh, "task", task_yaml("ta", inline="FAIL: x")))
    ok(kcreate(mesh, "task", task_yaml("tb", inline="echo\nFAIL: x")))
    da = ok(run_kind(mesh, "task", "run", "ta"))
    db = ok(run_kind(mesh, "task", "run", "tb"))
    ia = _detail_match(da["status"]["detail"], 1, "x")
    ib = _detail_match(db["status"]["detail"], 2, "x")
    assert ib == ia + 1


def test_task_fail_not_at_line_start_succeeds(mesh):
    make_mesh(mesh, "m1")
    ok(kcreate(mesh, "task", task_yaml("t1", inline="echo FAIL: nope\necho ok")))
    data = ok(run_kind(mesh, "task", "run", "t1"))
    assert data["status"]["state"] == "Succeeded"


def test_task_failed_run_again_rejected(mesh):
    make_mesh(mesh, "m1")
    ok(kcreate(mesh, "task", task_yaml("t1", inline="FAIL: boom")))
    ok(run_kind(mesh, "task", "run", "t1"))
    data = fail(run_kind(mesh, "task", "run", "t1"))
    assert error_set(data) == {("status.state", "invalid")}
    assert data["errors"][0]["message"] == state_error_message("Failed")


# ----------------------------------------------------------------- snapshot


def test_snapshot_defaults_memory(mesh):
    make_mesh(mesh, "m1")
    data = ok(kcreate(mesh, "snapshot", snap_yaml("s1")))
    assert data["spec"]["meshRef"] == "m1"
    assert data["spec"]["resources"]["memory"] == DEFAULT_MEMORY
    assert "scope" not in data["spec"]


def test_snapshot_full_spec_stored(mesh):
    make_mesh(mesh, "m1")
    extra = (
        "  storage:\n    size: 10Gi\n    className: fast\n"
        "  scope:\n    stores: [a, b]\n    tallies: [c]\n"
        "  resources:\n    memory:\n      limit: 2Gi\n      request: 1Gi\n"
        "    cpu:\n      limit: \"2\"\n      request: 500m"
    )
    data = ok(kcreate(mesh, "snapshot", snap_yaml("s1", extra=extra)))
    spec = data["spec"]
    assert spec["storage"] == {"size": "10Gi", "className": "fast"}
    assert spec["scope"] == {"stores": ["a", "b"], "tallies": ["c"]}
    assert spec["resources"]["memory"] == {"limit": "2Gi", "request": "1Gi"}
    assert spec["resources"]["cpu"]["request"] == "500m"
    _, desc = run_kind(mesh, "snapshot", "describe", "s1")
    assert desc["spec"] == spec


@pytest.mark.parametrize(
    "extra,field",
    [
        ("  resources:\n    memory:\n      limit: 1G", "spec.resources.memory.limit"),
        ("  resources:\n    memory:\n      limit: 1Gi\n      request: abc", "spec.resources.memory.request"),
        ("  resources:\n    cpu:\n      limit: abc", "spec.resources.cpu.limit"),
        ("  resources:\n    cpu:\n      limit: \"2\"\n      request: 1Gi", "spec.resources.cpu.request"),
    ],
)
def test_snapshot_invalid_quantities(mesh, extra, field):
    make_mesh(mesh, "m1")
    data = fail(kcreate(mesh, "snapshot", snap_yaml("s1", extra=extra)))
    assert (field, "invalid") in error_set(data)


def test_snapshot_memory_limit_required(mesh):
    make_mesh(mesh, "m1")
    data = fail(kcreate(mesh, "snapshot", snap_yaml("s1", extra="  resources:\n    memory:\n      request: 1Gi")))
    assert ("spec.resources.memory.limit", "required") in error_set(data)


def test_snapshot_run_succeeds_with_storage_ref(mesh):
    make_mesh(mesh, "m1")
    ok(kcreate(mesh, "snapshot", snap_yaml("s1")))
    data = ok(run_kind(mesh, "snapshot", "run", "s1"))
    st = data["status"]
    assert st["state"] == "Succeeded"
    assert isinstance(st["storageRef"], str) and st["storageRef"]
    assert "detail" not in st
    _, d1 = run_kind(mesh, "snapshot", "describe", "s1")
    _, d2 = run_kind(mesh, "snapshot", "describe", "s1")
    assert d1["status"]["storageRef"] == st["storageRef"]
    assert d2["status"]["storageRef"] == st["storageRef"]


@pytest.mark.parametrize("instances", [0, 3])
def test_snapshot_run_unstable_mesh_unknown(mesh, instances):
    make_mesh(mesh, "m1")
    ok(kcreate(mesh, "snapshot", snap_yaml("s1")))
    destabilize(mesh, "m1", instances)
    data = ok(run_kind(mesh, "snapshot", "run", "s1"))
    st = data["status"]
    assert st["state"] == "Unknown"
    assert isinstance(st["detail"], str) and st["detail"]
    assert "storageRef" not in st
    _, desc = run_kind(mesh, "snapshot", "describe", "s1")
    assert desc["status"]["state"] == "Unknown"


def test_snapshot_unknown_run_again_rejected(mesh):
    make_mesh(mesh, "m1")
    ok(kcreate(mesh, "snapshot", snap_yaml("s1")))
    destabilize(mesh, "m1", 0)
    ok(run_kind(mesh, "snapshot", "run", "s1"))
    data = fail(run_kind(mesh, "snapshot", "run", "s1"))
    assert error_set(data) == {("status.state", "invalid")}
    assert data["errors"][0]["message"] == state_error_message("Unknown")


# ----------------------------------------------------------------- recovery


def test_recovery_create_defaults(mesh):
    make_mesh(mesh, "m1")
    ok(kcreate(mesh, "snapshot", snap_yaml("s1")))
    data = ok(kcreate(mesh, "recovery", rec_yaml("rc1")))
    assert data["spec"]["meshRef"] == "m1"
    assert data["spec"]["snapshotRef"] == "s1"
    assert data["spec"]["resources"]["memory"] == DEFAULT_MEMORY
    assert "scope" not in data["spec"]
    assert data["status"]["state"] == "Initializing"


def test_recovery_scope_stored(mesh):
    make_mesh(mesh, "m1")
    ok(kcreate(mesh, "snapshot", snap_yaml("s1")))
    data = ok(kcreate(mesh, "recovery", rec_yaml("rc1", extra="  scope:\n    definitions: [d1]")))
    assert data["spec"]["scope"] == {"definitions": ["d1"]}


def test_recovery_missing_snapshot_ref(mesh):
    make_mesh(mesh, "m1")
    data = fail(kcreate(mesh, "recovery", doc("rc1", "  meshRef: m1")))
    assert ("spec.snapshotRef", "invalid") in error_set(data)


def test_recovery_unknown_snapshot_ref(mesh):
    make_mesh(mesh, "m1")
    data = fail(kcreate(mesh, "recovery", rec_yaml("rc1", snap="nosnap")))
    assert error_set(data) == {("spec.snapshotRef", "invalid")}
    _, lst = run_kind(mesh, "recovery", "list")
    assert lst == []


def test_recovery_snapshot_mesh_mismatch(mesh):
    make_mesh(mesh, "m1")
    make_mesh(mesh, "m2")
    ok(kcreate(mesh, "snapshot", snap_yaml("s1", mesh_ref="m1")))
    data = fail(kcreate(mesh, "recovery", rec_yaml("rc1", mesh_ref="m2", snap="s1")))
    assert error_set(data) == {("spec.snapshotRef", "invalid")}
    assert data["errors"][0]["message"] == "snapshot 's1' belongs to mesh 'm1', not 'm2'"


def test_recovery_invalid_memory(mesh):
    make_mesh(mesh, "m1")
    ok(kcreate(mesh, "snapshot", snap_yaml("s1")))
    data = fail(kcreate(mesh, "recovery", rec_yaml("rc1", extra="  resources:\n    memory:\n      limit: 1G")))
    assert ("spec.resources.memory.limit", "invalid") in error_set(data)


def test_recovery_run_succeeds(mesh):
    make_mesh(mesh, "m1")
    ok(kcreate(mesh, "snapshot", snap_yaml("s1")))
    ok(run_kind(mesh, "snapshot", "run", "s1"))
    ok(kcreate(mesh, "recovery", rec_yaml("rc1")))
    data = ok(run_kind(mesh, "recovery", "run", "rc1"))
    assert data["status"]["state"] == "Succeeded"
    assert "detail" not in data["status"]
    assert "storageRef" not in data["status"]


@pytest.mark.parametrize("instances", [0, 3])
def test_recovery_run_unstable_mesh_unknown(mesh, instances):
    make_mesh(mesh, "m1")
    ok(kcreate(mesh, "snapshot", snap_yaml("s1")))
    ok(run_kind(mesh, "snapshot", "run", "s1"))
    ok(kcreate(mesh, "recovery", rec_yaml("rc1")))
    destabilize(mesh, "m1", instances)
    data = ok(run_kind(mesh, "recovery", "run", "rc1"))
    assert data["status"]["state"] == "Unknown"
    assert isinstance(data["status"]["detail"], str) and data["status"]["detail"]
    _, desc = run_kind(mesh, "recovery", "describe", "rc1")
    assert desc["status"]["state"] == "Unknown"


# --------------------------------------------------------- spec immutability


def immutable_types(data):
    return {t for _, t in error_set(data)}


def test_task_update_same_spec_ok(mesh):
    make_mesh(mesh, "m1")
    y = task_yaml("t1", inline="echo a")
    ok(kcreate(mesh, "task", y))
    data = ok(kupdate(mesh, "task", y))
    assert data["spec"]["inline"].splitlines() == ["echo a"]
    assert data["status"]["state"] == "Initializing"


@pytest.mark.parametrize(
    "new",
    [
        task_yaml("t1", inline="echo changed"),
        task_yaml("t1", mesh_ref="m2", inline="echo a"),
        task_yaml("t1", inline="echo a", bundle="added"),
    ],
)
def test_task_spec_immutable(mesh, new):
    make_mesh(mesh, "m1")
    make_mesh(mesh, "m2")
    created = ok(kcreate(mesh, "task", task_yaml("t1", inline="echo a")))
    data = fail(kupdate(mesh, "task", new))
    assert "immutable" in immutable_types(data)
    _, desc = run_kind(mesh, "task", "describe", "t1")
    assert desc == created


@pytest.mark.parametrize(
    "extra",
    [
        "  storage:\n    size: 5Gi",
        "  scope:\n    stores: [a]",
        "  resources:\n    memory:\n      limit: 2Gi\n      request: 2Gi",
        "  resources:\n    cpu:\n      limit: \"1\"",
    ],
)
def test_snapshot_spec_immutable_add_field(mesh, extra):
    make_mesh(mesh, "m1")
    created = ok(kcreate(mesh, "snapshot", snap_yaml("s1")))
    data = fail(kupdate(mesh, "snapshot", snap_yaml("s1", extra=extra)))
    assert "immutable" in immutable_types(data)
    _, desc = run_kind(mesh, "snapshot", "describe", "s1")
    assert desc == created


def test_snapshot_spec_immutable_change_field(mesh):
    make_mesh(mesh, "m1")
    created = ok(kcreate(mesh, "snapshot", snap_yaml("s1", extra="  storage:\n    size: 5Gi")))
    data = fail(kupdate(mesh, "snapshot", snap_yaml("s1", extra="  storage:\n    size: 6Gi")))
    assert "immutable" in immutable_types(data)
    _, desc = run_kind(mesh, "snapshot", "describe", "s1")
    assert desc == created


def test_snapshot_spec_immutable_mesh_ref(mesh):
    make_mesh(mesh, "m1")
    make_mesh(mesh, "m2")
    ok(kcreate(mesh, "snapshot", snap_yaml("s1")))
    data = fail(kupdate(mesh, "snapshot", snap_yaml("s1", mesh_ref="m2")))
    assert "immutable" in immutable_types(data)


@pytest.mark.parametrize(
    "new",
    [
        rec_yaml("rc1", snap="s2"),
        rec_yaml("rc1", extra="  scope:\n    procedures: [p]"),
    ],
)
def test_recovery_spec_immutable(mesh, new):
    make_mesh(mesh, "m1")
    ok(kcreate(mesh, "snapshot", snap_yaml("s1")))
    ok(kcreate(mesh, "snapshot", snap_yaml("s2")))
    created = ok(kcreate(mesh, "recovery", rec_yaml("rc1")))
    data = fail(kupdate(mesh, "recovery", new))
    assert "immutable" in immutable_types(data)
    _, desc = run_kind(mesh, "recovery", "describe", "rc1")
    assert desc == created


# ------------------------------------------------------ dependency protection


def test_snapshot_delete_blocked_by_recovery(mesh):
    make_mesh(mesh, "m1")
    ok(kcreate(mesh, "snapshot", snap_yaml("s1")))
    ok(kcreate(mesh, "recovery", rec_yaml("rec-a")))
    ok(kcreate(mesh, "recovery", rec_yaml("rec-b")))
    data = fail(run_kind(mesh, "snapshot", "delete", "s1"))
    assert error_set(data) == {("metadata.name", "conflict")}
    msg = data["errors"][0]["message"]
    assert "rec-a" in msg and "rec-b" in msg
    ok(run_kind(mesh, "snapshot", "describe", "s1"))


def test_snapshot_delete_allowed_after_recovery_removed(mesh):
    make_mesh(mesh, "m1")
    ok(kcreate(mesh, "snapshot", snap_yaml("s1")))
    ok(kcreate(mesh, "recovery", rec_yaml("rec-a")))
    ok(run_kind(mesh, "recovery", "delete", "rec-a"))
    ok(run_kind(mesh, "snapshot", "delete", "s1"))
    _, lst = run_kind(mesh, "snapshot", "list")
    assert lst == []


def test_snapshot_delete_unreferenced_ok(mesh):
    make_mesh(mesh, "m1")
    ok(kcreate(mesh, "snapshot", snap_yaml("s1")))
    ok(kcreate(mesh, "snapshot", snap_yaml("s2")))
    ok(kcreate(mesh, "recovery", rec_yaml("rec-a", snap="s2")))
    ok(run_kind(mesh, "snapshot", "delete", "s1"))
