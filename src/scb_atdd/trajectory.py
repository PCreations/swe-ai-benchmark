"""Trajectory orchestration: checkpoints, workspace, official evaluation, resume.

One trajectory = (study, problem, arm, repetition). Trajectories run one at a
time; the single live workspace is ``<workspaces_dir>/<study>/active``.

Per-checkpoint states (persisted atomically in ``state.json``)::

    QUEUED -> WORKSPACE_READY -> BASELINE_RUNNING -> SUBMITTED
           -> OFFICIAL_EVALUATING -> METRICS_RECORDED -> COMPLETE
    any stage -> INTERRUPTED_INFRA | INTERRUPTED_QUOTA | INVALID_RUN

Deterministic resume policy:

* ``COMPLETE``: skipped, never re-run.
* interrupted before submission: the attempt's artifacts are kept in their own
  ``attempt-N/`` directory; the workspace is reset to the previous checkpoint's
  snapshot (+ static assets + the environment's resume commands) and the
  checkpoint is retried as attempt N+1. Infrastructure interruptions count
  toward ``design.max_attempts_per_checkpoint`` (then ``INVALID_RUN``, which
  ends the trajectory as censored); quota/auth interruptions do not.
* interrupted after submission: only the official evaluation is re-run, on the
  saved snapshot. No model call.
* within one uninterrupted run the live workspace (``.venv`` included) carries
  over between checkpoints, as in upstream SlopCodeBench.

Hidden-evaluator output is written only under ``runs/``. Up to protocol 0.3.0 it is never an input
of prompt rendering. With ``qa.enabled`` (protocol 0.4.0) the official evaluation acts as QA: a
rejected delivery goes back to the agent with a bounded bug report (``scb_atdd.qa``), never the test
code, and the checkpoint loops ``SUBMITTED -> OFFICIAL_EVALUATING -> METRICS_RECORDED -> QA_PENDING
-> QA_RUNNING -> SUBMITTED ...`` until QA accepts it or ``qa.max_rounds`` fix rounds are used. Each
round has its own ``attempt-N/qa-R/`` directory; an interrupted round is retried alone, from the
previous round's snapshot.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import shutil
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Protocol

import yaml

from scb_atdd import acceptance as acc
from scb_atdd import claude_print as cp
from scb_atdd import prompts
from scb_atdd import qa as qa_mod
from scb_atdd.auth import AuthError, build_child_env
from scb_atdd.config import ConfigError, StudyConfig
from scb_atdd.experiments import TrajectoryKey
from scb_atdd.official_eval import EVAL_OK, OfficialEvaluator, OfficialResult
from scb_atdd.sandbox import IsolationError, find_leaked_content
from scb_atdd.telemetry import BudgetExceeded, atomic_write_text
from scb_atdd.upstream import ProblemInfo, hidden_files
from scb_atdd.workspace import restore_snapshot, snapshot_ignore_globs, take_snapshot, tree_digest

QUEUED = "QUEUED"
WORKSPACE_READY = "WORKSPACE_READY"
BASELINE_RUNNING = "BASELINE_RUNNING"
TEST_RUNNING = "TEST_RUNNING"
TEST_DIFF_VALIDATED = "TEST_DIFF_VALIDATED"
RED_VERIFIED = "RED_VERIFIED"
IMPLEMENT_RUNNING = "IMPLEMENT_RUNNING"
REPAIR_RUNNING = "REPAIR_RUNNING"
GREEN_RECORDED = "GREEN_RECORDED"
SUBMITTED = "SUBMITTED"
OFFICIAL_EVALUATING = "OFFICIAL_EVALUATING"
METRICS_RECORDED = "METRICS_RECORDED"
COMPLETE = "COMPLETE"
INTERRUPTED_INFRA = "INTERRUPTED_INFRA"
INTERRUPTED_QUOTA = "INTERRUPTED_QUOTA"
INVALID_RUN = "INVALID_RUN"
QA_PENDING = "QA_PENDING"  # protocol 0.4.0: QA rejected the delivery, a fix round is due
QA_RUNNING = "QA_RUNNING"

# Any interruption in these states retries the WHOLE checkpoint from the previous
# snapshot as a new attempt (B's TEST and IMPLEMENT are never split across attempts).
_PRE_SUBMISSION = {QUEUED, WORKSPACE_READY, BASELINE_RUNNING, TEST_RUNNING, TEST_DIFF_VALIDATED, RED_VERIFIED,
                   IMPLEMENT_RUNNING, REPAIR_RUNNING, GREEN_RECORDED, QA_PENDING, QA_RUNNING}
_QUOTA_LIKE = {cp.QUOTA_EXHAUSTED, cp.PAID_CREDIT_OFFERED}


class StopRun(RuntimeError):
    """Stop the whole study run cleanly; `scb-atdd resume` continues later."""


class IsolationBreach(RuntimeError):
    """Hidden material reached an agent workspace. The study must be blocked."""


class ManifestMismatch(RuntimeError):
    """Resuming with different invariants (upstream, prompts, model, protocol...)."""


class AgentBackend(Protocol):
    def run(self, prompt: str, cwd: Path, artifacts_dir: Path, identity: Mapping[str, str]) -> cp.ClaudeRunResult: ...


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


# --------------------------------------------------------------------------- state

# Human-readable progress lines (set by the CLI; None in tests and library use).
PROGRESS: Callable[[str], None] | None = None

_PROGRESS_LABELS = {
    WORKSPACE_READY: "workspace ready", BASELINE_RUNNING: "agent working (baseline)",
    TEST_RUNNING: "agent writing acceptance tests (ATDD TEST)", RED_VERIFIED: "RED checked",
    IMPLEMENT_RUNNING: "agent implementing (ATDD IMPLEMENT)", REPAIR_RUNNING: "gate RED: agent continues (ATDD)",
    GREEN_RECORDED: "GREEN gate checked",
    SUBMITTED: "submitted", OFFICIAL_EVALUATING: "official evaluation", COMPLETE: "checkpoint complete",
    INTERRUPTED_INFRA: "INTERRUPTED (infrastructure)", INTERRUPTED_QUOTA: "STOPPED (quota/usage limit)",
    INVALID_RUN: "INVALID (censored)",
    QA_PENDING: "QA rejected: fix round due", QA_RUNNING: "agent fixing QA findings",
}


class StateStore:
    def __init__(self, path: Path, label: str = "") -> None:
        self.path = path
        self.label = label
        self.data = json.loads(path.read_text()) if path.exists() else {"checkpoints": {}, "status": "pending"}

    def cp(self, name: str) -> dict:
        return self.data["checkpoints"].setdefault(name, {"state": QUEUED, "attempt": 0, "infra_attempts": 0,
                                                          "history": []})

    def transition(self, name: str, state: str, **info) -> None:
        entry = self.cp(name)
        entry["state"] = state
        entry.update({k: v for k, v in info.items() if k in ("resume_from", "submitted_attempt")})
        entry["history"].append({"state": state, "at": _now(), "attempt": entry["attempt"], **info})
        self.save()
        if PROGRESS is not None and state in _PROGRESS_LABELS:
            extra = (info.get("red_status") or info.get("green_status") or info.get("error_kind")
                     or (f"QA round {info['qa_round']}" if info.get("qa_round") else ""))
            PROGRESS(f"{dt.datetime.now().strftime('%H:%M:%S')}  {self.label:<32} {name:<14} "
                     f"{_PROGRESS_LABELS[state]}{'  [' + extra + ']' if extra else ''}")

    def set_status(self, status: str, **info) -> None:
        self.data["status"] = status
        self.data.update(info)
        self.save()

    def save(self) -> None:
        atomic_write_text(self.path, json.dumps(self.data, indent=2, sort_keys=True))


# --------------------------------------------------------------------------- helpers

def study_dir(cfg: StudyConfig) -> Path:
    return cfg.runs_dir / cfg.study_id


def trajectory_dir(cfg: StudyConfig, key: TrajectoryKey) -> Path:
    return study_dir(cfg) / key.problem / key.arm / key.rep_dir


def slot_dir(cfg: StudyConfig, slot: int = 1) -> Path:
    """One persistent directory per parallel worker. It is never deleted, so a protected
    slot stays masked in the other workers' sandboxes while its workspace is recreated."""
    return cfg.workspaces_dir / cfg.study_id / f"slot-{slot}"


def active_workspace(cfg: StudyConfig, slot: int = 1) -> Path:
    """Arm-neutral path: the agent's cwd never reveals the arm, problem or repetition."""
    return slot_dir(cfg, slot) / "workspace"


def other_workspace_paths(cfg: StudyConfig, active: Path | None = None) -> list[Path]:
    """Everything under workspaces_dir except the active workspace and its ancestors
    (other studies, other workers' slots, stale workspaces)."""
    active = active or active_workspace(cfg)
    ancestors = {active, *active.parents}
    out: list[Path] = []
    root = cfg.workspaces_dir
    stack = [root] if root.exists() else []
    while stack:
        d = stack.pop()
        for child in d.iterdir():
            if child == active:
                continue
            if child in ancestors and child.is_dir():
                stack.append(child)
            else:
                out.append(child)
    return sorted(out)


def run_resume_commands(cfg: StudyConfig, workspace: Path, env: Mapping[str, str]) -> list[dict]:
    """The official environment's ``setup.resume_commands`` (e.g. recreate .venv)."""
    try:
        spec = yaml.safe_load(cfg.eval_environment.read_text()) or {}
    except OSError:
        return []
    results = []
    for command in (spec.get("setup") or {}).get("resume_commands") or []:
        try:
            proc = subprocess.run(["bash", "-c", command], cwd=workspace, env=dict(env), capture_output=True,
                                  text=True, timeout=300, stdin=subprocess.DEVNULL, check=False)
            results.append({"command": command, "exit_code": proc.returncode})
        except subprocess.TimeoutExpired:
            results.append({"command": command, "exit_code": None, "timeout": True})
    return results


# --------------------------------------------------------------------------- runner

@dataclass
class TrajectoryContext:
    cfg: StudyConfig
    key: TrajectoryKey
    problem: ProblemInfo
    invariants: dict
    agent: AgentBackend
    evaluator: OfficialEvaluator
    entry: prompts.EntryPoint
    parent_env: Mapping[str, str]
    acceptance: acc.AcceptanceRunner | None = None  # required for the atdd arm
    harness_git_sha: str | None = None  # recorded per checkpoint (fixes may land mid-study)
    workspace: Path | None = None  # default: slot 1
    parallel_workers: int = 1  # recorded per checkpoint
    should_stop: Callable[[], bool] | None = None  # another worker stopped the run
    qa_agent: AgentBackend | None = None  # protocol 0.7.0: the QA engineer (its own sandbox and workspace)
    qa_workspace: Path | None = None


class TrajectoryRunner:
    def __init__(self, ctx: TrajectoryContext) -> None:
        if ctx.key.arm not in ("baseline", "atdd"):
            raise ValueError(f"unknown arm {ctx.key.arm!r}")
        self.ctx = ctx
        self.cfg = ctx.cfg
        self.dir = trajectory_dir(ctx.cfg, ctx.key)
        self.workspace = ctx.workspace or active_workspace(ctx.cfg)
        self.state = StateStore(self.dir / "state.json",
                                label=f"{ctx.key.problem}/{ctx.key.arm}/{ctx.key.rep_dir}")
        self.assets = ctx.problem.static_assets
        self.ignore_globs = snapshot_ignore_globs(self.assets)
        limit = ctx.cfg.design.checkpoints_limit
        self.checkpoints = list(ctx.problem.checkpoints[:limit] if limit else ctx.problem.checkpoints)
        self._live = False  # True once the workspace is valid for the next checkpoint in this run

    # -- manifest -----------------------------------------------------------
    def _check_manifest(self) -> None:
        path = self.dir / "manifest.json"
        manifest = {**self.ctx.invariants, **self.ctx.key.as_dict(), "checkpoints": self.checkpoints}
        if path.exists():
            old = json.loads(path.read_text())
            diffs = sorted(k for k in set(old) | set(manifest) if k != "created_at" and old.get(k) != manifest.get(k))
            if diffs:
                raise ManifestMismatch(f"{self.dir}: invariants changed since the trajectory started: {diffs}")
            return
        atomic_write_text(path, json.dumps({**manifest, "created_at": _now()}, indent=2, sort_keys=True))

    def cp_dir(self, index: int) -> Path:
        return self.dir / f"checkpoint-{index + 1:02d}"

    def round_dir(self, index: int, entry: dict, qa_round: int | None = None) -> Path:
        """Artifacts of one delivery: ``attempt-N/`` (first delivery) or ``attempt-N/qa-R/`` (QA fix R)."""
        base = self.cp_dir(index) / f"attempt-{entry['submitted_attempt']}"
        r = entry.get("qa_round", 0) if qa_round is None else qa_round
        return base / f"qa-{r}" if r else base

    def final_dir(self, index: int) -> Path:
        entry = self.state.cp(self.checkpoints[index])
        return self.round_dir(index, entry, entry.get("final_qa_round", 0))

    def _prev_snapshot(self, index: int) -> Path | None:
        if index == 0:
            return None
        return self.final_dir(index - 1) / "snapshot"

    # -- main loop ----------------------------------------------------------
    def run(self) -> str:
        self.dir.mkdir(parents=True, exist_ok=True)
        self._check_manifest()
        try:
            for index, name in enumerate(self.checkpoints):
                st = self.state.cp(name)["state"]
                if st == COMPLETE:
                    self._live = False  # a later checkpoint must restore from snapshots
                    continue
                if st == INVALID_RUN:
                    self.state.set_status("censored", censored_at=name)
                    return "censored"
                if self.ctx.should_stop is not None and self.ctx.should_stop():
                    raise StopRun(f"{self.ctx.key} {name}: not started (another worker stopped the run)")
                if not self._run_checkpoint(index, name):
                    self.state.set_status("censored", censored_at=name)
                    return "censored"
            self.state.set_status("complete")
            self._write_summary()
            return "complete"
        finally:
            # No live workspace survives a run: the next trajectory (other arm or
            # repetition) never finds this one's files.
            if self.workspace.exists():
                shutil.rmtree(self.workspace)

    def _run_checkpoint(self, index: int, name: str) -> bool:
        entry = self.state.cp(name)
        if entry["state"] in _PRE_SUBMISSION or entry.get("resume_from") == "agent" or entry["state"] == INTERRUPTED_QUOTA:
            phase = self._qa_phase if entry.get("qa_round", 0) else self._agent_phase
            if not phase(index, name):
                return False
        while True:  # deliver -> QA -> (fix -> QA)* until accepted or out of QA rounds
            entry = self.state.cp(name)
            if entry["state"] in (SUBMITTED, OFFICIAL_EVALUATING) or entry.get("resume_from") == "evaluation":
                self._evaluation_phase(index, name)
            if self.state.cp(name)["state"] == METRICS_RECORDED and self.qa_wants_fix(index, name):
                if not self._qa_phase(index, name):
                    return False
                continue
            break
        if self.state.cp(name)["state"] == METRICS_RECORDED:
            self._record(index, name)
        return True

    # -- QA loop (protocol 0.4.0) ---------------------------------------------------
    def qa_wants_fix(self, index: int, name: str) -> bool:
        """After an evaluation: record QA's verdict; schedule a fix round if rejected and rounds remain.
        Idempotent (re-running it on the same evaluated round gives the same decision)."""
        q = self.cfg.qa
        entry = self.state.cp(name)
        r = entry.get("qa_round", 0)
        if not q.enabled:
            entry["final_qa_round"] = r
            return False
        rdir = self.round_dir(index, entry)
        ref = qa_mod.reference_failing(study_dir(self.cfg) / "calibration" / self.ctx.problem.name / f"{name}.json")
        v = qa_mod.verdict(rdir / "official-eval" / "evaluation.json", ref)
        atomic_write_text(rdir / "qa-verdict.json", json.dumps(v, indent=2, sort_keys=True))
        if v["accepted"] or r >= q.max_rounds:
            entry["final_qa_round"] = r
            self.state.save()
            return False
        if (rdir / "qa-report.txt").exists():  # decided before an interruption: never call QA twice
            report = (rdir / "qa-report.txt").read_text().rstrip("\n")
        else:
            report = self._qa_agent_report(index, name, rdir, v) if q.agent else None
            if report is None:
                report = qa_mod.report(rdir / "official-eval", v, name, max_failures=q.max_reported_failures,
                                       message_chars=q.message_chars, diffs=q.report_diffs)
            atomic_write_text(rdir / "qa-report.txt", report + "\n")
        entry["qa_round"] = r + 1
        self.state.transition(name, QA_PENDING, qa_round=r + 1, qa_passed=v["passed"], qa_required=v["required"])
        return True

    def _qa_agent_report(self, index: int, name: str, rdir: Path, v: dict) -> str | None:
        """Protocol 0.7.0/0.7.1: the QA engineer's bug report, checked (qa.agent_filter); None = use the deterministic one.

        A fatal call (quota, auth...) stops the run with the checkpoint still METRICS_RECORDED, so the
        resume asks QA again. Its invocation lives in ``qa-agent/``, outside every developer cost."""
        from scb_atdd import qa_agent
        q = self.cfg.qa
        info: dict = {"used": "deterministic"}
        agent, ws = self.ctx.qa_agent, self.ctx.qa_workspace
        if agent is None or ws is None:
            info["reason"] = "no QA agent configured"
            atomic_write_text(rdir / "qa-agent-report.json", json.dumps(info, indent=2, sort_keys=True))
            return None
        specs = {}
        for cp_name in self.checkpoints[: index + 1]:
            raw = (self.ctx.problem.path / f"{cp_name}.md").read_text()
            specs[cp_name] = prompts.prepare_spec(raw, self.ctx.entry.entry_file, self.ctx.entry.entry_command)
        try:
            scenarios = qa_agent.prepare_workspace(ws, problem_dir=self.ctx.problem.path, checkpoint=name, specs=specs,
                                                   snapshot=rdir / "snapshot", evaluation_dir=rdir / "official-eval",
                                                   verdict=v)
            rendered = prompts.render_qa_agent(
                self.cfg.prompts_dir, checkpoint=name, passed=v["passed"], required=v["required"],
                entry_command=self.ctx.entry.entry_command, report_file=qa_agent.REPORT_FILE,
                max_issues=q.agent_max_issues, issue_chars=q.agent_issue_chars, max_turns=q.agent_max_turns)
            identity = {**{k: str(x) for k, x in self.ctx.key.as_dict().items()}, "study": self.cfg.study_id,
                        "checkpoint": name, "qa_round": str(self.state.cp(name).get("qa_round", 0)), "phase": "qa-agent"}
            try:
                result = agent.run(rendered.text, ws, rdir / "qa-agent", identity, max_turns=q.agent_max_turns,
                                   timeout_seconds=q.agent_timeout_seconds)
            except cp.StopStudy as exc:
                raise StopRun(f"{self.ctx.key} {name}: QA agent stopped: {exc.result.status}") from exc
            except BudgetExceeded as exc:
                raise StopRun(str(exc)) from exc
            except (AuthError, cp.CliVersionMismatch, ConfigError, IsolationError, FileNotFoundError) as exc:
                raise StopRun(f"preflight refused (QA agent): {exc}") from exc
            info.update(status=result.status, prompt_sha256=rendered.prompt_sha256)
            report_path = ws / qa_agent.REPORT_FILE
            spec_text = "\n".join(specs.values())
            issues, dropped, flagged = qa_agent.validate(
                report_path.read_text() if report_path.exists() else "", scenarios_text=scenarios,
                spec_text=spec_text, max_issues=q.agent_max_issues, issue_chars=q.agent_issue_chars,
                mode=q.agent_filter)
            info.update(issues=issues, dropped=dropped, flagged=flagged, filter=q.agent_filter)
            if issues:
                info["used"] = "qa_agent"
                return qa_agent.render(v, issues)
            info["reason"] = "no valid issue in the QA agent's report"
            return None
        finally:
            atomic_write_text(rdir / "qa-agent-report.json", json.dumps(info, indent=2, sort_keys=True))
            if ws.exists():
                shutil.rmtree(ws, ignore_errors=True)  # hidden material never outlives the call

    def _qa_phase(self, index: int, name: str) -> bool:
        """One QA fix round: the agent gets the bug report and the same per-round budget in both arms."""
        entry = self.state.cp(name)
        r = entry["qa_round"]
        if entry["infra_attempts"] >= self.cfg.design.max_attempts_per_checkpoint:
            self.state.transition(name, INVALID_RUN, error_kind="censored_infra",
                                  detail=f"{entry['infra_attempts']} infrastructure-interrupted attempts")
            return False
        rdir = self.round_dir(index, entry)
        if rdir.exists():  # an interrupted try of this round: keep it aside, start the round again
            k = 1
            while rdir.with_name(f"{rdir.name}.interrupted-{k}").exists():
                k += 1
            rdir.rename(rdir.with_name(f"{rdir.name}.interrupted-{k}"))
        rdir.mkdir(parents=True)
        prev = self.round_dir(index, entry, r - 1)
        info: dict = {}
        if not self._live:
            restore_snapshot(prev / "snapshot", self.workspace, self.assets)
            env = build_child_env(self.ctx.parent_env, self.cfg.claude.env_passthrough)
            info["resume_commands"] = run_resume_commands(self.cfg, self.workspace, env)
            info["workspace_restored"] = True
        self._live = False
        self._assert_no_leak(name, f"before QA round {r}")
        before_sha = tree_digest(self.workspace, ignore_globs=self.ignore_globs)
        report = (prev / "qa-report.txt").read_text()
        raw_spec = (self.ctx.problem.path / f"{name}.md").read_text()
        spec = prompts.prepare_spec(raw_spec, self.ctx.entry.entry_file, self.ctx.entry.entry_command)
        cctx = prompts.CheckpointContext(spec=spec, entry=self.ctx.entry, is_first_checkpoint=index == 0,
                                         checkpoint_turn_budget=self.cfg.limits.max_turns, qa_round=r)
        identity = {**{k: str(v) for k, v in self.ctx.key.as_dict().items()}, "study": self.cfg.study_id,
                    "checkpoint": name, "attempt": str(entry["submitted_attempt"]), "qa_round": str(r)}
        self.state.transition(name, QA_RUNNING, qa_round=r, workspace_sha256=before_sha, resume_from=None, **info)
        if self.ctx.key.arm == "baseline":
            rendered = prompts.render(self.cfg.prompts_dir, prompts.QA_FIX, cctx,
                                      phase_turn_budget=self.cfg.limits.max_turns, qa_report=report,
                                      qa_max_rounds=self.cfg.qa.max_rounds)
            atomic_write_text(rdir / "prompt.sha256", rendered.prompt_sha256 + "\n")
            result = self._invoke(name, entry, rendered, rdir / "implementation",
                                  {**identity, "phase": f"qa-{r}"})
        else:
            prev_ids = (json.loads((prev / "green-evidence.json").read_text())["verdict"]["all_ids"]
                        if (prev / "green-evidence.json").exists() else [])
            result = self._atdd(index, name, entry, cctx, rdir, identity, qa_report=report, previous_ids=prev_ids)
        self._assert_no_leak(name, f"after QA round {r}")
        snap_sha, skipped = take_snapshot(self.workspace, rdir / "snapshot", self.ignore_globs)
        self.state.transition(name, SUBMITTED, snapshot_sha256=snap_sha, agent_status=result.status,
                              skipped_symlinks=skipped, qa_round=r)
        self._live = True
        return True

    # -- agent phase ----------------------------------------------------------
    def _prepare_workspace(self, index: int) -> dict:
        info: dict = {}
        if not self._live:
            restore_snapshot(self._prev_snapshot(index), self.workspace, self.assets)
            if index > 0:
                env = build_child_env(self.ctx.parent_env, self.cfg.claude.env_passthrough)
                info["resume_commands"] = run_resume_commands(self.cfg, self.workspace, env)
            info["workspace_restored"] = True
        self._live = False  # until this checkpoint is submitted
        return info

    def _assert_no_leak(self, name: str, when: str) -> None:
        public = [src for src, _save in self.assets.values()]
        leaks = find_leaked_content(self.workspace, hidden_files(self.ctx.problem, name), public=public)
        if leaks:
            self.state.transition(name, INVALID_RUN, error_kind="protocol_violation", detail=f"{when}: {leaks}")
            raise IsolationBreach(f"hidden material in workspace ({when}): {leaks}")

    def _agent_phase(self, index: int, name: str) -> bool:
        entry = self.state.cp(name)
        if entry["infra_attempts"] >= self.cfg.design.max_attempts_per_checkpoint:
            self.state.transition(name, INVALID_RUN, error_kind="censored_infra",
                                  detail=f"{entry['infra_attempts']} infrastructure-interrupted attempts")
            return False
        entry["attempt"] += 1
        attempt = entry["attempt"]
        prep = self._prepare_workspace(index)
        self._assert_no_leak(name, "before agent")
        before_sha = tree_digest(self.workspace, ignore_globs=self.ignore_globs)
        self.state.transition(name, WORKSPACE_READY, workspace_sha256=before_sha, resume_from=None, **prep)

        raw_spec = (self.ctx.problem.path / f"{name}.md").read_text()
        spec = prompts.prepare_spec(raw_spec, self.ctx.entry.entry_file, self.ctx.entry.entry_command)
        cctx = prompts.CheckpointContext(spec=spec, entry=self.ctx.entry, is_first_checkpoint=index == 0,
                                         checkpoint_turn_budget=self.cfg.limits.max_turns)
        cdir = self.cp_dir(index)
        adir = cdir / f"attempt-{attempt}"
        adir.mkdir(parents=True, exist_ok=True)
        atomic_write_text(cdir / "specification.sha256", sha256_text(spec) + "\n")
        identity = {**{k: str(v) for k, v in self.ctx.key.as_dict().items()}, "study": self.cfg.study_id,
                    "checkpoint": name, "attempt": str(attempt)}

        if self.ctx.key.arm == "baseline":
            result = self._baseline(name, entry, cctx, adir, identity)
        else:
            result = self._atdd(index, name, entry, cctx, adir, identity)

        self._assert_no_leak(name, "after agent")
        snap_sha, skipped = take_snapshot(self.workspace, adir / "snapshot", self.ignore_globs)
        self.state.transition(name, SUBMITTED, submitted_attempt=attempt, snapshot_sha256=snap_sha,
                              agent_status=result.status, skipped_symlinks=skipped)
        self._live = True
        return True

    def _resume_args(self, previous: cp.ClaudeRunResult) -> dict:
        """Continue the previous call's session (same delivery only) when protocol 0.5.0 asks for it."""
        if not self.cfg.atdd.same_session:
            return {}
        if not previous.session_id:
            raise StopRun(f"{self.ctx.key}: the previous call reported no session id; cannot continue its session")
        return {"resume_session": previous.session_id, "persist_session": True,
                "previous_raw_usage": previous.raw_result_usage}

    def _continuing(self, rendered: prompts.RenderedPrompt, previous: cp.ClaudeRunResult) -> prompts.RenderedPrompt:
        """In a continued session the shared context (rules, interface, specification) is already in the
        conversation: only the phase's own block is sent."""
        if not self.cfg.atdd.same_session:
            return rendered
        block = rendered.text[len(rendered.shared_prefix):].lstrip("\n")
        return replace(rendered, text=block, prompt_sha256=sha256_text(block))

    def _invoke(self, name: str, entry: dict, prompt: prompts.RenderedPrompt, artifacts: Path, identity: dict,
                **limits) -> cp.ClaudeRunResult:
        """One model call. Every non-success path is recorded and stops the run (resume retries)."""
        atomic_write_text(artifacts.parent / f"{artifacts.name}.prompt.sha256", prompt.prompt_sha256 + "\n")
        try:
            result = self.ctx.agent.run(prompt.text, self.workspace, artifacts, identity, **limits)
        except cp.StopStudy as exc:
            status = exc.result.status
            state = INTERRUPTED_QUOTA if status in _QUOTA_LIKE else INTERRUPTED_INFRA
            if state == INTERRUPTED_INFRA:
                entry["infra_attempts"] += 1
            self.state.transition(name, state, error_kind=status, phase=identity["phase"], resume_from="agent")
            raise StopRun(f"{self.ctx.key} {name}: {status}") from exc
        except BudgetExceeded as exc:  # raised before any call
            if not entry.get("qa_round"):
                entry["attempt"] -= 1
            self.state.transition(name, QUEUED, error_kind="harness_budget", detail=str(exc), resume_from="agent")
            raise StopRun(str(exc)) from exc
        except (AuthError, cp.CliVersionMismatch, ConfigError, IsolationError, FileNotFoundError) as exc:
            if not entry.get("qa_round"):
                entry["attempt"] -= 1  # preflight refused: no model call was made
            self.state.transition(name, INTERRUPTED_INFRA, error_kind=type(exc).__name__, detail=str(exc),
                                  resume_from="agent")
            raise StopRun(f"preflight refused: {exc}") from exc
        except BaseException:  # KeyboardInterrupt / SystemExit (SIGTERM) / crash
            entry["infra_attempts"] += 1
            self.state.transition(name, INTERRUPTED_INFRA, error_kind="interrupted", phase=identity["phase"],
                                  resume_from="agent")
            raise
        if result.is_infra_censored:
            entry["infra_attempts"] += 1
            self.state.transition(name, INTERRUPTED_INFRA, error_kind=result.status, phase=identity["phase"],
                                  resume_from="agent")
            raise StopRun(f"{self.ctx.key} {name}: infrastructure failure {result.status}")
        return result

    # -- arm A ------------------------------------------------------------------
    def _baseline(self, name, entry, cctx, adir, identity) -> cp.ClaudeRunResult:
        rendered = prompts.render(self.cfg.prompts_dir, prompts.BASELINE, cctx)
        atomic_write_text(adir / "prompt.sha256", rendered.prompt_sha256 + "\n")
        self.state.transition(name, BASELINE_RUNNING, prompt_sha256=rendered.prompt_sha256)
        return self._invoke(name, entry, rendered, adir / "implementation", {**identity, "phase": "baseline"})

    # -- arm B ------------------------------------------------------------------
    def phase_budgets(self) -> tuple[int, float]:
        """TEST-phase caps: share of the per-checkpoint turns and wall clock (at least 1 turn left)."""
        total_turns = self.cfg.limits.max_turns
        test_turns = min(max(1, int(total_turns * self.cfg.atdd.test_phase_share)), max(1, total_turns - 1))
        return test_turns, self.cfg.limits.invocation_timeout_seconds * self.cfg.atdd.test_phase_share

    def _previous_suite_ids(self, index: int) -> list[str]:
        if index == 0:
            return []
        path = self.final_dir(index - 1) / "green-evidence.json"
        return json.loads(path.read_text())["verdict"]["all_ids"] if path.exists() else []

    def _production_files(self) -> dict[str, str]:
        return acc.production_files(self.workspace, self.cfg.atdd.acceptance_dir)

    def _atdd(self, index, name, entry, cctx, adir, identity, *, qa_report: str | None = None,
              previous_ids: list[str] | None = None) -> cp.ClaudeRunResult:
        adir_ = self.cfg.atdd.acceptance_dir
        runner = self.ctx.acceptance
        if runner is None:
            raise ConfigError("the atdd arm needs an AcceptanceRunner")
        test_turns, test_timeout = self.phase_budgets()
        total_turns, total_timeout = self.cfg.limits.max_turns, self.cfg.limits.invocation_timeout_seconds

        # ---- TEST phase: pre-change code frozen, tests only
        acc.freeze(self.workspace, adir / "pre-test")
        production_before_files = self._production_files()
        production_before = sha256_text(json.dumps(production_before_files, sort_keys=True))
        tests_before = acc.analyze_tests(self.workspace, adir_)
        a = self.cfg.atdd
        common = dict(gate_runs=a.gate_runs, python_version=a.python_version,
                      test_time_limit=a.per_test_timeout_seconds, suite_time_limit=a.test_run_timeout_seconds)
        if qa_report is not None:
            common.update(qa_report=qa_report, qa_max_rounds=self.cfg.qa.max_rounds)
        test_kind = prompts.ATDD_QA_TEST if qa_report is not None else prompts.ATDD_TEST
        impl_kind = prompts.ATDD_QA_IMPLEMENT if qa_report is not None else prompts.ATDD_IMPLEMENT
        phase_tag = f"qa-{cctx.qa_round}-" if qa_report is not None else ""
        test_prompt = prompts.render(self.cfg.prompts_dir, test_kind, cctx, phase_turn_budget=test_turns, **common)
        self.state.transition(name, TEST_RUNNING, test_prompt_sha256=test_prompt.prompt_sha256,
                              phase_turn_budget=test_turns)
        same = self.cfg.atdd.same_session  # protocol 0.5.0: TEST, IMPLEMENT and repairs in one session
        test_result = self._invoke(name, entry, test_prompt, adir / "test-phase",
                                   {**identity, "phase": f"{phase_tag}atdd-test"},
                                   max_turns=test_turns, timeout_seconds=test_timeout,
                                   **({"persist_session": True} if same else {}))

        # ---- allowlist: everything outside tests/acceptance is reverted, whatever the model claims
        diff = acc.enforce_test_phase_allowlist(self.workspace, adir / "pre-test", adir_)
        mismatch = acc.production_mismatch(production_before_files, self._production_files())
        if mismatch:  # revert did not restore the frozen state: never continue on a doubtful base
            entry["infra_attempts"] += 1
            self.state.transition(name, INTERRUPTED_INFRA, error_kind="revert_mismatch", detail=mismatch,
                                  resume_from="agent")
            raise StopRun(f"{self.ctx.key} {name}: production code differs from the pre-test state after "
                          f"revert: {mismatch}")
        self.state.transition(name, TEST_DIFF_VALIDATED, changed_production=diff["changed_production"],
                              reverted=len(diff["reverted_added"] + diff["reverted_modified"] + diff["reverted_deleted"]))
        self._assert_no_leak(name, "after test phase")

        # ---- RED: harness runs the cumulative suite against the pre-change code (sandboxed copy)
        tests_after_test = acc.analyze_tests(self.workspace, adir_)
        red_runs = [runner.run(self.workspace, adir / ("red" if k == 0 else f"red-{k + 1}"), adir_)
                    for k in range(self.cfg.atdd.gate_runs)]
        red_run = acc.representative_run(red_runs)  # a timed-out run is the one to describe
        if any(r.status == "runner_error" for r in red_runs):
            self._acceptance_infra(name, entry, red_runs)
        prev_ids = previous_ids if previous_ids is not None else self._previous_suite_ids(index)
        verdict = acc.red_determinism(acc.red_verdict(red_run, prev_ids), red_runs)
        summary = acc.red_summary(verdict, red_run)
        reverted = diff["reverted_added"] + diff["reverted_modified"] + diff["reverted_deleted"]
        if reverted:  # in a continued session the agent remembers these edits: say they are gone
            summary += (f"\nThe harness reverted {len(reverted)} change(s) made outside tests/acceptance/ during "
                        "the test phase: " + ", ".join(sorted(reverted)[:10]) + ("…" if len(reverted) > 10 else "") + ".")
        red_evidence = {
            "verdict": verdict, "run": red_run.to_dict(), "test_phase_diff": diff,
            "production_sha256": production_before,
            "test_phase_modified_existing": acc.weakening_flags(tests_before, tests_after_test),
            "test_phase_agent_status": test_result.status, "red_summary": summary,
            "agent_explanation": _final_text(test_result),
        }
        atomic_write_text(adir / "red-evidence.json", json.dumps(red_evidence, indent=2, sort_keys=True))
        if (self.workspace / adir_).is_dir():  # tests as handed to IMPLEMENT, for intent review
            shutil.copytree(self.workspace / adir_, adir / "frozen-tests")
        self.state.transition(name, RED_VERIFIED, red_status=verdict["red_status"])

        # ---- IMPLEMENT: remaining budget (unused TEST turns/time carry over)
        used_turns = min(test_result.num_turns if test_result.num_turns is not None else test_turns, test_turns)
        used_wall = min(test_result.wall_seconds or test_timeout, test_timeout)
        impl_turns = max(1, total_turns - used_turns)
        impl_timeout = max(1.0, total_timeout - used_wall)
        impl_prompt = prompts.render(self.cfg.prompts_dir, impl_kind, cctx,
                                     phase_turn_budget=impl_turns, red_summary=summary, **common)
        self._assert_no_leak(name, "before implement phase")
        self.state.transition(name, IMPLEMENT_RUNNING, prompt_sha256=impl_prompt.prompt_sha256,
                              phase_turn_budget=impl_turns)
        last = self._invoke(name, entry, self._continuing(impl_prompt, test_result), adir / "implementation",
                            {**identity, "phase": f"{phase_tag}atdd-implement"},
                            max_turns=impl_turns, timeout_seconds=impl_timeout, **self._resume_args(test_result))
        cap_turns, cap_wall = impl_turns, impl_timeout

        # ---- deterministic GREEN gate: exit code 0 in every repeated run, identical results.
        # While RED and budget remains, IMPLEMENT continues with the harness's failure report.
        rounds, gates = 0, []
        while True:
            used_turns += min(last.num_turns if last.num_turns is not None else cap_turns, cap_turns)
            used_wall += min(last.wall_seconds or cap_wall, cap_wall)
            self._assert_no_leak(name, f"after implementation round {rounds}")
            runs = [runner.run(self.workspace, adir / f"gate-{rounds}-{k + 1}", adir_)
                    for k in range(self.cfg.atdd.gate_runs)]
            gate = acc.gate_verdict(runs)
            if gate["gate"] == acc.GATE_INFRA:
                self._acceptance_infra(name, entry, runs)
            gates.append({"round": rounds, **{k: v for k, v in gate.items() if k != "stats"},
                          "tests": gate["stats"]["tests"], "failed": gate["stats"]["failed"]})
            remaining_turns = total_turns - used_turns
            remaining_wall = total_timeout - used_wall
            if gate["green"]:
                stop_reason = "green"
                break
            if rounds >= self.cfg.atdd.max_repair_rounds:
                stop_reason = "max_repair_rounds"
                break
            if remaining_turns < 1 or remaining_wall < self.cfg.atdd.min_repair_seconds:
                stop_reason = "budget_exhausted"
                break
            rounds += 1
            report = acc.gate_report(gate, acc.representative_run(runs),
                                     command=prompts.DEFAULT_ACCEPTANCE_TEST_COMMAND)
            repair_prompt = prompts.render(self.cfg.prompts_dir, prompts.ATDD_REPAIR, cctx,
                                           phase_turn_budget=remaining_turns, gate_report=report,
                                           **{k: v for k, v in common.items() if not k.startswith("qa_")})
            self.state.transition(name, REPAIR_RUNNING, prompt_sha256=repair_prompt.prompt_sha256, round=rounds,
                                  gate=gate["gate"], phase_turn_budget=remaining_turns)
            cap_turns, cap_wall = remaining_turns, remaining_wall
            last = self._invoke(name, entry, self._continuing(repair_prompt, last), adir / f"repair-{rounds}",
                                {**identity, "phase": f"{phase_tag}atdd-repair-{rounds}"},
                                max_turns=remaining_turns, timeout_seconds=remaining_wall,
                                **self._resume_args(last))

        tests_final = acc.analyze_tests(self.workspace, adir_)
        flags = acc.weakening_flags(tests_after_test, tests_final)
        verdict = {**gate["stats"], "green_status": gate["gate"], "gate": gate["gate"], "green": gate["green"],
                   "deterministic": gate["deterministic"], "flaky_ids": gate["flaky_ids"],
                   "exit_codes": gate["exit_codes"], "repair_rounds": rounds, "stop_reason": stop_reason}
        green_evidence = {"verdict": verdict, "run": runs[0].to_dict(), "gate_history": gates,
                          "weakening_flags": flags, "suite_stats": acc.suite_stats(tests_final),
                          "budget": {"total_turns": total_turns, "turns_used": used_turns,
                                     "test_turn_cap": test_turns, "test_turns_used": test_result.num_turns,
                                     "implement_turn_budget": impl_turns, "total_timeout": total_timeout,
                                     "wall_used": round(used_wall, 1)}}
        atomic_write_text(adir / "green-evidence.json", json.dumps(green_evidence, indent=2, sort_keys=True))
        self.state.transition(name, GREEN_RECORDED, green_status=gate["gate"], repair_rounds=rounds,
                              stop_reason=stop_reason, weakening_flags=len(flags))
        return last

    def _acceptance_infra(self, name: str, entry: dict, runs) -> None:
        detail = next((r.detail for r in runs if r.status == "runner_error"), None)
        entry["infra_attempts"] += 1
        self.state.transition(name, INTERRUPTED_INFRA, error_kind="acceptance_runner_error", detail=detail,
                              resume_from="agent")
        raise StopRun(f"{self.ctx.key} {name}: acceptance runner failed: {detail}")

    # -- evaluation phase ---------------------------------------------------------
    def _evaluation_phase(self, index: int, name: str) -> None:
        entry = self.state.cp(name)
        adir = self.round_dir(index, entry)
        self.state.transition(name, OFFICIAL_EVALUATING, resume_from=None)
        result = self.ctx.evaluator.evaluate(adir / "snapshot", self.ctx.problem.name, name, adir / "official-eval")
        atomic_write_text(adir / "official-eval.json", json.dumps(result.to_dict(), indent=2, sort_keys=True))
        if result.status != EVAL_OK:
            # An evaluation that keeps failing on the same delivery must not loop forever on resume.
            entry["eval_failures"] = entry.get("eval_failures", 0) + 1
            if entry["eval_failures"] > self.cfg.design.max_attempts_per_checkpoint:
                self.state.transition(name, INVALID_RUN, error_kind="censored_evaluation",
                                      detail=f"{entry['eval_failures']} failed official evaluations of the same "
                                             f"delivery; last: {result.error_detail}")
                raise StopRun(f"{self.ctx.key} {name}: official evaluation failed {entry['eval_failures']} times "
                              f"({result.error_detail}); checkpoint censored, the run can resume")
            self.state.transition(name, INTERRUPTED_INFRA, error_kind=result.status, detail=result.error_detail,
                                  resume_from="evaluation")
            raise StopRun(f"{self.ctx.key} {name}: official evaluation failed: {result.error_detail}")
        entry["eval_failures"] = 0
        self.state.transition(name, METRICS_RECORDED)

    # -- records ------------------------------------------------------------------
    def _round_invocations(self, rdir: Path) -> list[dict]:
        """Every model call of one delivery (B: TEST, IMPLEMENT and each gate repair)."""
        if self.ctx.key.arm != "atdd":
            return [json.loads((rdir / "implementation" / "invocation.json").read_text())]
        repairs = sorted(rdir.glob("repair-*/invocation.json"), key=lambda p: int(p.parent.name.split("-")[1]))
        return [json.loads((rdir / "test-phase" / "invocation.json").read_text()),
                json.loads((rdir / "implementation" / "invocation.json").read_text()),
                *(json.loads(p.read_text()) for p in repairs)]

    @staticmethod
    def _qa_agent_fields(rounds: list[Path]) -> dict:
        invs = [json.loads((r / "qa-agent" / "invocation.json").read_text()) for r in rounds
                if (r / "qa-agent" / "invocation.json").exists()]
        reports = [json.loads((r / "qa-agent-report.json").read_text()) for r in rounds
                   if (r / "qa-agent-report.json").exists()]
        cost = [i.get("estimated_api_equivalent_usd") for i in invs]
        return {"qa_agent_calls": len(invs),
                "qa_agent_cost_usd": None if any(c is None for c in cost) else round(sum(cost), 6),
                "qa_agent_reports_used": sum(1 for r in reports if r.get("used") == "qa_agent"),
                "qa_agent_issues_dropped": sum(len(r.get("dropped") or []) for r in reports),
                "qa_agent_issues_flagged": sum(len(r.get("flagged") or []) for r in reports)}

    def _record(self, index: int, name: str) -> None:
        entry = self.state.cp(name)
        cdir = self.cp_dir(index)
        adir = cdir / f"attempt-{entry['submitted_attempt']}"
        final_round = entry.get("final_qa_round", entry.get("qa_round", 0))
        rounds = [self.round_dir(index, entry, r) for r in range(final_round + 1)]
        inv = json.loads((adir / "implementation" / "invocation.json").read_text())
        first_ev = OfficialResult(**json.loads((adir / "official-eval.json").read_text()))
        ev = OfficialResult(**json.loads((rounds[-1] / "official-eval.json").read_text()))
        hist: dict = {}
        for h in entry["history"]:  # the FIRST delivery's transitions (QA rounds repeat some states)
            hist.setdefault(h["state"], h)
        last_submit = [h for h in entry["history"] if h["state"] == SUBMITTED][-1]
        atdd = self.ctx.key.arm == "atdd"
        per_round = [self._round_invocations(r) for r in rounds]
        invocations = [i for group in per_round for i in group]  # cost includes EVERY call (plan §2.4)
        sum_of = lambda invs, k: (None if any(i.get(k) is None for i in invs)  # noqa: E731
                                  else sum(i[k] for i in invs))
        total = lambda k: sum_of(invocations, k)  # noqa: E731
        verdicts = [json.loads((r / "qa-verdict.json").read_text()) if (r / "qa-verdict.json").exists() else None
                    for r in rounds]
        accepted = verdicts[-1]["accepted"] if self.cfg.qa.enabled and verdicts[-1] is not None else None
        qa_fields = {
            "qa_enabled": self.cfg.qa.enabled, "qa_rounds": final_round, "qa_accepted": accepted,
            "qa_accepted_round": final_round if accepted else None,
            "qa_required_tests": verdicts[-1]["required"] if verdicts[-1] else None,
            "qa_passed_tests": verdicts[-1]["passed"] if verdicts[-1] else None,
            "first_pass_strict": first_ev.official_strict_pass,
            "first_pass_strict_pass_rate": first_ev.strict_pass_rate,
            "first_pass_accepted": verdicts[0]["accepted"] if verdicts[0] else None,
            "cost_by_round_usd": [sum_of(g, "estimated_api_equivalent_usd") for g in per_round],
            "turns_by_round": [sum_of(g, "num_turns") for g in per_round],
            "final_artifacts_dir": rounds[-1].relative_to(cdir).as_posix(),
            # Protocol 0.7.0: the QA engineer's calls, never part of the developer's cost fields above.
            **self._qa_agent_fields(rounds),
        }
        inv_first = per_round[0]
        atdd_fields = {"red_status": None, "green_status": None, "atdd_protocol_violation": None}
        if atdd:
            red = json.loads((adir / "red-evidence.json").read_text())
            green = json.loads((adir / "green-evidence.json").read_text())
            test_inv = inv_first[0]
            turns = sum_of(inv_first, "num_turns")
            atdd_fields = {
                "red_status": red["verdict"]["red_status"], "red_valid": red["verdict"]["red_valid"],
                "green_status": green["verdict"]["green_status"],
                "green_gate_passed": bool(green["verdict"].get("green")),
                "repair_rounds": green["verdict"].get("repair_rounds"),
                "gate_stop_reason": green["verdict"].get("stop_reason"),
                "red_deterministic": red["verdict"].get("red_deterministic"),
                "atdd_protocol_violation": bool(red["test_phase_diff"]["changed_production"]),
                "denied_protected_reads": sum(len(i.get("protected_path_references") or []) for i in invocations),
                "test_phase_changed_production": red["test_phase_diff"]["changed_production"],
                "tests_weakened": bool(green["weakening_flags"] or red["test_phase_modified_existing"]),
                "weakening_flags": len(green["weakening_flags"]),
                "test_phase_modified_existing": len(red["test_phase_modified_existing"]),
                "new_acceptance_tests": red["verdict"]["new_tests"],
                "acceptance_tests_run": green["verdict"]["tests"],
                "acceptance_tests_passed": green["verdict"]["passed"],
                "acceptance_test_functions": green["suite_stats"]["acceptance_test_functions"],
                "assertion_count": green["suite_stats"]["assertion_count"],
                "test_phase_agent_status": test_inv.get("status"),
                "test_phase_turns": test_inv.get("num_turns"),
                "test_phase_turn_fraction": (test_inv["num_turns"] / turns
                                             if turns and test_inv.get("num_turns") is not None else None),
                "test_phase_estimated_api_equivalent_usd": test_inv.get("estimated_api_equivalent_usd"),
                "test_prompt_sha256": hist[TEST_RUNNING]["test_prompt_sha256"],
                "same_session": bool(inv_first[1].get("resumed_session")),
            }
        prompt_sha = hist[IMPLEMENT_RUNNING if atdd else BASELINE_RUNNING]["prompt_sha256"]
        record = {
            "study_id": self.cfg.study_id, "problem_id": self.ctx.key.problem, "arm": self.ctx.key.arm,
            "repetition_id": self.ctx.key.repetition, "checkpoint_index": index + 1, "checkpoint_name": name,
            "status": "complete", "protocol_version": self.ctx.invariants["protocol_version"],
            "model_id": self.ctx.invariants["model"], "claude_cli_version": inv.get("cli_version"),
            "account_fingerprints": sorted({str(i.get("account_fingerprint_observed")) for i in invocations}),
            "runner_git_sha": self.ctx.invariants["runner_git_sha"],
            "problems_git_sha": self.ctx.invariants["problems_git_sha"],
            "problems_tree_sha256": self.ctx.invariants.get("problems_tree_sha256"),
            "ticket_id": (self.ctx.problem.tickets.get(name) or {}).get("id"),
            "ticket_type": (self.ctx.problem.tickets.get(name) or {}).get("type"),
            "prompt_sha256": prompt_sha,
            "prompt_set_sha256": self.ctx.invariants["prompt_set_sha256"],
            "specification_sha256": (cdir / "specification.sha256").read_text().strip(),
            "before_snapshot_sha256": hist[WORKSPACE_READY]["workspace_sha256"],
            "after_snapshot_sha256": last_submit["snapshot_sha256"],
            "first_snapshot_sha256": hist[SUBMITTED]["snapshot_sha256"],
            "attempts": entry["attempt"], "agent_status": hist[SUBMITTED]["agent_status"],
            **atdd_fields,
            **qa_fields,
            "official_core_pass": ev.official_core_pass, "official_isolated_pass": ev.official_isolated_pass,
            "official_strict_pass": ev.official_strict_pass, "regression_failures": ev.regression_failures,
            "strict_pass_rate": ev.strict_pass_rate, "isolated_pass_rate": ev.isolated_pass_rate,
            "core_pass_rate": ev.core_pass_rate, "pass_counts": ev.pass_counts, "total_counts": ev.total_counts,
            "input_tokens": total("input_tokens"), "output_tokens": total("output_tokens"),
            "cache_read_tokens": total("cache_read_tokens"), "cache_creation_tokens": total("cache_creation_tokens"),
            "estimated_api_equivalent_usd": total("estimated_api_equivalent_usd"),
            "wall_seconds": total("wall_seconds"), "total_turns": total("num_turns"),
            "invocations": len(invocations),
            "protected_path_references": sum(len(i.get("protected_path_references") or []) for i in invocations),
            "harness_git_sha": self.ctx.harness_git_sha,
            "parallel_workers": self.ctx.parallel_workers,
            "waivers_active": bool((self.ctx.invariants.get("waivers") or {}).get("allow_nested_claude_session")
                                   or (self.ctx.invariants.get("waivers") or {}).get("tolerated_parent_env_vars")),
            "erosion": None, "verbosity": None,  # P4: scb-check on test-stripped snapshot, both arms
            "error_kind": None,
        }
        atomic_write_text(cdir / "checkpoint-record.json", json.dumps(record, indent=2, sort_keys=True))
        self.state.transition(name, COMPLETE)

    def _write_summary(self) -> None:
        records = [json.loads((self.cp_dir(i) / "checkpoint-record.json").read_text())
                   for i in range(len(self.checkpoints))]
        summary = {**self.ctx.key.as_dict(), "status": "complete", "checkpoints": len(records),
                   "strict_passed": sum(bool(r["official_strict_pass"]) for r in records),
                   "all_strict": all(r["official_strict_pass"] for r in records)}
        atomic_write_text(self.dir / "trajectory-summary.json", json.dumps(summary, indent=2, sort_keys=True))


def _final_text(result: cp.ClaudeRunResult, limit: int = 4000) -> str | None:
    """The agent's own RED/already-satisfied explanation (final result text), bounded."""
    try:
        for line in reversed(Path(result.stdout_path).read_text().splitlines()):
            obj = json.loads(line) if line.startswith("{") else None
            if isinstance(obj, dict) and obj.get("type") == "result":
                return str(obj.get("result") or "")[:limit]
    except (OSError, ValueError):
        pass
    return None


# --------------------------------------------------------------------------- export

def export_results(cfg: StudyConfig) -> Path:
    """Regenerate ``results.jsonl`` from the frozen per-checkpoint records (idempotent)."""
    root = study_dir(cfg)
    rows = [json.loads(p.read_text()) for p in sorted(root.glob("*/*/rep-*/checkpoint-*/checkpoint-record.json"))]
    rows.sort(key=lambda r: (r["problem_id"], r["arm"], r["repetition_id"], r["checkpoint_index"]))
    out = root / "results.jsonl"
    atomic_write_text(out, "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
    return out


AgentFactory = Callable[[tuple[Path, ...]], AgentBackend]
