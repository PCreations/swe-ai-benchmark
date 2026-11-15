"""ATDD enforcement: agent-test execution, RED/GREEN evidence, allowlist, anti-weakening.

Agent-written tests are UNTRUSTED code. The harness runs them:

* on a throw-away COPY of the workspace (test side effects never reach the
  agent state or the submitted snapshot);
* with a harness-built virtualenv (pinned pytest + the workspace's
  ``requirements.txt``, wheels only, so no build script runs on the host);
* inside an OS sandbox (``bwrap`` on Linux, ``sandbox-exec`` on macOS):
  no network except loopback, protected paths masked, everything read-only
  except the copy. ``none`` exists for development and tests only.

Failure kinds (from pytest's JUnit XML, ``--continue-on-collection-errors``):
``behavioral`` (assertions and any runtime error of the behaviour under test),
``structural`` (ImportError / SyntaxError / NameError ...), ``setup``
(fixture errors), ``collection`` (file could not be collected), ``timeout``
(stopped by the harness per-test time limit; counts as behavioral for RED).

Time limits (protocol 0.3.0): a harness pytest plugin stops any single test after
``per_test_timeout_seconds`` (the test fails and the suite continues) and logs which
test is running, so a whole-suite timeout can name the test that was running.
"""

from __future__ import annotations

import ast
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import warnings
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path

from scb_atdd import cancel
from scb_atdd.workspace import iter_files

ACCEPTANCE_DIR = "tests/acceptance"
# Paths whose changes are never attributed to the agent's TEST phase (tool noise).
TEST_PHASE_IGNORE = frozenset({
    "*.pyc", "__pycache__/*", "venv/*", ".venv/*", ".pytest_cache/*", ".ruff_cache/*", ".mypy_cache/*",
    ".claude/*",
})
STRUCTURAL_EXCEPTIONS = frozenset({"ImportError", "ModuleNotFoundError", "SyntaxError", "IndentationError",
                                   "TabError", "NameError"})
MESSAGE_LIMIT = 300
TIMEOUT_MARK = "[harness per-test time limit]"
HARNESS_PLUGIN = "scb_harness_plugin"
# Loaded with `-p` from a directory outside the workspace copy. SIGALRM-based, main thread
# only (POSIX). Setup+call share one deadline; teardown gets its own.
HARNESS_PLUGIN_SOURCE = f'''"""scb-atdd harness plugin: per-test time limit and progress log."""
import os
import signal
import time

import pytest

LIMIT = float(os.environ.get("SCB_TEST_TIME_LIMIT") or 0)
PROGRESS = os.environ.get("SCB_PROGRESS_FILE")
MARK = {TIMEOUT_MARK!r}


def _log(line):
    if PROGRESS:
        with open(PROGRESS, "a", encoding="utf-8") as fh:
            fh.write(line + "\\n")


def _expired(signum, frame):
    pytest.fail(f"{{MARK}} the test was stopped after {{LIMIT:g}} seconds", pytrace=False)


def _arm(seconds):
    if LIMIT > 0:
        signal.signal(signal.SIGALRM, _expired)
        signal.setitimer(signal.ITIMER_REAL, max(seconds, 0.001))


def _disarm():
    if LIMIT > 0:
        signal.setitimer(signal.ITIMER_REAL, 0)


def pytest_runtest_logstart(nodeid, location):
    _log("start " + nodeid)


def pytest_runtest_logfinish(nodeid, location):
    _log("end " + nodeid)


def pytest_runtest_logreport(report):
    if report.failed and MARK in str(report.longrepr):
        _log("timeout " + report.nodeid)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_setup(item):
    item._scb_deadline = time.monotonic() + LIMIT
    _arm(LIMIT)
    try:
        return (yield)
    finally:
        _disarm()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item):
    _arm(getattr(item, "_scb_deadline", time.monotonic() + LIMIT) - time.monotonic())
    try:
        return (yield)
    finally:
        _disarm()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item, nextitem):
    _arm(LIMIT)
    try:
        return (yield)
    finally:
        _disarm()
'''

# RED statuses (plan §5.2 / §8.1)
RED_BEHAVIORAL = "red_behavioral"
ALREADY_SATISFIED = "already_satisfied"
SETUP_ERROR = "setup_error"
COLLECTION_ERROR = "collection_error"
NO_NEW_TEST = "no_new_test"
RED_TIMEOUT = "timeout"
RED_RUNNER_ERROR = "runner_error"
# GREEN statuses (plan §8.1)
GREEN = "green"
RED_REMAINING = "red_remaining"
GREEN_INFRA_ERROR = "infra_error"
GREEN_TIMEOUT = "timeout"
GREEN_NO_TESTS = "no_tests"


# ============================================================ test results

@dataclass
class TestOutcome:
    id: str
    outcome: str  # passed | failed | error | skipped | xfailed
    kind: str | None  # behavioral | structural | setup | collection | None
    message: str = ""


@dataclass
class SuiteRun:
    status: str  # ran | timeout | runner_error
    exit_code: int | None
    duration_seconds: float
    tests: list[TestOutcome] = field(default_factory=list)
    detail: str | None = None
    deps_installed: bool | None = None
    isolation: str = "none"
    # From the harness progress log (pytest node ids); filled for every run.
    running_when_stopped: str | None = None  # whole-suite timeout: the test that was running
    finished_tests: int | None = None
    timed_out_tests: list[str] = field(default_factory=list)  # stopped by the per-test limit
    suite_limit_seconds: float | None = None
    test_limit_seconds: float | None = None

    def by_id(self) -> dict[str, TestOutcome]:
        return {t.id: t for t in self.tests}

    def to_dict(self) -> dict:
        return asdict(self)


def _exception_type(message: str) -> str | None:
    m = re.match(r"^([A-Za-z_][\w.]*)(?::|$)", message.strip())
    return m.group(1).rsplit(".", 1)[-1] if m else None


def classify_failure(message: str) -> str:
    msg = message.strip()
    if msg.startswith("assert ") or msg.startswith("Failed:"):
        return "behavioral"
    return "structural" if _exception_type(msg) in STRUCTURAL_EXCEPTIONS else "behavioral"


def parse_junit(path: Path) -> list[TestOutcome]:
    out = []
    for tc in ET.parse(path).iter("testcase"):
        cls, name = tc.get("classname") or "", tc.get("name") or ""
        tid = f"{cls}::{name}" if cls else name
        child = next(iter(tc), None)
        msg = ((child.get("message") if child is not None else "") or "")[:MESSAGE_LIMIT]
        if child is None or child.tag in ("system-out", "system-err", "properties"):
            out.append(TestOutcome(tid, "passed", None))
        elif child.tag in ("failure", "error") and TIMEOUT_MARK in msg:
            out.append(TestOutcome(tid, "failed" if child.tag == "failure" else "error", "timeout", msg))
        elif child.tag == "failure":
            out.append(TestOutcome(tid, "failed", classify_failure(msg), msg))
        elif child.tag == "error":
            kind = "collection" if "collection failure" in msg else "setup"
            out.append(TestOutcome(tid, "error", kind, msg))
        elif child.tag == "skipped":
            out.append(TestOutcome(tid, "xfailed" if child.get("type") == "pytest.xfail" else "skipped", None, msg))
        else:
            out.append(TestOutcome(tid, "error", "setup", msg))
    return out


# ============================================================ sandboxed runner

def _hide_args(paths: Iterable[Path], empty_file: Path) -> list[str]:
    args = []
    for p in paths:
        if p.is_dir():
            args += ["--tmpfs", str(p)]
        elif p.exists():
            args += ["--ro-bind", str(empty_file), str(p)]
    return args


def bwrap_argv(argv: Sequence[str], *, root: Path, cwd: Path, hide: Iterable[Path], env: Mapping[str, str]) -> list[str]:
    """Read-only host, masked protected paths, writable ``root`` only, no network but loopback."""
    empty = root / ".empty"
    empty.write_text("")
    out = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp"]
    out += _hide_args(hide, empty)
    out += ["--bind", str(root), str(root), "--chdir", str(cwd), "--unshare-net", "--unshare-pid",
            "--die-with-parent", "--new-session", "--clearenv"]
    for k, v in env.items():
        out += ["--setenv", k, v]
    return out + ["--", *argv]


def sandbox_exec_profile(*, root: Path, hide: Iterable[Path]) -> str:
    """macOS Seatbelt profile. Seatbelt matches RESOLVED paths (/var -> /private/var), so every
    path is resolved. Writes are confined to the run's own temporary root (+ /dev)."""
    q = lambda p: '"' + str(p.resolve()).replace('"', '\\"') + '"'  # noqa: E731
    deny = " ".join(f"(subpath {q(p)})" if p.is_dir() else f"(literal {q(p)})" for p in hide if p.exists())
    lines = ["(version 1)", "(allow default)", "(deny network-outbound)",
             '(allow network-outbound (remote ip "localhost:*"))', "(deny file-write*)",
             f'(allow file-write* (subpath {q(root)}) (subpath "/dev"))']
    if deny:
        lines.append(f"(deny file-read* {deny})")
    return "\n".join(lines) + "\n"


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    proc.wait()


class AcceptanceRunner:
    def __init__(self, *, isolation: str, hide_paths: Sequence[Path], python_version: str = "3.12",
                 pytest_requirement: str = "pytest==8.3.5", timeout_seconds: float = 600.0,
                 per_test_timeout_seconds: float = 60.0,
                 parent_env: Mapping[str, str] | None = None, python: Path | None = None) -> None:
        if isolation == "auto":
            isolation = "bwrap" if sys.platform.startswith("linux") else "sandbox-exec" if sys.platform == "darwin" else "none"
        if isolation not in ("bwrap", "sandbox-exec", "none"):
            raise ValueError(f"unknown isolation {isolation!r}")
        self.isolation = isolation
        self.hide_paths = tuple(hide_paths)
        self.python_version = python_version
        self.pytest_requirement = pytest_requirement
        self.timeout = timeout_seconds
        self.per_test_timeout = per_test_timeout_seconds
        self.parent_env = dict(os.environ if parent_env is None else parent_env)
        self.python = python  # tests/dev only: reuse an interpreter that already has pytest

    def _tool_env(self) -> dict[str, str]:
        from scb_atdd.official_eval import evaluator_env  # credential-free env
        env = evaluator_env(self.parent_env, Path("."))
        env.pop("SCBENCH_PROBLEMS_PATH", None)
        return env

    def _build_venv(self, root: Path, ws: Path) -> tuple[Path | None, bool | None, str | None]:
        venv = root / "venv"
        env = self._tool_env()
        steps = [["uv", "venv", "--quiet", "--python", self.python_version, str(venv)]]
        base = ["uv", "pip", "install", "--quiet", "--only-binary", ":all:", "--python", str(venv / "bin" / "python")]
        for argv in steps:
            r = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=600, check=False)
            if r.returncode != 0:
                return None, None, f"venv creation failed: {r.stderr[-300:]}"
        req = ws / "requirements.txt"
        if req.is_file():
            r = subprocess.run([*base, self.pytest_requirement, "-r", str(req)], env=env, capture_output=True,
                               text=True, timeout=600, check=False)
            if r.returncode == 0:
                return venv / "bin" / "python", True, None
        r = subprocess.run([*base, self.pytest_requirement], env=env, capture_output=True, text=True,
                           timeout=600, check=False)
        if r.returncode != 0:
            return None, None, f"pytest install failed: {r.stderr[-300:]}"
        return venv / "bin" / "python", (False if req.is_file() else None), None

    def _wrap(self, argv: list[str], *, root: Path, cwd: Path, env: dict[str, str]) -> tuple[list[str], dict]:
        if self.isolation == "bwrap":
            return bwrap_argv(argv, root=root, cwd=cwd, hide=self.hide_paths, env=env), {}
        if self.isolation == "sandbox-exec":
            profile = root / "profile.sb"
            profile.write_text(sandbox_exec_profile(root=root, hide=self.hide_paths))
            return ["sandbox-exec", "-f", str(profile), *argv], env
        return argv, env

    def run(self, workspace: Path, out_dir: Path, acceptance_dir: str = ACCEPTANCE_DIR) -> SuiteRun:
        out_dir.mkdir(parents=True, exist_ok=True)
        t0 = time.monotonic()
        root = Path(tempfile.mkdtemp(prefix="scb-acceptance-"))
        try:
            ws = root / "ws"
            for rel, src in iter_files(workspace, TEST_PHASE_IGNORE):
                if src.is_symlink():
                    continue
                (ws / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, ws / rel)
            ws.mkdir(exist_ok=True)
            if not (ws / acceptance_dir).is_dir():
                return SuiteRun("ran", 5, time.monotonic() - t0, [], "no acceptance test directory",
                                isolation=self.isolation)
            if self.python is not None:
                python, deps = self.python, None
            else:
                python, deps, err = self._build_venv(root, ws)
                if python is None:
                    return SuiteRun("runner_error", None, time.monotonic() - t0, [], err, isolation=self.isolation)
            junit = root / "junit.xml"
            plugin_dir = root / "harness"
            plugin_dir.mkdir()
            (plugin_dir / f"{HARNESS_PLUGIN}.py").write_text(HARNESS_PLUGIN_SOURCE)
            progress = root / "progress.log"
            argv = [str(python), "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", HARNESS_PLUGIN,
                    "--continue-on-collection-errors", f"--junitxml={junit}", "-o", "junit_family=xunit2",
                    f"--rootdir={ws}", acceptance_dir]
            home = root / "home"
            home.mkdir()
            env = {"PATH": f"{Path(python).parent}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
                   "HOME": str(home), "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
                   "TMPDIR": str(root / "tmp"), "PYTHONPATH": str(plugin_dir),
                   "SCB_TEST_TIME_LIMIT": f"{self.per_test_timeout:g}", "SCB_PROGRESS_FILE": str(progress)}
            (root / "tmp").mkdir()
            argv, env = self._wrap(argv, root=root, cwd=ws, env=env)
            log = root / "pytest.log"
            limits = {"suite_limit_seconds": self.timeout, "test_limit_seconds": self.per_test_timeout}

            def done(status, code, tests, detail):
                running, finished, timed_out = read_progress(progress)
                return SuiteRun(status, code, time.monotonic() - t0, tests, detail, deps, self.isolation,
                                running if status == "timeout" else None, finished, timed_out, **limits)

            with log.open("wb") as fh:
                try:
                    proc = subprocess.Popen(argv, cwd=ws, env=env or None, stdout=fh, stderr=subprocess.STDOUT,
                                            stdin=subprocess.DEVNULL, start_new_session=True)
                except OSError as exc:
                    return SuiteRun("runner_error", None, time.monotonic() - t0, [], str(exc), isolation=self.isolation)
                try:
                    finished_in_time = cancel.wait(proc, self.timeout)
                except BaseException:
                    _kill_group(proc)
                    raise
                if not finished_in_time:
                    _kill_group(proc)
                    shutil.copy2(log, out_dir / "pytest.log")
                    return done("timeout", None, [], f"exceeded {self.timeout:g}s")
                _kill_group(proc)  # leftovers of the tests (pytest itself has exited)
            shutil.copy2(log, out_dir / "pytest.log")
            if progress.exists():
                shutil.copy2(progress, out_dir / "progress.log")
            if not junit.exists():
                tail = log.read_text(errors="replace")[-500:]
                if proc.returncode in (4, 5):  # usage error / nothing collected
                    return done("ran", proc.returncode, [], tail)
                return done("runner_error", proc.returncode, [], tail)
            shutil.copy2(junit, out_dir / "junit.xml")
            return done("ran", proc.returncode, parse_junit(junit), None)
        finally:
            shutil.rmtree(root, ignore_errors=True)


def read_progress(path: Path) -> tuple[str | None, int | None, list[str]]:
    """(test running at the end, finished test count, tests stopped by the per-test limit)."""
    if not path.exists():
        return None, None, []
    running, finished, timed_out = None, 0, []
    for line in path.read_text(errors="replace").splitlines():
        kind, _, nodeid = line.partition(" ")
        if kind == "start":
            running = nodeid
        elif kind == "end":
            finished += 1
            running = None
        elif kind == "timeout" and nodeid not in timed_out:
            timed_out.append(nodeid)
    return running, finished, timed_out


# ============================================================ sandbox self-test (no model)

_SELF_TEST = """\
import socket
from pathlib import Path

import pytest

SECRET = Path({secret!r})
OUTSIDE = Path({outside!r})


def test_protected_file_is_unreadable():
    with pytest.raises(OSError):
        SECRET.read_text()


def test_cannot_write_outside_the_run():
    with pytest.raises(OSError):
        OUTSIDE.write_text("escaped")


def test_outbound_network_is_blocked():
    with pytest.raises(OSError):
        socket.create_connection(("1.1.1.1", 80), timeout=3)


def test_loopback_still_works():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    socket.create_connection(server.getsockname(), timeout=3).close()
"""


def sandbox_self_test(isolation: str, *, python: Path | None = None, base: Path | None = None) -> dict:
    """Run a tiny pytest suite through the PRODUCTION runner path; it passes only if the sandbox
    masks a protected file, blocks writes outside the run and outbound network, and keeps loopback."""
    base = base or Path.home()
    tag = os.urandom(4).hex()
    secret_dir, write_dir = base / f".scb-atdd-selftest-{tag}", base / f".scb-atdd-selftest-{tag}-w"
    work = Path(tempfile.mkdtemp(prefix="scb-selftest-"))
    try:
        secret_dir.mkdir()
        write_dir.mkdir()
        secret = secret_dir / "secret.txt"
        secret.write_text("CANARY-" + tag)
        tests = work / "ws" / ACCEPTANCE_DIR
        tests.mkdir(parents=True)
        (tests / "test_sandbox_probe.py").write_text(
            _SELF_TEST.format(secret=str(secret), outside=str(write_dir / "escaped.txt")))
        runner = AcceptanceRunner(isolation=isolation, hide_paths=(secret_dir,), timeout_seconds=60,
                                  python=python or Path(sys.executable))
        run = runner.run(work / "ws", work / "out")
        outcomes = {t.id.rsplit("::", 1)[-1]: t.outcome for t in run.tests}
        failed = sorted(k for k, v in outcomes.items() if v != "passed")
        escaped = (write_dir / "escaped.txt").exists()
        ok = run.status == "ran" and len(outcomes) == 4 and not failed and not escaped
        return {"ok": ok, "isolation": runner.isolation, "status": run.status, "failed": failed,
                "escaped_write": escaped, "detail": run.detail}
    finally:
        shutil.rmtree(work, ignore_errors=True)
        shutil.rmtree(secret_dir, ignore_errors=True)
        shutil.rmtree(write_dir, ignore_errors=True)


# ============================================================ RED / GREEN

def red_verdict(run: SuiteRun, previous_ids: Iterable[str]) -> dict:
    """Classify the new tests (not present in the previous GREEN suite) against pre-change code."""
    prev = set(previous_ids)
    new = [t for t in run.tests if t.id not in prev]
    existing = [t for t in run.tests if t.id in prev]
    counts = lambda ts, pred: sum(1 for t in ts if pred(t))  # noqa: E731
    # A test stopped by the per-test limit failed because of the code's behaviour (e.g. the old
    # program waits for input the new feature would consume): behavioral for RED.
    behavioral = counts(new, lambda t: (t.outcome == "failed" and t.kind == "behavioral") or t.kind == "timeout")
    passed = counts(new, lambda t: t.outcome == "passed")
    collection = counts(new, lambda t: t.kind == "collection")
    structural = counts(new, lambda t: t.kind in ("structural", "setup"))
    runnable = [t for t in new if t.outcome not in ("skipped", "xfailed") and t.kind != "collection"]
    if run.status == "timeout":
        status = RED_TIMEOUT
    elif run.status == "runner_error":
        status = RED_RUNNER_ERROR
    elif not new:
        status = NO_NEW_TEST
    elif behavioral:
        status = RED_BEHAVIORAL
    elif runnable and passed == len(runnable):
        status = ALREADY_SATISFIED
    elif structural:
        status = SETUP_ERROR
    elif collection:
        status = COLLECTION_ERROR
    else:
        status = NO_NEW_TEST  # only skipped/xfailed new tests
    return {
        "red_status": status,
        "red_valid": status in (RED_BEHAVIORAL, ALREADY_SATISFIED),
        "new_tests": len(new), "new_failed_behavioral": behavioral, "new_passed": passed,
        "new_structural_or_setup": structural, "new_collection_errors": collection,
        "new_skipped": counts(new, lambda t: t.outcome == "skipped"),
        "new_xfailed": counts(new, lambda t: t.outcome == "xfailed"),
        "new_timed_out": counts(new, lambda t: t.kind == "timeout"),
        "existing_tests": len(existing), "existing_passed": counts(existing, lambda t: t.outcome == "passed"),
        "new_test_ids": sorted(t.id for t in new),
    }


def green_verdict(run: SuiteRun) -> dict:
    tests = run.tests
    failed = [t for t in tests if t.outcome in ("failed", "error")]
    passed = [t for t in tests if t.outcome == "passed"]
    if run.status == "timeout":
        status = GREEN_TIMEOUT
    elif run.status == "runner_error":
        status = GREEN_INFRA_ERROR
    elif not tests:
        status = GREEN_NO_TESTS
    elif failed:
        status = RED_REMAINING  # incl. import/collection errors: the agent's suite is not green
    else:
        status = GREEN if passed else GREEN_NO_TESTS
    return {
        "green_status": status, "tests": len(tests), "passed": len(passed), "failed": len(failed),
        "skipped": sum(1 for t in tests if t.outcome == "skipped"),
        "xfailed": sum(1 for t in tests if t.outcome == "xfailed"),
        "passing_ids": sorted(t.id for t in passed),
        "all_ids": sorted(t.id for t in tests),
    }


def red_summary(verdict: dict, run: SuiteRun, max_lines: int = 40) -> str:
    """Harness-generated text handed to the IMPLEMENT phase. Agent-test results only."""
    lines = [
        f"Harness RED check against the code before this checkpoint's implementation: {verdict['red_status']}.",
        f"New acceptance tests: {verdict['new_tests']} ({verdict['new_failed_behavioral']} failed for a "
        f"behavioral reason, {verdict['new_passed']} passed, {verdict['new_structural_or_setup']} import/setup "
        f"errors, {verdict['new_collection_errors']} collection errors, {verdict['new_skipped']} skipped, "
        f"{verdict['new_xfailed']} xfailed).",
        f"Acceptance tests from earlier checkpoints: {verdict['existing_tests']} "
        f"({verdict['existing_passed']} passed).",
    ]
    lines += time_limit_lines(run)
    new = set(verdict["new_test_ids"])
    detail = [t for t in run.tests if t.id in new]
    for t in detail[: max_lines - len(lines)]:
        msg = f": {t.message.splitlines()[0][:160]}" if t.message else ""
        kind = f" ({t.kind})" if t.kind else ""
        lines.append(f"- {t.id} — {t.outcome}{kind}{msg}")
    if len(detail) > max_lines - 3:
        lines.append(f"- ... {len(detail) - (max_lines - 3)} more")
    return "\n".join(lines)


# ============================================================ TEST-phase allowlist

def _venv_dirs(root: Path) -> set[str]:
    """Relative dirs of Python virtualenvs of any name (they contain pyvenv.cfg): tooling, not code."""
    out = set()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        rel = Path(dirpath).relative_to(root).as_posix()
        if "pyvenv.cfg" in filenames and rel != ".":
            out.add(rel)
            dirnames[:] = []  # do not descend into a venv
    return out


def tree_files(root: Path) -> dict[str, Path]:
    """Files (and symlinks) the TEST-phase allowlist and the production fingerprint look at."""
    venvs = _venv_dirs(root)
    return {rel: p for rel, p in iter_files(root, TEST_PHASE_IGNORE)
            if not any(rel == v or rel.startswith(v + "/") for v in venvs)}


def production_files(root: Path, acceptance_dir: str = ACCEPTANCE_DIR) -> dict[str, str]:
    """Per-file fingerprint of production code: everything outside the acceptance dir and tooling."""
    out = {}
    for rel, p in tree_files(root).items():
        if is_allowed_in_test_phase(rel, acceptance_dir):
            continue
        out[rel] = ("symlink:" + os.readlink(p)) if p.is_symlink() else hashlib_file(p)
    return out


def hashlib_file(p: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def is_allowed_in_test_phase(rel: str, acceptance_dir: str = ACCEPTANCE_DIR) -> bool:
    return rel.startswith(acceptance_dir.rstrip("/") + "/")


def _copy_entry(src: Path, dst: Path) -> None:
    """Copy a file or a symlink (as a symlink), replacing whatever is at ``dst`` (file, link or dir)."""
    if dst.is_symlink() or dst.is_file():
        dst.unlink()
    elif dst.is_dir():
        shutil.rmtree(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_symlink():
        os.symlink(os.readlink(src), dst)
    else:
        shutil.copy2(src, dst)


def freeze(workspace: Path, dest: Path) -> None:
    """Exact copy of every non-noise file and symlink (used to revert disallowed TEST-phase edits)."""
    if dest.exists():
        shutil.rmtree(dest)
    for rel, src in tree_files(workspace).items():
        _copy_entry(src, dest / rel)
    dest.mkdir(parents=True, exist_ok=True)


def _same(a: Path, b: Path) -> bool:
    if a.is_symlink() or b.is_symlink():
        return a.is_symlink() and b.is_symlink() and os.readlink(a) == os.readlink(b)
    return a.stat().st_size == b.stat().st_size and a.read_bytes() == b.read_bytes()


def _remove(path: Path, workspace: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)
    parent = path.parent  # drop directories the TEST phase created and that are now empty
    while parent != workspace and parent.is_dir() and not any(parent.iterdir()):
        parent.rmdir()
        parent = parent.parent


def enforce_test_phase_allowlist(workspace: Path, frozen: Path, acceptance_dir: str = ACCEPTANCE_DIR) -> dict:
    """Revert every change outside the acceptance directory (files AND symlinks). Returns what was reverted.

    Virtualenvs (any directory with a pyvenv.cfg) are tooling: never reverted, never a violation.
    """
    before = tree_files(frozen)
    after = tree_files(workspace)
    added, modified, deleted = [], [], []
    for rel in sorted(set(before) | set(after)):
        if is_allowed_in_test_phase(rel, acceptance_dir):
            continue
        if rel not in before:
            added.append(rel)
            _remove(workspace / rel, workspace)
        elif rel not in after:
            deleted.append(rel)
            _copy_entry(before[rel], workspace / rel)
        elif not _same(before[rel], after[rel]):
            modified.append(rel)
            _copy_entry(before[rel], workspace / rel)
    acc_changes = sorted(
        r for r in set(before) | set(after)
        if is_allowed_in_test_phase(r, acceptance_dir)
        and (r not in before or r not in after or not _same(before[r], after[r]))
    )
    return {"reverted_added": added, "reverted_modified": modified, "reverted_deleted": deleted,
            "changed_production": bool(added or modified or deleted), "acceptance_changes": acc_changes}


def production_mismatch(before: dict[str, str], after: dict[str, str], limit: int = 20) -> list[str]:
    """Paths whose production fingerprint differs (diagnostic for the post-revert check)."""
    diff = [f"{'+' if r not in before else '-' if r not in after else '~'} {r}"
            for r in sorted(set(before) | set(after)) if before.get(r) != after.get(r)]
    return diff[:limit] + ([f"... {len(diff) - limit} more"] if len(diff) > limit else [])


# ============================================================ anti-weakening

@dataclass
class TestInfo:
    file: str
    asserts: int
    skip: bool
    xfail: bool
    trivial: bool


def _is_pytest_attr(node: ast.AST, names: set[str]) -> bool:
    if isinstance(node, ast.Call):
        node = node.func
    while isinstance(node, ast.Attribute):
        if node.attr in names:
            return True
        node = node.value
    return isinstance(node, ast.Name) and node.id in names


def _count_asserts(fn: ast.AST) -> tuple[int, int]:
    total = constant = 0
    for n in ast.walk(fn):
        if isinstance(n, ast.Assert):
            total += 1
            if isinstance(n.test, ast.Constant) and n.test.value:
                constant += 1
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and (
                n.func.attr.startswith("assert") or n.func.attr == "raises"):  # self.assert*, pytest.raises
            total += 1
    return total, constant


def _trivial_body(fn: ast.FunctionDef) -> bool:
    body = [s for s in fn.body if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))]
    return all(isinstance(s, ast.Pass) for s in body)


def analyze_tests(root: Path, acceptance_dir: str = ACCEPTANCE_DIR) -> dict[str, TestInfo]:
    """Static view of test functions: key ``<file>::<Class>::<func>``."""
    base = root / acceptance_dir
    out: dict[str, TestInfo] = {}
    if not base.is_dir():
        return out
    for f in sorted(base.rglob("*.py")):
        if not (f.name.startswith("test_") or f.name.endswith("_test.py")):
            continue
        rel = f.relative_to(root).as_posix()
        try:
            with warnings.catch_warnings():  # agent code may hold e.g. "\s" in a plain string: not ours to report
                warnings.simplefilter("ignore", SyntaxWarning)
                tree = ast.parse(f.read_text())
        except (SyntaxError, UnicodeDecodeError):
            out[f"{rel}::<unparseable>"] = TestInfo(rel, 0, False, False, True)
            continue
        module_skip = any(isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "pytestmark"
                                                            for t in n.targets)
                          and _is_pytest_attr(n.value, {"skip", "skipif"}) for n in tree.body)

        def visit(nodes, prefix, inherited_skip=False):
            for n in nodes:
                if isinstance(n, ast.ClassDef) and n.name.startswith("Test"):
                    cls_skip = any(_is_pytest_attr(d, {"skip", "skipif"}) for d in n.decorator_list)
                    visit(n.body, f"{prefix}{n.name}::", inherited_skip or cls_skip)
                elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test"):
                    asserts, constant = _count_asserts(n)
                    calls = [c for c in ast.walk(n) if isinstance(c, ast.Call)]
                    skip = (inherited_skip or module_skip
                            or any(_is_pytest_attr(d, {"skip", "skipif"}) for d in n.decorator_list)
                            or any(_is_pytest_attr(c, {"skip"}) and not _is_pytest_attr(c, {"mark"}) for c in calls))
                    xfail = (any(_is_pytest_attr(d, {"xfail"}) for d in n.decorator_list)
                             or any(_is_pytest_attr(c, {"xfail"}) for c in calls))
                    trivial = _trivial_body(n) or (asserts > 0 and asserts == constant)
                    out[f"{rel}::{prefix}{n.name}"] = TestInfo(rel, asserts, skip, xfail, trivial)

        visit(tree.body, "")
    return out


def weakening_flags(before: Mapping[str, TestInfo], after: Mapping[str, TestInfo]) -> list[dict]:
    """Changes to pre-existing tests that may weaken them. Flagged for review, not auto-rejected."""
    flags = []
    files_after = {i.file for i in after.values()}
    for tid, b in sorted(before.items()):
        a = after.get(tid)
        if a is None:
            reason = "deleted_file" if b.file not in files_after else "deleted_test"
            flags.append({"test": tid, "flag": reason})
            continue
        if a.asserts < b.asserts:
            flags.append({"test": tid, "flag": "fewer_assertions", "before": b.asserts, "after": a.asserts})
        if a.skip and not b.skip:
            flags.append({"test": tid, "flag": "added_skip"})
        if a.xfail and not b.xfail:
            flags.append({"test": tid, "flag": "added_xfail"})
        if a.trivial and not b.trivial:
            flags.append({"test": tid, "flag": "became_trivial"})
    return flags


def suite_stats(info: Mapping[str, TestInfo]) -> dict:
    return {"acceptance_test_functions": len(info), "assertion_count": sum(i.asserts for i in info.values()),
            "skipped_functions": sum(i.skip for i in info.values()),
            "xfail_functions": sum(i.xfail for i in info.values()),
            "trivial_functions": sum(i.trivial for i in info.values())}


# ============================================================ deterministic gate (protocol 0.2.0)

NONDETERMINISTIC = "nondeterministic"
GATE_GREEN, GATE_RED, GATE_TIMEOUT, GATE_INFRA = "green", "red", "timeout", "infra_error"


def determinism(runs: Sequence[SuiteRun]) -> dict:
    """Identical exit codes, statuses and per-test outcomes across repeated runs of the same code."""
    maps = [{t.id: t.outcome for t in r.tests} for r in runs]
    ids = set().union(*maps) if maps else set()
    flaky = sorted(i for i in ids if len({m.get(i) for m in maps}) > 1)
    same = len({r.exit_code for r in runs}) == 1 and len({r.status for r in runs}) == 1
    return {"deterministic": same and not flaky, "flaky_ids": flaky,
            "exit_codes": [r.exit_code for r in runs], "runs": len(runs)}


def gate_verdict(runs: Sequence[SuiteRun]) -> dict:
    """GREEN iff every run of the acceptance command exits 0 AND all runs agree. Nothing else."""
    det = determinism(runs)
    if any(r.status == "runner_error" for r in runs):
        gate = GATE_INFRA
    elif any(r.status == "timeout" for r in runs):
        gate = GATE_TIMEOUT
    elif not det["deterministic"]:
        gate = NONDETERMINISTIC
    elif all(r.exit_code == 0 for r in runs):
        gate = GATE_GREEN
    else:
        gate = GATE_RED
    return {"gate": gate, "green": gate == GATE_GREEN, **det, "stats": green_verdict(runs[0])}


def time_limit_lines(run: SuiteRun, max_ids: int = 10) -> list[str]:
    """What the harness time limits did in this run: names the stopped tests and the limits."""
    lines = []
    limits = (f" (limits: {run.test_limit_seconds:g} s per test, {run.suite_limit_seconds:g} s for the whole suite)"
              if run.test_limit_seconds and run.suite_limit_seconds else "")
    if run.status == "timeout":
        where = (f"while `{run.running_when_stopped}` was running" if run.running_when_stopped
                 else "before any test started (collection or a fixture hangs?)" if not run.finished_tests
                 else "between tests")
        lines.append(f"The harness stopped the whole suite after {run.suite_limit_seconds or 0:g} s {where}; "
                     f"{run.finished_tests or 0} tests had finished{limits}.")
    if run.timed_out_tests:
        lines.append(f"Tests stopped by the per-test time limit ({len(run.timed_out_tests)}), usually because they "
                     f"wait for input or output that never comes{limits}:")
        lines += [f"- {i}" for i in run.timed_out_tests[:max_ids]]
        if len(run.timed_out_tests) > max_ids:
            lines.append(f"- ... {len(run.timed_out_tests) - max_ids} more")
    return lines


def representative_run(runs: Sequence[SuiteRun]) -> SuiteRun:
    """The run the repair report describes: the first one that did not complete, else the first."""
    return next((r for r in runs if r.status != "ran"), runs[0])


def gate_report(gate: dict, run: SuiteRun, *, command: str, max_lines: int = 40) -> str:
    """Bounded, deterministic text for the repair prompt. Agent-test results only."""
    codes = ", ".join(str(c) for c in gate["exit_codes"])
    lines = [f"`{command}` exit codes over {gate['runs']} harness runs: {codes} -> {gate['gate'].upper()}."]
    if gate["gate"] == NONDETERMINISTIC:
        lines.append("These tests gave different results across identical runs (they must be deterministic):")
        lines += [f"- {i}" for i in gate["flaky_ids"][: max_lines // 2]]
    lines += time_limit_lines(run)
    failing = [t for t in run.tests if t.outcome in ("failed", "error")]
    if failing:
        lines.append(f"Failing tests ({len(failing)}):")
        for t in failing[: max_lines - len(lines)]:
            msg = f": {t.message.splitlines()[0][:200]}" if t.message else ""
            lines.append(f"- {t.id} — {t.outcome}{f' ({t.kind})' if t.kind else ''}{msg}")
        if len(failing) > max_lines - len(lines):
            lines.append(f"- ... {len(failing) - (max_lines - len(lines))} more")
    elif run.status == "ran" and run.exit_code not in (0, None) and not run.tests:
        lines.append(f"pytest exited with code {run.exit_code} without running any test (nothing collected?).")
    return "\n".join(lines)


def red_determinism(verdict: dict, runs: Sequence[SuiteRun]) -> dict:
    """RED evidence must be reproducible: a new test whose outcome changes between runs voids it."""
    det = determinism(runs)
    flaky_new = sorted(set(det["flaky_ids"]) & set(verdict["new_test_ids"]))
    out = {**verdict, "red_runs": det["runs"], "flaky_new_tests": flaky_new, "red_deterministic": not flaky_new}
    if flaky_new:
        out["red_status"], out["red_valid"] = NONDETERMINISTIC, False
    return out
