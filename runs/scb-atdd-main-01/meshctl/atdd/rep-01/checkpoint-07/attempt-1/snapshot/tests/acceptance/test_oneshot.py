"""Acceptance tests for the one-shot resource kinds: task, snapshot, recovery."""

import pytest

from conftest import Runner, error_pairs

TERMINAL = {
    "task": {"Succeeded", "Failed"},
    "snapshot": {"Succeeded", "Failed", "Unknown"},
    "recovery": {"Succeeded", "Failed", "Unknown"},
}
KINDS = ["task", "snapshot", "recovery"]


@pytest.fixture
def task(tmp_path, mesh):
    r = Runner(tmp_path, kind="task")
    r._counter = 2000
    return r


@pytest.fixture
def snapshot(tmp_path, mesh):
    r = Runner(tmp_path, kind="snapshot")
    r._counter = 3000
    return r


@pytest.fixture
def recovery(tmp_path, mesh):
    r = Runner(tmp_path, kind="recovery")
    r._counter = 4000
    return r


@pytest.fixture
def kinds(task, snapshot, recovery):
    return {"task": task, "snapshot": snapshot, "recovery": recovery}


def ok(code, data):
    assert code == 0, data
    assert "errors" not in data if isinstance(data, dict) else True, data
    return data


def rejected(code, data, *pairs):
    assert code == 1, data
    found = error_pairs(data)
    for pair in pairs:
        assert pair in found, (pair, data)
    return found


def find_error(data, field, type_):
    for e in data["errors"]:
        if e["field"] == field and e["type"] == type_:
            return e
    raise AssertionError(f"no error {field}/{type_} in {data}")


def make_mesh(mesh, name, extra=""):
    return ok(*mesh.create(f"metadata:\n  name: {name}\n{extra}"))


def task_doc(name, mesh_ref="m1", inline=None, bundle_ref=None):
    lines = ["metadata:", f"  name: {name}", "spec:"]
    if mesh_ref is not None:
        lines.append(f"  meshRef: {mesh_ref}")
    if inline is not None:
        lines.append("  inline: |")
        for line in inline.split("\n"):
            lines.append(f"    {line}")
    if bundle_ref is not None:
        lines.append(f"  bundleRef: {bundle_ref}")
    if len(lines) == 3:
        lines[-1] = "spec: {}"
    return "\n".join(lines) + "\n"


def snap_doc(name, mesh_ref="m1", extra=""):
    lines = ["metadata:", f"  name: {name}", "spec:"]
    if mesh_ref is not None:
        lines.append(f"  meshRef: {mesh_ref}")
    body = "\n".join(lines) + "\n" + extra
    if mesh_ref is None and not extra:
        body = f"metadata:\n  name: {name}\nspec: {{}}\n"
    return body


def rec_doc(name, mesh_ref="m1", snapshot_ref="s1", extra=""):
    lines = ["metadata:", f"  name: {name}", "spec:"]
    if mesh_ref is not None:
        lines.append(f"  meshRef: {mesh_ref}")
    if snapshot_ref is not None:
        lines.append(f"  snapshotRef: {snapshot_ref}")
    if len(lines) == 3 and not extra:
        return f"metadata:\n  name: {name}\nspec: {{}}\n"
    return "\n".join(lines) + "\n" + extra


def update(runner, content):
    return runner.run("update", "-f", str(runner.write(content)))


def valid_doc(kind, name="r1"):
    if kind == "task":
        return task_doc(name, inline="echo hello")
    if kind == "snapshot":
        return snap_doc(name)
    return rec_doc(name)


def setup_for(kind, mesh, snapshot):
    make_mesh(mesh, "m1")
    if kind == "recovery":
        ok(*snapshot.create(snap_doc("s1")))


def scale_mesh_unstable(mesh, name):
    code, data = update(mesh, f"metadata:\n  name: {name}\nspec:\n  instances: 3\n")
    assert code == 0, data
    assert data["status"]["stable"] is False, data


# --- task create ----------------------------------------------------------------


def test_task_create_inline(mesh, task):
    make_mesh(mesh, "m1")
    data = ok(*task.create(task_doc("t1", inline="echo a\necho b")))
    assert data["metadata"]["name"] == "t1"
    assert data["spec"]["meshRef"] == "m1"
    assert data["spec"]["inline"].splitlines() == ["echo a", "echo b"]
    assert "bundleRef" not in data["spec"]
    assert data["status"]["state"] == "Initializing"
    assert "detail" not in data["status"]
    assert "storageRef" not in data["status"]


def test_task_create_bundle_ref(mesh, task):
    make_mesh(mesh, "m1")
    data = ok(*task.create(task_doc("t1", bundle_ref="bundle-a")))
    assert data["spec"]["bundleRef"] == "bundle-a"
    assert "inline" not in data["spec"]
    assert data["status"]["state"] == "Initializing"


def test_task_describe_matches_create(mesh, task):
    make_mesh(mesh, "m1")
    created = ok(*task.create(task_doc("t1", inline="echo a")))
    assert ok(*task.run("describe", "t1")) == created


def test_task_missing_mesh(task):
    code, data = task.create(task_doc("t1", mesh_ref="ghost", inline="echo"))
    rejected(code, data, ("spec.meshRef", "invalid"))
    assert task.run("list")[1] == []


def test_task_meshref_omitted(mesh, task):
    make_mesh(mesh, "m1")
    code, data = task.create(task_doc("t1", mesh_ref=None, inline="echo"))
    rejected(code, data, ("spec.meshRef", "invalid"))


EXCL_MSG = "exactly one of 'spec.inline' or 'spec.bundleRef' must be set"


def test_task_both_inline_and_bundle(mesh, task):
    make_mesh(mesh, "m1")
    code, data = task.create(task_doc("t1", inline="echo", bundle_ref="b"))
    rejected(code, data, ("spec", "invalid"))
    assert find_error(data, "spec", "invalid")["message"] == EXCL_MSG
    assert task.run("list")[1] == []


def test_task_neither_inline_nor_bundle(mesh, task):
    make_mesh(mesh, "m1")
    code, data = task.create(task_doc("t1"))
    rejected(code, data, ("spec", "invalid"))
    assert find_error(data, "spec", "invalid")["message"] == EXCL_MSG


@pytest.mark.parametrize(
    "spec_lines",
    ['  inline: ""', '  bundleRef: ""', '  inline: ""\n  bundleRef: ""'],
)
def test_task_empty_values_invalid(mesh, task, spec_lines):
    make_mesh(mesh, "m1")
    code, data = task.create(f"metadata:\n  name: t1\nspec:\n  meshRef: m1\n{spec_lines}\n")
    rejected(code, data, ("spec", "invalid"))
    assert find_error(data, "spec", "invalid")["message"] == EXCL_MSG


# --- generic create / list / describe / delete ------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_create_initializing(kind, mesh, kinds):
    setup_for(kind, mesh, kinds["snapshot"])
    data = ok(*kinds[kind].create(valid_doc(kind, "r1")))
    assert data["metadata"]["name"] == "r1"
    assert data["status"]["state"] == "Initializing"
    assert "detail" not in data["status"]


@pytest.mark.parametrize("kind", KINDS)
def test_list_empty(kind, kinds):
    code, data = kinds[kind].run("list")
    assert code == 0
    assert data == []


@pytest.mark.parametrize("kind", KINDS)
def test_list_sorted(kind, mesh, kinds):
    setup_for(kind, mesh, kinds["snapshot"])
    r = kinds[kind]
    for name in ["zeta", "alpha", "mid"]:
        ok(*r.create(valid_doc(kind, name)))
    code, data = r.run("list")
    assert code == 0
    names = [d["metadata"]["name"] for d in data]
    if kind == "snapshot":
        names = [n for n in names if n != "s1"]
    assert names == ["alpha", "mid", "zeta"]
    all_names = [d["metadata"]["name"] for d in data]
    assert all_names == sorted(all_names)


@pytest.mark.parametrize("kind", KINDS)
def test_describe_missing(kind, kinds):
    code, data = kinds[kind].run("describe", "nope")
    rejected(code, data, ("metadata.name", "not_found"))


@pytest.mark.parametrize("kind", KINDS)
def test_delete_missing(kind, kinds):
    code, data = kinds[kind].run("delete", "nope")
    rejected(code, data, ("metadata.name", "not_found"))


@pytest.mark.parametrize("kind", KINDS)
def test_run_missing(kind, kinds):
    code, data = kinds[kind].run("run", "nope")
    rejected(code, data, ("metadata.name", "not_found"))


@pytest.mark.parametrize("kind", KINDS)
def test_update_missing(kind, mesh, kinds):
    setup_for(kind, mesh, kinds["snapshot"])
    code, data = update(kinds[kind], valid_doc(kind, "nope"))
    rejected(code, data, ("metadata.name", "not_found"))


@pytest.mark.parametrize("kind", KINDS)
def test_delete_then_gone(kind, mesh, kinds):
    setup_for(kind, mesh, kinds["snapshot"])
    r = kinds[kind]
    ok(*r.create(valid_doc(kind, "r1")))
    ok(*r.run("delete", "r1"))
    code, data = r.run("describe", "r1")
    rejected(code, data, ("metadata.name", "not_found"))


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("name", ["Bad_Name", "-ab", "ab-", "a"])
def test_name_invalid(kind, name, mesh, kinds):
    setup_for(kind, mesh, kinds["snapshot"])
    doc = valid_doc(kind, "placeholder").replace("name: placeholder", f'name: "{name}"')
    code, data = kinds[kind].create(doc)
    rejected(code, data, ("metadata.name", "invalid"))


@pytest.mark.parametrize("kind", KINDS)
def test_name_required(kind, mesh, kinds):
    setup_for(kind, mesh, kinds["snapshot"])
    doc = valid_doc(kind, "placeholder").replace("metadata:\n  name: placeholder\n", "")
    code, data = kinds[kind].create(doc)
    rejected(code, data, ("metadata.name", "required"))


@pytest.mark.parametrize("kind", KINDS)
def test_kinds_are_separate_stores(kind, mesh, kinds):
    setup_for(kind, mesh, kinds["snapshot"])
    ok(*kinds[kind].create(valid_doc(kind, "r1")))
    code, data = mesh.run("describe", "r1")
    rejected(code, data, ("metadata.name", "not_found"))
    for other in KINDS:
        if other != kind:
            code, data = kinds[other].run("describe", "r1")
            rejected(code, data, ("metadata.name", "not_found"))


# --- run state machine ------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_run_reaches_terminal_and_persists(kind, mesh, kinds):
    setup_for(kind, mesh, kinds["snapshot"])
    r = kinds[kind]
    ok(*r.create(valid_doc(kind, "r1")))
    code, _ = r.run("run", "r1")
    assert code == 0
    d = ok(*r.run("describe", "r1"))
    assert d["status"]["state"] == "Succeeded"
    assert "detail" not in d["status"]
    assert ok(*r.run("describe", "r1")) == d


@pytest.mark.parametrize("kind", KINDS)
def test_run_twice_rejected(kind, mesh, kinds):
    setup_for(kind, mesh, kinds["snapshot"])
    r = kinds[kind]
    ok(*r.create(valid_doc(kind, "r1")))
    assert r.run("run", "r1")[0] == 0
    before = ok(*r.run("describe", "r1"))
    code, data = r.run("run", "r1")
    rejected(code, data, ("status.state", "invalid"))
    assert find_error(data, "status.state", "invalid")["message"] == (
        "resource is in state 'Succeeded', expected 'Initializing'"
    )
    assert ok(*r.run("describe", "r1")) == before


def test_task_run_failed_cannot_rerun(mesh, task):
    make_mesh(mesh, "m1")
    ok(*task.create(task_doc("t1", inline="FAIL: boom")))
    task.run("run", "t1")
    code, data = task.run("run", "t1")
    rejected(code, data, ("status.state", "invalid"))
    assert find_error(data, "status.state", "invalid")["message"] == (
        "resource is in state 'Failed', expected 'Initializing'"
    )


# --- task inline execution ----------------------------------------------------------


def test_task_inline_success(mesh, task):
    make_mesh(mesh, "m1")
    ok(*task.create(task_doc("t1", inline="echo one\necho two\necho three")))
    task.run("run", "t1")
    d = ok(*task.run("describe", "t1"))
    assert d["status"]["state"] == "Succeeded"
    assert "detail" not in d["status"]
    assert "storageRef" not in d["status"]


def test_task_bundle_ref_run_succeeds(mesh, task):
    make_mesh(mesh, "m1")
    ok(*task.create(task_doc("t1", bundle_ref="bundle-x")))
    task.run("run", "t1")
    d = ok(*task.run("describe", "t1"))
    assert d["status"]["state"] in TERMINAL["task"]


def _index_detail(d):
    detail = d["status"]["detail"]
    assert detail.startswith("command ")
    assert detail.endswith(" failed: disk full")
    return detail[len("command "):-len(" failed: disk full")]


def test_task_inline_failure_detail(mesh, task):
    make_mesh(mesh, "m1")
    ok(*task.create(task_doc("t1", inline="echo a\nFAIL: disk full\necho c")))
    task.run("run", "t1")
    d = ok(*task.run("describe", "t1"))
    assert d["status"]["state"] == "Failed"
    # failing line is the second line; accept 0- or 1-based indexing
    assert _index_detail(d) in ("1", "2")


def test_task_inline_first_failure_reported(mesh, task):
    make_mesh(mesh, "m1")
    ok(*task.create(task_doc("t1", inline="FAIL: disk full\nFAIL: other")))
    task.run("run", "t1")
    d = ok(*task.run("describe", "t1"))
    assert d["status"]["state"] == "Failed"
    assert _index_detail(d) in ("0", "1")


def test_task_inline_failure_index_consistent(mesh, task):
    make_mesh(mesh, "m1")
    ok(*task.create(task_doc("ta", inline="FAIL: disk full")))
    ok(*task.create(task_doc("tb", inline="echo\necho\nFAIL: disk full")))
    task.run("run", "ta")
    task.run("run", "tb")
    ia = int(_index_detail(ok(*task.run("describe", "ta"))))
    ib = int(_index_detail(ok(*task.run("describe", "tb"))))
    assert ib - ia == 2


def test_task_fail_not_at_line_start_succeeds(mesh, task):
    make_mesh(mesh, "m1")
    ok(*task.create(task_doc("t1", inline="echo FAIL: not really\necho ok")))
    task.run("run", "t1")
    d = ok(*task.run("describe", "t1"))
    assert d["status"]["state"] == "Succeeded"


# --- snapshot -----------------------------------------------------------------------


def test_snapshot_defaults(mesh, snapshot):
    make_mesh(mesh, "m1")
    data = ok(*snapshot.create(snap_doc("s1")))
    spec = data["spec"]
    assert spec["meshRef"] == "m1"
    assert spec["resources"]["memory"] == {"limit": "1Gi", "request": "1Gi"}
    assert "cpu" not in spec["resources"]
    assert "scope" not in spec
    assert data["status"]["state"] == "Initializing"
    assert "storageRef" not in data["status"]


def test_snapshot_full_spec_preserved(mesh, snapshot):
    make_mesh(mesh, "m1")
    extra = (
        "  storage:\n    size: 5Gi\n    className: fast\n"
        "  scope:\n    stores: [a, b]\n    tallies: [c]\n"
        "  resources:\n    memory:\n      limit: 2Gi\n      request: 512Mi\n"
        "    cpu:\n      limit: '2'\n      request: 500m\n"
    )
    data = ok(*snapshot.create(snap_doc("s1", extra=extra)))
    spec = data["spec"]
    assert spec["storage"] == {"size": "5Gi", "className": "fast"}
    assert spec["scope"]["stores"] == ["a", "b"]
    assert spec["scope"]["tallies"] == ["c"]
    assert spec["resources"]["memory"] == {"limit": "2Gi", "request": "512Mi"}
    assert spec["resources"]["cpu"] == {"limit": "2", "request": "500m"}


@pytest.mark.parametrize("kind", ["snapshot", "recovery"])
def test_memory_request_defaults_to_limit(kind, mesh, kinds):
    setup_for(kind, mesh, kinds["snapshot"])
    doc = valid_doc(kind, "r9") + "  resources:\n    memory:\n      limit: 256Mi\n"
    data = ok(*kinds[kind].create(doc))
    assert data["spec"]["resources"]["memory"] == {"limit": "256Mi", "request": "256Mi"}


@pytest.mark.parametrize("kind", ["snapshot", "recovery"])
def test_cpu_request_defaults_to_limit(kind, mesh, kinds):
    setup_for(kind, mesh, kinds["snapshot"])
    doc = valid_doc(kind, "r9") + "  resources:\n    cpu:\n      limit: 250m\n"
    data = ok(*kinds[kind].create(doc))
    assert data["spec"]["resources"]["cpu"] == {"limit": "250m", "request": "250m"}
    assert data["spec"]["resources"]["memory"] == {"limit": "1Gi", "request": "1Gi"}


@pytest.mark.parametrize("kind", ["snapshot", "recovery"])
@pytest.mark.parametrize("value", ["1GB", "abc", "-1Gi"])
def test_memory_invalid(kind, value, mesh, kinds):
    setup_for(kind, mesh, kinds["snapshot"])
    doc = valid_doc(kind, "r9") + f'  resources:\n    memory:\n      limit: "{value}"\n'
    code, data = kinds[kind].create(doc)
    rejected(code, data, ("spec.resources.memory.limit", "invalid"))
    code, data = kinds[kind].run("describe", "r9")
    rejected(code, data, ("metadata.name", "not_found"))


@pytest.mark.parametrize("kind", ["snapshot", "recovery"])
def test_memory_limit_required(kind, mesh, kinds):
    setup_for(kind, mesh, kinds["snapshot"])
    doc = valid_doc(kind, "r9") + "  resources:\n    memory:\n      request: 1Gi\n"
    code, data = kinds[kind].create(doc)
    rejected(code, data, ("spec.resources.memory.limit", "required"))


@pytest.mark.parametrize("kind", ["snapshot", "recovery"])
def test_memory_request_exceeds_limit(kind, mesh, kinds):
    setup_for(kind, mesh, kinds["snapshot"])
    doc = valid_doc(kind, "r9") + "  resources:\n    memory:\n      limit: 1Gi\n      request: 2Gi\n"
    code, data = kinds[kind].create(doc)
    assert code == 1
    assert any(f.startswith("spec.resources.memory.") and t == "invalid" for f, t in error_pairs(data))


@pytest.mark.parametrize("kind", ["snapshot", "recovery"])
def test_cpu_invalid(kind, mesh, kinds):
    setup_for(kind, mesh, kinds["snapshot"])
    doc = valid_doc(kind, "r9") + '  resources:\n    cpu:\n      limit: "abc"\n'
    code, data = kinds[kind].create(doc)
    rejected(code, data, ("spec.resources.cpu.limit", "invalid"))


def test_snapshot_missing_mesh(snapshot):
    code, data = snapshot.create(snap_doc("s1", mesh_ref="ghost"))
    rejected(code, data, ("spec.meshRef", "invalid"))
    assert snapshot.run("list")[1] == []


def test_snapshot_meshref_omitted(mesh, snapshot):
    make_mesh(mesh, "m1")
    code, data = snapshot.create(snap_doc("s1", mesh_ref=None))
    rejected(code, data, ("spec.meshRef", "invalid"))


def test_snapshot_run_succeeds_with_storage_ref(mesh, snapshot):
    make_mesh(mesh, "m1")
    ok(*snapshot.create(snap_doc("s1")))
    assert snapshot.run("run", "s1")[0] == 0
    d = ok(*snapshot.run("describe", "s1"))
    assert d["status"]["state"] == "Succeeded"
    ref = d["status"]["storageRef"]
    assert isinstance(ref, str) and ref
    assert "detail" not in d["status"]
    # stable across reads
    assert ok(*snapshot.run("describe", "s1"))["status"]["storageRef"] == ref
    listed = ok(*snapshot.run("list"))
    assert listed[0]["status"]["storageRef"] == ref


def test_snapshot_storage_ref_deterministic_across_envs(tmp_path, mesh, snapshot):
    make_mesh(mesh, "m1")
    ok(*snapshot.create(snap_doc("s1")))
    snapshot.run("run", "s1")
    ref1 = ok(*snapshot.run("describe", "s1"))["status"]["storageRef"]
    # same sequence in a second isolated environment yields same reference
    other = tmp_path / "other"
    other.mkdir()
    m2 = Runner(other)
    s2 = Runner(other, kind="snapshot")
    s2._counter = 5000
    ok(*m2.create("metadata:\n  name: m1\n"))
    ok(*s2.create(snap_doc("s1")))
    s2.run("run", "s1")
    ref2 = ok(*s2.run("describe", "s1"))["status"]["storageRef"]
    assert ref1 == ref2


def test_snapshot_run_unstable_mesh_unknown(mesh, snapshot):
    make_mesh(mesh, "m1")
    ok(*snapshot.create(snap_doc("s1")))
    scale_mesh_unstable(mesh, "m1")
    assert snapshot.run("run", "s1")[0] == 0
    d = ok(*snapshot.run("describe", "s1"))
    assert d["status"]["state"] == "Unknown"
    assert isinstance(d["status"]["detail"], str) and d["status"]["detail"]
    assert "storageRef" not in d["status"]
    code, data = snapshot.run("run", "s1")
    rejected(code, data, ("status.state", "invalid"))
    assert find_error(data, "status.state", "invalid")["message"] == (
        "resource is in state 'Unknown', expected 'Initializing'"
    )


# --- recovery -----------------------------------------------------------------------


def test_recovery_create_defaults(mesh, snapshot, recovery):
    make_mesh(mesh, "m1")
    ok(*snapshot.create(snap_doc("s1")))
    data = ok(*recovery.create(rec_doc("r1")))
    spec = data["spec"]
    assert spec["meshRef"] == "m1"
    assert spec["snapshotRef"] == "s1"
    assert spec["resources"]["memory"] == {"limit": "1Gi", "request": "1Gi"}
    assert "scope" not in spec
    assert data["status"]["state"] == "Initializing"


def test_recovery_with_scope(mesh, snapshot, recovery):
    make_mesh(mesh, "m1")
    ok(*snapshot.create(snap_doc("s1")))
    data = ok(*recovery.create(rec_doc("r1", extra="  scope:\n    definitions: [x]\n")))
    assert data["spec"]["scope"]["definitions"] == ["x"]


def test_recovery_missing_mesh(mesh, snapshot, recovery):
    make_mesh(mesh, "m1")
    ok(*snapshot.create(snap_doc("s1")))
    code, data = recovery.create(rec_doc("r1", mesh_ref="ghost"))
    rejected(code, data, ("spec.meshRef", "invalid"))
    assert recovery.run("list")[1] == []


def test_recovery_missing_snapshot(mesh, recovery):
    make_mesh(mesh, "m1")
    code, data = recovery.create(rec_doc("r1", snapshot_ref="ghost-snap"))
    rejected(code, data, ("spec.snapshotRef", "invalid"))
    assert recovery.run("list")[1] == []


def test_recovery_snapshot_ref_omitted(mesh, snapshot, recovery):
    make_mesh(mesh, "m1")
    code, data = recovery.create(rec_doc("r1", snapshot_ref=None))
    rejected(code, data, ("spec.snapshotRef", "invalid"))


def test_recovery_snapshot_mesh_mismatch(mesh, snapshot, recovery):
    make_mesh(mesh, "m1")
    make_mesh(mesh, "m2")
    ok(*snapshot.create(snap_doc("s1", mesh_ref="m1")))
    code, data = recovery.create(rec_doc("r1", mesh_ref="m2", snapshot_ref="s1"))
    rejected(code, data, ("spec.snapshotRef", "invalid"))
    assert find_error(data, "spec.snapshotRef", "invalid")["message"] == (
        "snapshot 's1' belongs to mesh 'm1', not 'm2'"
    )
    assert recovery.run("list")[1] == []


def test_recovery_run_succeeds(mesh, snapshot, recovery):
    make_mesh(mesh, "m1")
    ok(*snapshot.create(snap_doc("s1")))
    snapshot.run("run", "s1")
    ok(*recovery.create(rec_doc("r1")))
    assert recovery.run("run", "r1")[0] == 0
    d = ok(*recovery.run("describe", "r1"))
    assert d["status"]["state"] == "Succeeded"
    assert "detail" not in d["status"]
    assert "storageRef" not in d["status"]


def test_recovery_run_unstable_mesh_unknown(mesh, snapshot, recovery):
    make_mesh(mesh, "m1")
    ok(*snapshot.create(snap_doc("s1")))
    ok(*recovery.create(rec_doc("r1")))
    scale_mesh_unstable(mesh, "m1")
    assert recovery.run("run", "r1")[0] == 0
    d = ok(*recovery.run("describe", "r1"))
    assert d["status"]["state"] == "Unknown"
    assert isinstance(d["status"]["detail"], str) and d["status"]["detail"]


# --- immutability -------------------------------------------------------------------


@pytest.mark.parametrize(
    "kind,doc",
    [
        ("task", task_doc("r1", inline="echo changed")),
        ("task", task_doc("r1", bundle_ref="b")),
        ("snapshot", snap_doc("r1", extra="  storage:\n    size: 9Gi\n")),
        ("snapshot", snap_doc("r1", extra="  scope:\n    stores: [a]\n")),
        ("snapshot", snap_doc("r1", extra="  resources:\n    memory:\n      limit: 2Gi\n")),
        ("recovery", rec_doc("r1", extra="  scope:\n    stores: [a]\n")),
        ("recovery", rec_doc("r1", extra="  resources:\n    cpu:\n      limit: 1\n")),
    ],
)
def test_spec_change_immutable(kind, doc, mesh, kinds):
    setup_for(kind, mesh, kinds["snapshot"])
    r = kinds[kind]
    ok(*r.create(valid_doc(kind, "r1")))
    before = ok(*r.run("describe", "r1"))
    code, data = update(r, doc)
    assert code == 1, data
    assert any(t == "immutable" for _, t in error_pairs(data)), data
    assert ok(*r.run("describe", "r1")) == before


@pytest.mark.parametrize("kind", KINDS)
def test_meshref_change_immutable(kind, mesh, kinds):
    setup_for(kind, mesh, kinds["snapshot"])
    make_mesh(mesh, "m2")
    r = kinds[kind]
    ok(*r.create(valid_doc(kind, "r1")))
    before = ok(*r.run("describe", "r1"))
    doc = valid_doc(kind, "r1").replace("meshRef: m1", "meshRef: m2")
    code, data = update(r, doc)
    assert code == 1, data
    assert any(t == "immutable" for _, t in error_pairs(data)), data
    assert ok(*r.run("describe", "r1")) == before


def test_recovery_snapshot_ref_change_immutable(mesh, snapshot, recovery):
    make_mesh(mesh, "m1")
    ok(*snapshot.create(snap_doc("s1")))
    ok(*snapshot.create(snap_doc("s2")))
    ok(*recovery.create(rec_doc("r1")))
    code, data = update(recovery, rec_doc("r1", snapshot_ref="s2"))
    assert code == 1, data
    assert any(t == "immutable" for _, t in error_pairs(data)), data
    assert ok(*recovery.run("describe", "r1"))["spec"]["snapshotRef"] == "s1"


@pytest.mark.parametrize("kind", KINDS)
def test_identical_update_accepted(kind, mesh, kinds):
    setup_for(kind, mesh, kinds["snapshot"])
    r = kinds[kind]
    created = ok(*r.create(valid_doc(kind, "r1")))
    code, data = update(r, valid_doc(kind, "r1"))
    assert code == 0, data
    assert ok(*r.run("describe", "r1")) == created


# --- dependency protection -----------------------------------------------------------


def test_snapshot_delete_blocked_by_recoveries(mesh, snapshot, recovery):
    make_mesh(mesh, "m1")
    ok(*snapshot.create(snap_doc("s1")))
    ok(*recovery.create(rec_doc("rec-a")))
    ok(*recovery.create(rec_doc("rec-b")))
    code, data = snapshot.run("delete", "s1")
    rejected(code, data, ("metadata.name", "conflict"))
    msg = find_error(data, "metadata.name", "conflict")["message"]
    assert "rec-a" in msg and "rec-b" in msg
    assert ok(*snapshot.run("describe", "s1"))["metadata"]["name"] == "s1"


def test_snapshot_delete_allowed_after_recoveries_removed(mesh, snapshot, recovery):
    make_mesh(mesh, "m1")
    ok(*snapshot.create(snap_doc("s1")))
    ok(*recovery.create(rec_doc("rec-a")))
    assert snapshot.run("delete", "s1")[0] == 1
    ok(*recovery.run("delete", "rec-a"))
    ok(*snapshot.run("delete", "s1"))
    code, data = snapshot.run("describe", "s1")
    rejected(code, data, ("metadata.name", "not_found"))


def test_snapshot_delete_unaffected_by_other_snapshot_recoveries(mesh, snapshot, recovery):
    make_mesh(mesh, "m1")
    ok(*snapshot.create(snap_doc("s1")))
    ok(*snapshot.create(snap_doc("s2")))
    ok(*recovery.create(rec_doc("rec-a", snapshot_ref="s2")))
    ok(*snapshot.run("delete", "s1"))
    code, data = snapshot.run("delete", "s2")
    rejected(code, data, ("metadata.name", "conflict"))
    assert "rec-a" in find_error(data, "metadata.name", "conflict")["message"]
