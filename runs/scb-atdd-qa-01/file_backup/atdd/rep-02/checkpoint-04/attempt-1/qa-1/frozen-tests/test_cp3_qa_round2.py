"""Acceptance tests reproducing QA round 2 failure for checkpoint 3.

QA scenario ``missing destination is rejected`` invoked the program as
``backup_scheduler.py --now 2025-01-15T01:00:00Z --schedule <file>`` -- i.e.
*without* ``--backup`` -- and expected a non-zero exit status.  The spec
states the ``destination`` field "is now required", independent of whether a
``--backup`` directory is given, so a schedule containing a job without a
``destination`` must be rejected in every invocation.  The ``--now`` used by
QA (01:00) is before the job's trigger, so the rejection must not depend on the
job being eligible either.

Consequence for older local tests: schedules from checkpoint 1/2 tests that
omitted ``destination`` contradicted this checkpoint's spec; they were updated
to declare ``destination: backup://`` (which, without ``--backup``, means "no
existing backups" and does not change their expected output).
"""
import subprocess
import sys

from conftest import SCRIPT, make_tree

SCHEDULE_NO_DEST = (
    "version: 1\n"
    "timezone: UTC\n"
    "jobs:\n"
    "  - id: no-dest\n"
    "    source: mount://\n"
    "    exclude: []\n"
    "    strategy:\n"
    "      kind: full\n"
    "    when:\n"
    "      kind: daily\n"
    '      at: "02:00"\n'
)

SCHEDULE_ONE_MISSING = (
    "version: 1\n"
    "timezone: UTC\n"
    "jobs:\n"
    "  - id: has-dest\n"
    "    source: mount://\n"
    "    destination: backup://\n"
    "    when:\n"
    "      kind: daily\n"
    '      at: "02:00"\n'
    "  - id: no-dest\n"
    "    source: mount://\n"
    "    when:\n"
    "      kind: daily\n"
    '      at: "02:00"\n'
)


def run(tmp_path, text, now, extra=()):
    sched = tmp_path / "schedule.yaml"
    sched.write_text(text)
    args = [sys.executable, str(SCRIPT), "--now", now, "--schedule", str(sched), *extra]
    return subprocess.run(args, capture_output=True, text=True, timeout=30,
                          cwd=str(tmp_path), stdin=subprocess.DEVNULL)


def test_missing_destination_rejected_without_backup_flag(tmp_path):
    make_tree(tmp_path / "files")
    proc = run(tmp_path, SCHEDULE_NO_DEST, "2025-01-15T01:00:00Z")
    assert proc.returncode != 0, proc.stdout


def test_missing_destination_rejected_without_backup_flag_with_mount(tmp_path):
    mount = make_tree(tmp_path / "files")
    proc = run(tmp_path, SCHEDULE_NO_DEST, "2025-01-15T01:00:00Z",
               ["--mount", str(mount)])
    assert proc.returncode != 0, proc.stdout


def test_missing_destination_rejected_when_job_eligible(tmp_path):
    mount = make_tree(tmp_path / "files")
    proc = run(tmp_path, SCHEDULE_NO_DEST, "2025-01-15T02:00:00Z",
               ["--mount", str(mount), "--duration", "0"])
    assert proc.returncode != 0, proc.stdout


def test_one_job_missing_destination_rejects_schedule(tmp_path):
    mount = make_tree(tmp_path / "files")
    proc = run(tmp_path, SCHEDULE_ONE_MISSING, "2025-01-15T01:00:00Z",
               ["--mount", str(mount)])
    assert proc.returncode != 0, proc.stdout
