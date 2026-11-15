"""Official SlopCodeBench correctness evaluation (trusted evaluator zone).

Runs the pinned upstream CLI out of process, from its own virtualenv:

    slop-code --quiet eval-snapshot <copy> -p <problem> -c <checkpoint> -e <env.yaml> -o <out> --json

with ``SCBENCH_PROBLEMS_PATH`` pointing at the pinned problem corpus. The
evaluator receives only the submitted snapshot and problem/checkpoint names:
no prompt, no arm, no ATDD parameter. No rubric/LLM-judge option is ever
passed. Results are written under ``runs/`` (protected) and are never copied
into an agent workspace.

Normalization reuses upstream's own formulas
(``metrics/checkpoint/extractors.py::get_evaluation_metrics``).
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path

from scb_atdd.auth import BASE_ENV_ALLOWLIST, BILLING_ENV_VARS, NESTED_SESSION_ENV_VARS
from scb_atdd.workspace import EVALUATION_TESTS_DIR

GROUPS = ("Core", "Functionality", "Regression", "Error")
EVAL_OK, EVAL_INFRA_ERROR = "evaluated", "eval_infra_error"


class EvaluationIntegrityError(RuntimeError):
    """The submission could subvert the official evaluation."""


@dataclass
class OfficialResult:
    status: str  # evaluated | eval_infra_error
    error_detail: str | None
    pass_counts: dict[str, int] | None
    total_counts: dict[str, int] | None
    strict_pass_rate: float | None
    isolated_pass_rate: float | None
    core_pass_rate: float | None
    official_strict_pass: bool | None
    official_isolated_pass: bool | None
    official_core_pass: bool | None
    regression_failures: int | None
    pytest_exit_code: int | None
    test_collection_hash: str | None
    evaluation_json_path: str | None

    def to_dict(self) -> dict:
        return asdict(self)


def normalize(evaluation: Mapping) -> OfficialResult:
    """Upstream formulas; a pass flag is true only when every applicable test passed."""
    total = {g: int((evaluation.get("total_counts") or {}).get(g, 0)) for g in GROUPS}
    passed = {g: int((evaluation.get("pass_counts") or {}).get(g, 0)) for g in GROUPS}
    infra = bool(evaluation.get("infrastructure_failure"))
    all_total = sum(total.values()) or int(evaluation.get("pytest_collected") or 0)
    all_passed = sum(passed.values())
    iso_total = all_total - total["Regression"]
    iso_passed = all_passed - passed["Regression"]
    rate = lambda p, t: (p / t) if t > 0 else 0.0  # noqa: E731 — upstream: 0.0 when no tests
    strict = rate(all_passed, all_total)
    isolated = rate(iso_passed, iso_total)
    core = rate(passed["Core"], total["Core"])
    return OfficialResult(
        status=EVAL_INFRA_ERROR if infra else EVAL_OK,
        error_detail="evaluator reported infrastructure_failure" if infra else None,
        pass_counts=passed, total_counts=total,
        strict_pass_rate=strict, isolated_pass_rate=isolated, core_pass_rate=core,
        official_strict_pass=None if infra else (all_total > 0 and all_passed == all_total),
        official_isolated_pass=None if infra else (iso_total > 0 and iso_passed == iso_total),
        official_core_pass=None if infra else (total["Core"] > 0 and passed["Core"] == total["Core"]),
        regression_failures=None if infra else total["Regression"] - passed["Regression"],
        pytest_exit_code=evaluation.get("pytest_exit_code"),
        test_collection_hash=evaluation.get("test_collection_hash"),
        evaluation_json_path=None,
    )


def _run_group(argv: list[str], *, cwd: Path, env: Mapping[str, str], timeout: float,
               grace: float = 30.0) -> subprocess.CompletedProcess:
    """Run the evaluator in its own process group. On timeout, SIGTERM the group first: the
    ``docker run`` client forwards it to the container (otherwise the container keeps running
    after the evaluator is gone), then SIGKILL whatever is left."""
    proc = subprocess.Popen(argv, cwd=cwd, env=dict(env), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            stdin=subprocess.DEVNULL, text=True, start_new_session=True)
    try:
        out, err = proc.communicate(timeout=timeout)
    except BaseException:
        for sig, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, 10.0)):
            try:
                os.killpg(proc.pid, sig)
            except (ProcessLookupError, PermissionError):
                break
            deadline = time.monotonic() + wait
            while proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.2)
        proc.communicate()
        raise
    return subprocess.CompletedProcess(argv, proc.returncode, out, err)


def _infra(detail: str) -> OfficialResult:
    return OfficialResult(EVAL_INFRA_ERROR, detail, None, None, None, None, None, None, None, None,
                          None, None, None, None)


def evaluator_env(parent: Mapping[str, str], problems_dir: Path) -> dict[str, str]:
    """No model credentials of any kind reach the evaluator (it must never call an LLM)."""
    keep = set(BASE_ENV_ALLOWLIST) | {"HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy",
                                      "no_proxy", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "UV_CACHE_DIR",
                                      "DOCKER_HOST", "UV_NATIVE_TLS", "UV_SYSTEM_CERTS"}
    env = {k: v for k, v in parent.items() if k in keep or k.startswith("LC_")}
    for banned in (*BILLING_ENV_VARS, *NESTED_SESSION_ENV_VARS, "OPENROUTER_API_KEY", "OPENAI_API_KEY"):
        env.pop(banned, None)
    env["SCBENCH_PROBLEMS_PATH"] = str(problems_dir)
    return env


class OfficialEvaluator:
    def __init__(self, runner_dir: Path, problems_dir: Path, environment_yaml: Path, *,
                 timeout_seconds: float = 1800.0, parent_env: Mapping[str, str] | None = None,
                 executable: Path | None = None,
                 timeout_for: Callable[[str, str], float] | None = None) -> None:
        """``timeout_seconds`` is a floor. ``timeout_for(problem, checkpoint)`` may raise it to what
        upstream itself allows: SlopCodeBench limits each hidden test (pytest-timeout), not the whole
        evaluation, so a slow but valid submission can legitimately need tests x per-test limit."""
        self.runner_dir = runner_dir
        self.problems_dir = problems_dir
        self.environment_yaml = environment_yaml
        self.timeout = timeout_seconds
        self.parent_env = dict(os.environ if parent_env is None else parent_env)
        self.executable = executable or runner_dir / ".venv" / "bin" / "slop-code"
        self.timeout_for = timeout_for

    def check_submission(self, snapshot: Path) -> None:
        # Upstream PytestRunner._copy_tests_from_problem silently keeps an existing
        # .evaluation_tests/ instead of injecting the hidden tests.
        if (snapshot / EVALUATION_TESTS_DIR).exists():
            raise EvaluationIntegrityError(f"{EVALUATION_TESTS_DIR}/ present in submission {snapshot}")
        for p in snapshot.rglob("*"):
            if p.is_symlink():
                raise EvaluationIntegrityError(f"symlink in submission: {p.relative_to(snapshot)}")

    def evaluate(self, snapshot: Path, problem: str, checkpoint: str, out_dir: Path) -> OfficialResult:
        self.check_submission(snapshot)
        if not self.executable.exists():
            return _infra(f"official evaluator not installed: {self.executable} (run `uv sync` in {self.runner_dir})")
        if out_dir.exists():
            shutil.rmtree(out_dir)  # evaluation is deterministic and trusted: replace, never mix
        out_dir.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="scb-eval-", dir=out_dir.parent) as tmp:
            submission = Path(tmp) / "submission"
            shutil.copytree(snapshot, submission)  # the trajectory's snapshot is never mutated
            argv = [str(self.executable), "--quiet", "eval-snapshot", str(submission), "-p", problem,
                    "-c", checkpoint, "-e", str(self.environment_yaml), "-o", str(out_dir), "--json"]
            try:
                env = evaluator_env(self.parent_env, self.problems_dir)
                # Hidden tests are copied into the evaluator's temp workspace: keep it under
                # runs/ (protected from agents), never in a shared /tmp.
                env["TMPDIR"] = tmp
                limit = max(self.timeout, self.timeout_for(problem, checkpoint) if self.timeout_for else 0.0)
                proc = _run_group(argv, cwd=self.runner_dir, env=env, timeout=limit)
            except subprocess.TimeoutExpired:
                return _infra(f"official evaluation exceeded {limit:.0f}s")
            except OSError as exc:
                return _infra(f"cannot start evaluator: {exc}")
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "evaluator.stderr.log").write_text(proc.stderr[-20000:])
        eval_json = out_dir / "evaluation.json"
        if not eval_json.is_file():
            return _infra(f"evaluator exit={proc.returncode}, no evaluation.json; stderr tail: {proc.stderr[-500:]}")
        try:
            data = json.loads(eval_json.read_text())
        except json.JSONDecodeError:
            return _infra("evaluation.json is not valid JSON")
        result = normalize(data)
        result.evaluation_json_path = str(eval_json)
        return result
