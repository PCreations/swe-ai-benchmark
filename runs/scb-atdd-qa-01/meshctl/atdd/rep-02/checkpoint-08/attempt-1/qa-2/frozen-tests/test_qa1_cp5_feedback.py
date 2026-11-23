"""QA round 1 feedback for checkpoint 5 (one-shot operations).

QA scenarios "task fail empty reason", "task fail prefix" and "task partial
failure" show that the `<index>` in `status.detail = "command <index> failed:
<reason>"` is zero-based: the first inline line is command 0. The delivered
code reported a one-based index ("command 1 failed: ...").
"""
from test_cp5_oneshot import fail, kcreate, make_mesh, ok, run_kind, task_yaml


def run_task(mesh, inline, name="t1"):
    make_mesh(mesh, "m1")
    ok(kcreate(mesh, "task", task_yaml(name, inline=inline)))
    data = ok(run_kind(mesh, "task", "run", name))
    assert data["status"]["state"] == "Failed", data
    return data


def test_task_fail_prefix_first_line_is_command_0(mesh):
    data = run_task(mesh, "FAIL: disk full")
    assert data["status"]["detail"] == "command 0 failed: disk full"
    _, desc = run_kind(mesh, "task", "describe", "t1")
    assert desc["status"]["detail"] == "command 0 failed: disk full"


def test_task_fail_empty_reason_first_line(mesh):
    data = run_task(mesh, "FAIL:")
    assert data["status"]["detail"].startswith("command 0 failed")


def test_task_partial_failure_first_line_stops_execution(mesh):
    data = run_task(mesh, "FAIL: disk full\necho after\nFAIL: later")
    assert data["status"]["detail"] == "command 0 failed: disk full"
    # cannot be re-run after failure
    rerun = fail(run_kind(mesh, "task", "run", "t1"))
    assert rerun["errors"][0]["field"] == "status.state"


def test_task_failure_index_zero_based_later_line(mesh):
    data = run_task(mesh, "echo a\necho b\nFAIL: disk full\necho d")
    assert data["status"]["detail"] == "command 2 failed: disk full"
