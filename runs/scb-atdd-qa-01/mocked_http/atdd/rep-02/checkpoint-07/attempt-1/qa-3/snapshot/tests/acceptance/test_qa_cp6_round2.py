"""Acceptance tests for QA round 2 findings on checkpoint 6.

"restart preserves fs and sets after delete all" still answered 404. The
round-1 fix stores persisted API mocks / template sets in a file in the
process *working directory*, scoped by the filesystem mock content. A restart
of the same deployment (same templates directory, same filesystem mocks)
that is launched from another working directory (a launcher or test harness
that changes directory between starts) therefore loses its template sets.
Persisted mocks must survive a process restart regardless of the working
directory the process is started from.

The regressions reported for checkpoints 1-3 in the same QA run (helper
functions answering 500, HTTP log fields, send_http without body) are the
same leakage/persistence family already covered by test_qa_cp5_round2.py,
test_qa_cp5_round3.py and test_qa_cp6_round1.py; no additional scenario that
reproduces them deterministically through the public interface was found.
"""
from test_qa_cp5_round1 import (
    Proc, _check_after_restart, _populate_and_delete_all, _write_templates,
)


def test_restart_from_other_working_directory_preserves_fs_and_sets_after_delete_all(tmp_path):
    tdir = tmp_path / "templates"
    _write_templates(tdir)
    cwd1 = tmp_path / "cwd1"
    cwd1.mkdir()
    p = Proc(cwd1, tdir, tmp_path / "run1.log", store=tmp_path / "store.json")
    try:
        _populate_and_delete_all(p)
    finally:
        p.stop()

    cwd2 = tmp_path / "cwd2"
    cwd2.mkdir()
    p = Proc(cwd2, tdir, tmp_path / "run2.log", store=tmp_path / "store.json")
    try:
        _check_after_restart(p)
    finally:
        p.stop()
