"""Study driver: invariants, execution plan, preflight, run/resume, evaluation-only pass."""

from __future__ import annotations

import errno
from collections import defaultdict
import hashlib
import json
import os
import queue
import threading
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

from scb_atdd import cancel, prompts
from scb_atdd.acceptance import AcceptanceRunner
from scb_atdd.claude_print import ClaudePrintSubscriptionAgent
from scb_atdd.config import StudyConfig
from scb_atdd.experiments import TrajectoryKey, build_schedule
from scb_atdd.official_eval import OfficialEvaluator
from scb_atdd.sandbox import default_protected_paths
from scb_atdd.telemetry import UsageLedger
from scb_atdd.trajectory import (
    COMPLETE, METRICS_RECORDED, OFFICIAL_EVALUATING, SUBMITTED, AgentBackend, StateStore, TrajectoryContext,
    StopRun, TrajectoryRunner, active_workspace, export_results, other_workspace_paths, slot_dir, study_dir,
    trajectory_dir,
)
from scb_atdd import upstream as upstream_mod
from scb_atdd.upstream import ProblemInfo, load_lock, load_problem_by_name, verify_pins

CALLS_PER_CHECKPOINT = {"baseline": 1, "atdd": 2}
IMPLEMENTED_ARMS = {"baseline", "atdd"}

AgentFactory = Callable[[UsageLedger, tuple[Path, ...]], AgentBackend]
AcceptanceFactory = Callable[[tuple[Path, ...]], AcceptanceRunner]


def make_acceptance(cfg: StudyConfig, hide: tuple[Path, ...], parent_env: Mapping[str, str] | None = None
                    ) -> AcceptanceRunner:
    a = cfg.atdd
    return AcceptanceRunner(isolation=a.isolation, hide_paths=hide, python_version=a.python_version,
                            pytest_requirement=a.pytest_requirement, timeout_seconds=a.test_run_timeout_seconds,
                            per_test_timeout_seconds=a.per_test_timeout_seconds, parent_env=parent_env)


class StudyError(RuntimeError):
    pass


def _sha_json(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()


def invariants(cfg: StudyConfig) -> dict:
    """Everything that must be identical across all trajectories of a study."""
    lock = load_lock(cfg.upstream_lock)
    frozen = {k: asdict(getattr(cfg, k)) for k in ("design", "evaluation", "claude", "limits", "sandbox", "atdd",
                                                    "qa", "waivers")}
    env_yaml = cfg.eval_environment
    return {
        "study_id": cfg.study_id,
        "protocol_version": cfg.protocol_version,
        "runner_git_sha": lock["runner"].commit,
        "problems_git_sha": lock["problems"].commit,
        # Long-horizon studies: the in-repository problem root, by content (None = upstream problems).
        "problems_tree_sha256": upstream_mod.tree_sha256(cfg.problems_dir) if cfg.problems_lock else None,
        "model": cfg.claude.model,
        "claude_cli_version": cfg.claude.cli_version,
        "effort": cfg.claude.effort,
        "prompt_set_sha256": prompts.protocol_prompt_hash(prompts.template_hashes(cfg.prompts_dir)),
        "config_sha256": _sha_json(frozen),
        "eval_environment_sha256": hashlib.sha256(env_yaml.read_bytes()).hexdigest() if env_yaml.exists() else None,
        "run_order_seed": cfg.design.run_order_seed,
        "auth_mode": "claude_subscription",
        "allow_api_fallback": False,
        "hidden_evaluator_visible_to_agent": False,
        "claude_bare_mode": False,
        "waivers": asdict(cfg.waivers),
        "accepted_auth_methods": list(cfg.claude.accepted_auth_methods),
    }


def load_problems(cfg: StudyConfig) -> dict[str, ProblemInfo]:
    return {name: load_problem_by_name(cfg.problems_dir, name) for name in cfg.design.problems}


def schedule(cfg: StudyConfig) -> list[TrajectoryKey]:
    d = cfg.design
    return build_schedule(d.problems, d.arms, d.repetitions, d.run_order_seed)


def plan(cfg: StudyConfig) -> dict:
    problems = load_problems(cfg)
    limit = cfg.design.checkpoints_limit
    rows, planned, with_repairs = [], 0, 0
    for i, key in enumerate(schedule(cfg)):
        n_cp = len(problems[key.problem].checkpoints[:limit] if limit else problems[key.problem].checkpoints)
        calls = n_cp * CALLS_PER_CHECKPOINT[key.arm]
        planned += calls
        # ATDD gate: up to max_repair_rounds extra IMPLEMENT calls per delivery; with QA, every
        # checkpoint can be delivered again up to qa.max_rounds times.
        deliveries = 1 + (cfg.qa.max_rounds if cfg.qa.enabled else 0)
        with_repairs += deliveries * (calls + (n_cp * cfg.atdd.max_repair_rounds if key.arm == "atdd" else 0))
        if cfg.qa.enabled and cfg.qa.agent:  # one QA engineer call per rejected delivery that gets a fix round
            with_repairs += n_cp * cfg.qa.max_rounds
        rows.append({"order": i + 1, **key.as_dict(), "checkpoints": n_cp, "planned_calls": calls,
                     "status": trajectory_status(cfg, key, n_cp)})
    ledger_path = study_dir(cfg) / "ledger.json"
    used = json.loads(ledger_path.read_text())["total_calls"] if ledger_path.exists() else 0
    return {
        "study_id": cfg.study_id, "protocol_version": cfg.protocol_version, "model": cfg.claude.model,
        "claude_cli_version": cfg.claude.cli_version, "effort": cfg.claude.effort, "arms": cfg.design.arms,
        "problems": cfg.design.problems, "repetitions": cfg.design.repetitions,
        "checkpoints_limit": limit, "trajectories": rows, "planned_calls": planned,
        "max_calls_with_repairs": with_repairs,
        "max_calls_including_retries": with_repairs * cfg.design.max_attempts_per_checkpoint,
        "calls_already_used": used,
        "per_checkpoint_budget": {"max_turns": cfg.limits.max_turns,
                                  "wall_timeout_seconds": cfg.limits.invocation_timeout_seconds},
        "safeguards": asdict(cfg.safeguards),
        "evaluation_environment": str(cfg.evaluation.environment),
    }


def trajectory_status(cfg: StudyConfig, key: TrajectoryKey, n_checkpoints: int) -> str:
    """pending | in progress k/N | complete | censored | stopped k/N (resume needed)."""
    data = StateStore(trajectory_dir(cfg, key) / "state.json").data
    if data.get("status") in ("complete", "censored"):
        return data["status"]
    cps = data.get("checkpoints", {})
    if not cps:
        return "pending"
    done = sum(1 for e in cps.values() if e["state"] == "COMPLETE")
    stopped = any(e["state"].startswith("INTERRUPTED") for e in cps.values())
    return f"{'stopped' if stopped else 'in progress'} {done}/{n_checkpoints}"


def format_plan(p: dict) -> str:
    lines = [
        f"study {p['study_id']} (protocol {p['protocol_version']})",
        f"model={p['model']} cli={p['claude_cli_version']} effort={p['effort']}",
        f"arms={p['arms']} problems={p['problems']} repetitions={p['repetitions']} "
        f"checkpoints_limit={p['checkpoints_limit']}",
        f"per-checkpoint budget: {p['per_checkpoint_budget']['max_turns']} turns, "
        f"{p['per_checkpoint_budget']['wall_timeout_seconds']:.0f}s wall clock",
        f"evaluation environment: {p['evaluation_environment']}", "",
        "order  problem                        arm       rep  checkpoints  calls  status",
    ]
    for r in p["trajectories"]:
        lines.append(f"{r['order']:>5}  {r['problem']:<30} {r['arm']:<9} {r['repetition']:>3}  "
                     f"{r['checkpoints']:>11}  {r['planned_calls']:>5}  {r['status']}")
    lines += ["", f"claude -p calls: {p['planned_calls']} without any ATDD repair; at most "
                  f"{p.get('max_calls_with_repairs', p['planned_calls'])} with every repair and QA round; at most "
                  f"{p['max_calls_including_retries']} with infrastructure retries. Already used: "
                  f"{p['calls_already_used']}",
              f"recommended safeguards.max_total_calls: {p.get('max_calls_with_repairs', p['planned_calls'])} "
              "(the run stops cleanly at the cap; a checkpoint interrupted by the cap restarts from scratch)",
              f"safeguards: {p['safeguards']}"]
    return "\n".join(lines)


def preflight(cfg: StudyConfig) -> list[str]:
    """Study-level blockers (no model call). Complements `scb-atdd doctor`."""
    issues = list(verify_pins(cfg.upstream_dir, cfg.upstream_lock))
    if cfg.problems_lock:
        issues += upstream_mod.verify_problems_lock(cfg.problems_dir, cfg.problems_lock)
    issues += [f"prompts: {x}" for x in prompts.verify_lock(cfg.prompts_dir)]
    if not cfg.claude.model or not cfg.claude.cli_version:
        issues.append("claude.model and claude.cli_version must be pinned")
    missing_arms = [a for a in cfg.design.arms if a not in IMPLEMENTED_ARMS]
    if missing_arms:
        issues.append(f"arms {missing_arms} are not implemented yet (P3)")
    if not cfg.eval_environment.is_file():
        issues.append(f"evaluation environment not found: {cfg.eval_environment}")
    if not (cfg.runner_dir / ".venv" / "bin" / "slop-code").exists():
        issues.append(f"official evaluator not installed (run `uv sync` in {cfg.runner_dir})")
    try:
        problems = load_problems(cfg)
    except (KeyError, OSError) as exc:
        issues.append(str(exc))
        return issues
    if cfg.design.require_deterministic_problems:
        issues += determinism_issues(cfg, problems)
    return issues


def determinism_issues(cfg: StudyConfig, problems: dict) -> list[str]:
    """Every scheduled checkpoint must be calibrated and deterministic (identical repeated reference runs)."""
    limit = cfg.design.checkpoints_limit
    missing, nondet = [], defaultdict(list)
    for name, problem in problems.items():
        for cp in (problem.checkpoints[:limit] if limit else problem.checkpoints):
            path = study_dir(cfg) / "calibration" / name / f"{cp}.json"
            rec = json.loads(path.read_text()) if path.exists() else {}
            if "deterministic" not in rec:
                missing.append(f"{name}/{cp}")
            elif rec["deterministic"] is False or rec["status"] != "evaluated":
                nondet[name].append(cp)
    out = []
    if missing:
        out.append(f"{len(missing)} checkpoint(s) not calibrated: run `scb-atdd calibrate` first (no model call)")
    for name, cps in sorted(nondet.items()):
        out.append(f"problem {name}: hidden tests are NOT deterministic in this evaluator ({', '.join(cps)}); "
                   "remove it from design.problems")
    return out


@contextmanager
def study_lock(cfg: StudyConfig):
    """One `run` process per study at a time (it may run several workers)."""
    path = study_dir(cfg) / ".run.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except OSError as exc:
        if exc.errno != errno.EEXIST:
            raise
        pid = int(path.read_text().strip() or 0)
        try:
            os.kill(pid, 0)
            raise StudyError(f"study {cfg.study_id} is already running (pid {pid})")
        except ProcessLookupError:  # stale lock from a crashed run
            path.unlink()
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    os.write(fd, str(os.getpid()).encode())
    os.close(fd)
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


def qa_workspace(cfg: StudyConfig, slot: int) -> Path:
    """The QA engineer's workspace for a worker slot. It holds hidden tests during a QA call, so it is
    never under a developer slot, and its persistent parent is a protected path for every developer."""
    return cfg.workspaces_dir / cfg.study_id / f"qa-slot-{slot}" / "workspace"


def account_pin_path(cfg: StudyConfig) -> Path:
    """Fingerprint of the Claude account, frozen at the study's first call (see check_account_pin)."""
    return study_dir(cfg) / "account.json"


class RepinError(StudyError):
    pass


def repin_account(cfg: StudyConfig, reason: str, *, parent_env: Mapping[str, str] | None = None,
                  checker=None, apply: bool = False) -> dict:
    """Move a STARTED study to the account now logged in to the bench's config dir, on the record.

    No model call: reads ``claude auth status`` (fingerprint only). Refuses unless the study is pinned,
    the new login is a verified subscription session with an identity, it differs from the pin, no run
    holds the study lock, and a reason is given. The change is appended to ``account.json``
    (``changes``: from, to, when, reason, calls used so far); every later call records the new
    fingerprint, so any analysis can split the study at that point.
    """
    import datetime as dt

    from scb_atdd import auth
    from scb_atdd.telemetry import atomic_write_text
    if not reason or len(reason.strip()) < 5:
        raise RepinError("give the reason for the change (--reason), it is stored with the study")
    pin_path = account_pin_path(cfg)
    if not pin_path.exists():
        raise RepinError(f"study {cfg.study_id} has made no call yet: nothing to re-pin (the account is pinned "
                         "at the first call)")
    if (study_dir(cfg) / ".run.lock").exists():
        pid = (study_dir(cfg) / ".run.lock").read_text().strip()
        try:
            os.kill(int(pid or 0), 0)
            raise RepinError(f"study {cfg.study_id} is running (pid {pid}): stop it first (Ctrl-C), then re-pin")
        except (ProcessLookupError, ValueError):
            pass  # stale lock from a crashed run
    env = cfg.child_env(dict(os.environ if parent_env is None else parent_env))
    verdict = (checker or (lambda e: auth.check_subscription_auth(cfg.claude.binary, e,
                                                                  cfg.claude.accepted_auth_methods)))(env)
    if not verdict.ok:
        raise RepinError(f"the account now logged in is not a usable subscription session: {verdict.message}")
    if not verdict.account_fingerprint:
        raise RepinError("`claude auth status` reports no account identity: the new account cannot be pinned")
    pin = json.loads(pin_path.read_text())
    old = pin.get("account_fingerprint")
    if old == verdict.account_fingerprint:
        raise RepinError("the account logged in is already the study's account: nothing to change")
    ledger = study_dir(cfg) / "ledger.json"
    used = json.loads(ledger.read_text()).get("total_calls", 0) if ledger.exists() else 0
    change = {"from": old, "to": verdict.account_fingerprint,
              "at": dt.datetime.now(dt.timezone.utc).isoformat(), "reason": reason.strip(),
              "calls_before_change": used, "subscription_type": verdict.observed.get("subscriptionType")}
    plan = {"study_id": cfg.study_id, "account_label": verdict.account_label, **change}
    if apply:
        new_pin = {**pin, "account_fingerprint": verdict.account_fingerprint,
                   "subscription_type": verdict.observed.get("subscriptionType"),
                   "changes": [*pin.get("changes", []), change]}
        atomic_write_text(pin_path, json.dumps(new_pin, indent=2, sort_keys=True))
    return plan


def make_ledger(cfg: StudyConfig) -> UsageLedger:
    s = cfg.safeguards
    return UsageLedger(study_dir(cfg) / "ledger.json", max_total_calls=s.max_total_calls,
                       max_total_usd=s.max_total_estimated_api_equivalent_usd, daily_call_limit=s.daily_call_limit)


def make_evaluator(cfg: StudyConfig, parent_env: Mapping[str, str] | None = None) -> OfficialEvaluator:
    return OfficialEvaluator(cfg.runner_dir, cfg.problems_dir, cfg.eval_environment,
                             timeout_seconds=cfg.evaluation.timeout_seconds, parent_env=parent_env,
                             timeout_for=lambda problem, checkpoint: upstream_evaluation_bound(cfg, problem, checkpoint))


EVALUATION_OVERHEAD_SECONDS = 600.0


def upstream_evaluation_bound(cfg: StudyConfig, problem: str, checkpoint: str) -> float:
    """What SlopCodeBench itself allows an evaluation: every hidden test of the checkpoint (count from
    the calibration) at its per-test limit (problem or checkpoint ``timeout``), plus setup overhead.
    0 when unknown (the configured floor ``evaluation.timeout_seconds`` then applies)."""
    import yaml
    cal = study_dir(cfg) / "calibration" / problem / f"{checkpoint}.json"
    try:
        n_tests = sum((json.loads(cal.read_text()).get("total_counts") or {}).values())
        conf = yaml.safe_load((cfg.problems_dir / problem / "config.yaml").read_text()) or {}
    except (OSError, ValueError, yaml.YAMLError):
        return 0.0
    per_test = ((conf.get("checkpoints") or {}).get(checkpoint) or {}).get("timeout") or conf.get("timeout")
    if not n_tests or not per_test:
        return 0.0
    return n_tests * float(per_test) + EVALUATION_OVERHEAD_SECONDS


def run_study(cfg: StudyConfig, *, agent_factory: AgentFactory | None = None,
              evaluator: OfficialEvaluator | None = None, parent_env: Mapping[str, str] | None = None,
              acceptance_factory: AcceptanceFactory | None = None, workers: int = 1,
              qa_agent_factory: AgentFactory | None = None) -> dict:
    """Run (or resume) every scheduled trajectory. Idempotent.

    ``workers`` > 1 runs that many trajectories at once, started in schedule order, each in
    its own persistent workspace slot. Only the agents run in parallel: official evaluations and
    agent-test runs share one lock, so test execution never overlaps (timing-sensitive tests). Every slot is protected from the others (agent sandbox
    and agent-test sandbox). The first ``StopRun`` stops the other workers at their next
    checkpoint boundary; Ctrl-C/SIGTERM cancels running calls (recorded as interrupted).
    """
    if workers < 1:
        raise StudyError("workers must be >= 1")
    issues = preflight(cfg)
    if issues:
        raise StudyError("preflight failed: " + "; ".join(issues))
    parent_env = dict(os.environ if parent_env is None else parent_env)
    problems = load_problems(cfg)
    ledger = make_ledger(cfg)
    evaluator = evaluator or make_evaluator(cfg, parent_env)
    home = Path(parent_env.get("HOME") or Path.home())
    inv = invariants(cfg)
    from scb_atdd.upstream import git_head
    harness_sha = git_head(cfg.project_root)
    if harness_sha and git_is_dirty_safe(cfg.project_root):
        harness_sha += "+dirty"

    outcomes: dict[str, str] = {}
    stop = threading.Event()
    tests_lock = threading.Lock()  # one test execution (official or agent-written) at a time
    if workers > 1:
        evaluator = cancel.Serialized(evaluator, "evaluate", tests_lock)

    def run_one(key: TrajectoryKey, slot: int) -> str:
        workspace = active_workspace(cfg, slot)
        # Protected paths are recomputed per trajectory; they are the same for the agent's
        # sandbox and for the harness-run agent tests. Slots exist before any worker starts.
        protected = (*default_protected_paths(cfg.project_root, home, cfg.deny_read_extra, env=parent_env),
                     *other_workspace_paths(cfg, workspace))
        agent = (agent_factory(ledger, protected) if agent_factory else
                 ClaudePrintSubscriptionAgent(cfg, ledger, protected_paths=protected, parent_env=parent_env,
                                              account_pin=account_pin_path(cfg)))
        runner = None
        if key.arm == "atdd":
            runner = (acceptance_factory(protected) if acceptance_factory
                      else make_acceptance(cfg, protected, parent_env))
            if workers > 1:
                runner = cancel.Serialized(runner, "run", tests_lock)
        problem = problems[key.problem]
        ctx = TrajectoryContext(cfg=cfg, key=key, problem=problem, invariants=inv, agent=agent,
                                evaluator=evaluator,
                                entry=prompts.entry_point(cfg.eval_environment, problem.entry_file),
                                parent_env=parent_env, acceptance=runner, harness_git_sha=harness_sha,
                                workspace=workspace, parallel_workers=workers, should_stop=stop.is_set)
        if cfg.qa.enabled and cfg.qa.agent:  # protocol 0.7.0: the QA engineer, sandboxed in its own slot
            qa_ws = qa_workspace(cfg, slot)
            qa_protected = (*default_protected_paths(cfg.project_root, home, cfg.deny_read_extra, env=parent_env),
                            *other_workspace_paths(cfg, qa_ws))
            ctx.qa_workspace = qa_ws
            ctx.qa_agent = (qa_agent_factory(ledger, qa_protected) if qa_agent_factory else
                            ClaudePrintSubscriptionAgent(cfg, ledger, protected_paths=qa_protected, parent_env=parent_env,
                                                         account_pin=account_pin_path(cfg)))
        return TrajectoryRunner(ctx).run()

    with study_lock(cfg):
        atomic_manifest(cfg)
        for slot in range(1, workers + 1):
            slot_dir(cfg, slot).mkdir(parents=True, exist_ok=True)
            if cfg.qa.enabled and cfg.qa.agent:  # exists before any agent starts: protected from developers
                qa_workspace(cfg, slot).parent.mkdir(parents=True, exist_ok=True)
        try:
            if workers == 1:
                for key in schedule(cfg):
                    outcomes[f"{key.problem}/{key.arm}/{key.rep_dir}"] = run_one(key, 1)
            else:
                outcomes = _run_parallel(schedule(cfg), run_one, workers, stop)
        finally:
            export_results(cfg)
    return outcomes


def _run_parallel(keys: list[TrajectoryKey], run_one: Callable[[TrajectoryKey, int], str], workers: int,
                  stop: threading.Event) -> dict:
    """Trajectories start in schedule order; each worker keeps its slot. Re-raises the first error."""
    slots: queue.Queue[int] = queue.Queue()
    for slot in range(1, workers + 1):
        slots.put(slot)
    pending = list(keys)
    lock = threading.Lock()
    outcomes: dict[str, str] = {}
    errors: list[BaseException] = []

    def worker() -> None:
        slot = slots.get()
        while True:
            with lock:
                if stop.is_set() or not pending:
                    return
                key = pending.pop(0)
            try:
                result = run_one(key, slot)
            except BaseException as exc:  # StopRun, cancellation, crash: stop the others
                with lock:
                    errors.append(exc)
                stop.set()
                return
            with lock:
                outcomes[f"{key.problem}/{key.arm}/{key.rep_dir}"] = result

    threads = [threading.Thread(target=worker, name=f"scb-worker-{i + 1}", daemon=True) for i in range(workers)]
    for t in threads:
        t.start()
    try:
        for t in threads:
            while t.is_alive():
                t.join(timeout=0.5)
    except BaseException:  # Ctrl-C / SIGTERM reach the main thread only
        stop.set()
        cancel.CANCEL.set()
        for t in threads:
            t.join()
        raise
    finally:
        cancel.CANCEL.clear()
    if errors:
        # A StopRun explains the stop better than the cancellations it caused.
        raise next((e for e in errors if isinstance(e, StopRun)), errors[0])
    return outcomes


def git_is_dirty_safe(root: Path) -> bool:
    """Tracked code or prompts modified. Study configs (configs/*.yaml) are excluded: the user edits
    them locally, and their content is frozen in the study manifest (config_sha256) anyway."""
    import subprocess
    try:
        out = subprocess.run(["git", "-C", str(root), "status", "--porcelain", "--untracked-files=no", "--",
                              ".", ":(exclude,glob)configs/*.yaml"],
                             capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(out.stdout.strip())


def atomic_manifest(cfg: StudyConfig) -> None:
    from scb_atdd.trajectory import ManifestMismatch
    from scb_atdd.telemetry import atomic_write_text
    path = study_dir(cfg) / "study-manifest.json"
    inv = invariants(cfg)
    if path.exists():
        old = json.loads(path.read_text())
        diffs = sorted(k for k in set(old) | set(inv) if old.get(k) != inv.get(k))
        if diffs:
            raise ManifestMismatch(f"study invariants changed: {diffs}; start a new study_id/protocol_version")
        return
    atomic_write_text(path, json.dumps(inv, indent=2, sort_keys=True))


class _NoAgent:
    def run(self, *args, **kwargs):  # pragma: no cover - guarded by evaluate_pending
        raise AssertionError("evaluation-only pass must never invoke the agent")


def evaluate_pending(cfg: StudyConfig, evaluator: OfficialEvaluator | None = None) -> int:
    """Run official evaluation for submitted-but-unevaluated checkpoints. Never calls a model."""
    problems = load_problems(cfg)
    evaluator = evaluator or make_evaluator(cfg)
    done = 0
    inv = invariants(cfg)
    for key in schedule(cfg):
        if not (trajectory_dir(cfg, key) / "state.json").exists():
            continue
        problem = problems[key.problem]
        ctx = TrajectoryContext(cfg, key, problem, inv, _NoAgent(), evaluator,
                                prompts.entry_point(cfg.eval_environment, problem.entry_file), dict(os.environ))
        runner = TrajectoryRunner(ctx)
        for index, name in enumerate(runner.checkpoints):
            entry = runner.state.cp(name)
            if entry["state"] == COMPLETE:
                continue
            if entry["state"] in (SUBMITTED, OFFICIAL_EVALUATING) or entry.get("resume_from") == "evaluation":
                runner._evaluation_phase(index, name)
                done += 1
            if runner.state.cp(name)["state"] == METRICS_RECORDED:
                if runner.qa_wants_fix(index, name):
                    break  # QA rejected the delivery: the fix round needs the agent
                runner._record(index, name)
                continue
            break  # a pre-submission checkpoint needs the agent: stop here
    export_results(cfg)
    return done


def _failing_ids(evaluation_json: Path) -> list[str]:
    data = json.loads(evaluation_json.read_text())
    return sorted(f"{g}:{t}" for g, v in (data.get("tests") or {}).items() for t in v.get("failed", []))


def calibrate(cfg: StudyConfig, evaluator: OfficialEvaluator | None = None,
              progress: Callable[[str], None] | None = None, workers: int = 1) -> Path:
    """Evaluate the official REFERENCE solution of every scheduled checkpoint, repeatedly (no model call).

    A checkpoint is ``deterministic`` only if all repeats give the same status and the same set of
    failing hidden tests. ``reference_failing`` is the union over repeats. Idempotent: complete
    records are kept; records from older formats (no ``deterministic`` field) are recomputed.
    ``workers`` > 1 evaluates that many checkpoints at once (repeats of one checkpoint stay sequential).
    """
    from concurrent.futures import ThreadPoolExecutor
    evaluator = evaluator or make_evaluator(cfg)
    out = study_dir(cfg) / "calibration"
    limit = cfg.design.checkpoints_limit
    problems = load_problems(cfg)
    todo = [(n, cp) for n, pb in problems.items() for cp in (pb.checkpoints[:limit] if limit else pb.checkpoints)]
    say = progress or (lambda _msg: None)
    jobs = [(i, len(todo), problems[name], name, cp) for i, (name, cp) in enumerate(todo, 1)]
    if workers <= 1:
        for job in jobs:
            _calibrate_one(cfg, evaluator, out, say, *job)
    else:
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="scb-cal") as pool:
            list(pool.map(lambda job: _calibrate_one(cfg, evaluator, out, say, *job), jobs))
    summary = {}
    for name, cp in todo:
        rec = json.loads((out / name / f"{cp}.json").read_text())
        summary[f"{name}/{cp}"] = {"status": rec["status"], "deterministic": rec.get("deterministic"),
                                   "reference_failing": len(rec.get("reference_failing", []))}
    from scb_atdd.telemetry import atomic_write_text
    atomic_write_text(out / "summary.json", json.dumps(summary, indent=2, sort_keys=True))
    return out


def _calibrate_one(cfg: StudyConfig, evaluator: OfficialEvaluator, out: Path, say: Callable[[str], None],
                   i: int, n: int, problem: ProblemInfo, name: str, cp: str) -> None:
    import shutil
    import tempfile
    from scb_atdd.telemetry import atomic_write_text
    repeats = cfg.evaluation.calibration_repeats
    dest = out / name / f"{cp}.json"
    old = json.loads(dest.read_text()) if dest.exists() else {}
    if "deterministic" in old or old.get("status") == "no_reference_solution":
        say(f"[{i}/{n}] {name}/{cp}: already calibrated")
        return
    say(f"[{i}/{n}] {name}/{cp}: evaluating the reference solution x{repeats} ...")
    ref = problem.path / "solutions" / cp
    if not ref.is_dir():
        record = {"status": "no_reference_solution", "deterministic": None}
    else:
        (out / name).mkdir(parents=True, exist_ok=True)
        runs = []
        for k in range(repeats):
            with tempfile.TemporaryDirectory(prefix="scb-cal-", dir=out / name) as tmp:
                snap = Path(tmp) / "reference"
                shutil.copytree(ref, snap)
                res = evaluator.evaluate(snap, name, cp, out / name / f"{cp}-eval-{k + 1}")
            failing = _failing_ids(Path(res.evaluation_json_path)) if res.evaluation_json_path else None
            runs.append({"status": res.status, "error_detail": res.error_detail,
                         "pass_counts": res.pass_counts, "total_counts": res.total_counts,
                         "failing": failing})
        ok = all(r["status"] == "evaluated" for r in runs)
        union = sorted(set().union(*(r["failing"] or [] for r in runs)))
        record = {"status": "evaluated" if ok else "eval_infra_error", "repeats": repeats, "runs": runs,
                  "deterministic": ok and len({json.dumps(r["failing"]) for r in runs}) == 1,
                  "reference_failing": union, "reference_passes_all": ok and not union,
                  "pass_counts": runs[0]["pass_counts"], "total_counts": runs[0]["total_counts"]}
    record["environment"] = str(cfg.evaluation.environment)
    atomic_write_text(dest, json.dumps(record, indent=2, sort_keys=True))
    say(f"[{i}/{n}] {name}/{cp}: status={record['status']} deterministic={record.get('deterministic')} "
        f"reference_failing={len(record.get('reference_failing', []))}")
