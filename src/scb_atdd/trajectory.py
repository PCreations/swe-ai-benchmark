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

Hidden-evaluator output is written only under ``runs/`` and is never an input
of prompt rendering (``prompts.render`` takes no evaluation argument).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import shutil
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Protocol

import yaml

from scb_atdd import claude_print as cp
from scb_atdd import prompts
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
SUBMITTED = "SUBMITTED"
OFFICIAL_EVALUATING = "OFFICIAL_EVALUATING"
METRICS_RECORDED = "METRICS_RECORDED"
COMPLETE = "COMPLETE"
INTERRUPTED_INFRA = "INTERRUPTED_INFRA"
INTERRUPTED_QUOTA = "INTERRUPTED_QUOTA"
INVALID_RUN = "INVALID_RUN"

_PRE_SUBMISSION = {QUEUED, WORKSPACE_READY, BASELINE_RUNNING}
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

class StateStore:
    def __init__(self, path: Path) -> None:
        self.path = path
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


def active_workspace(cfg: StudyConfig) -> Path:
    return cfg.workspaces_dir / cfg.study_id / "active"


def other_workspace_paths(cfg: StudyConfig) -> list[Path]:
    """Everything under workspaces_dir except the active workspace and its ancestors."""
    active = active_workspace(cfg)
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


class TrajectoryRunner:
    def __init__(self, ctx: TrajectoryContext) -> None:
        if ctx.key.arm != "baseline":
            raise NotImplementedError(f"arm {ctx.key.arm!r} lands in milestone P3")
        self.ctx = ctx
        self.cfg = ctx.cfg
        self.dir = trajectory_dir(ctx.cfg, ctx.key)
        self.workspace = active_workspace(ctx.cfg)
        self.state = StateStore(self.dir / "state.json")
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

    def _prev_snapshot(self, index: int) -> Path | None:
        if index == 0:
            return None
        prev = self.state.cp(self.checkpoints[index - 1])
        return self.cp_dir(index - 1) / f"attempt-{prev['submitted_attempt']}" / "snapshot"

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
            if not self._agent_phase(index, name):
                return False
        entry = self.state.cp(name)
        if entry["state"] in (SUBMITTED, OFFICIAL_EVALUATING) or entry.get("resume_from") == "evaluation":
            self._evaluation_phase(index, name)
        if self.state.cp(name)["state"] == METRICS_RECORDED:
            self._record(index, name)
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
        rendered = prompts.render(self.cfg.prompts_dir, prompts.BASELINE, prompts.CheckpointContext(
            spec=spec, entry=self.ctx.entry, is_first_checkpoint=index == 0,
            checkpoint_turn_budget=self.cfg.limits.max_turns))
        cdir = self.cp_dir(index)
        adir = cdir / f"attempt-{attempt}"
        adir.mkdir(parents=True, exist_ok=True)
        atomic_write_text(cdir / "specification.sha256", sha256_text(spec) + "\n")
        atomic_write_text(adir / "prompt.sha256", rendered.prompt_sha256 + "\n")
        identity = {**{k: str(v) for k, v in self.ctx.key.as_dict().items()}, "study": self.cfg.study_id,
                    "checkpoint": name, "attempt": str(attempt), "phase": "baseline"}

        self.state.transition(name, BASELINE_RUNNING, prompt_sha256=rendered.prompt_sha256)
        try:
            result = self.ctx.agent.run(rendered.text, self.workspace, adir / "implementation", identity)
        except cp.StopStudy as exc:
            status = exc.result.status
            state = INTERRUPTED_QUOTA if status in _QUOTA_LIKE else INTERRUPTED_INFRA
            if state == INTERRUPTED_INFRA:
                entry["infra_attempts"] += 1
            self.state.transition(name, state, error_kind=status, resume_from="agent")
            raise StopRun(f"{self.ctx.key} {name}: {status}") from exc
        except BudgetExceeded as exc:  # raised before any call: nothing happened
            entry["attempt"] -= 1
            self.state.transition(name, QUEUED, error_kind="harness_budget", detail=str(exc), resume_from="agent")
            raise StopRun(str(exc)) from exc
        except (AuthError, cp.CliVersionMismatch, ConfigError, IsolationError, FileNotFoundError) as exc:
            entry["attempt"] -= 1  # preflight refused: no model call was made
            self.state.transition(name, INTERRUPTED_INFRA, error_kind=type(exc).__name__, detail=str(exc),
                                  resume_from="agent")
            raise StopRun(f"preflight refused: {exc}") from exc
        except BaseException:  # KeyboardInterrupt / SystemExit (SIGTERM) / crash
            entry["infra_attempts"] += 1
            self.state.transition(name, INTERRUPTED_INFRA, error_kind="interrupted", resume_from="agent")
            raise

        if result.is_infra_censored:
            entry["infra_attempts"] += 1
            self.state.transition(name, INTERRUPTED_INFRA, error_kind=result.status, resume_from="agent")
            raise StopRun(f"{self.ctx.key} {name}: infrastructure failure {result.status}")

        self._assert_no_leak(name, "after agent")
        snap_sha, skipped = take_snapshot(self.workspace, adir / "snapshot", self.ignore_globs)
        self.state.transition(name, SUBMITTED, submitted_attempt=attempt, snapshot_sha256=snap_sha,
                              agent_status=result.status, skipped_symlinks=skipped)
        self._live = True
        return True

    # -- evaluation phase ---------------------------------------------------------
    def _evaluation_phase(self, index: int, name: str) -> None:
        entry = self.state.cp(name)
        adir = self.cp_dir(index) / f"attempt-{entry['submitted_attempt']}"
        self.state.transition(name, OFFICIAL_EVALUATING, resume_from=None)
        result = self.ctx.evaluator.evaluate(adir / "snapshot", self.ctx.problem.name, name, adir / "official-eval")
        atomic_write_text(adir / "official-eval.json", json.dumps(result.to_dict(), indent=2, sort_keys=True))
        if result.status != EVAL_OK:
            self.state.transition(name, INTERRUPTED_INFRA, error_kind=result.status, detail=result.error_detail,
                                  resume_from="evaluation")
            raise StopRun(f"{self.ctx.key} {name}: official evaluation failed: {result.error_detail}")
        self.state.transition(name, METRICS_RECORDED)

    # -- records ------------------------------------------------------------------
    def _record(self, index: int, name: str) -> None:
        entry = self.state.cp(name)
        cdir = self.cp_dir(index)
        adir = cdir / f"attempt-{entry['submitted_attempt']}"
        inv = json.loads((adir / "implementation" / "invocation.json").read_text())
        ev = OfficialResult(**json.loads((adir / "official-eval.json").read_text()))
        hist = {h["state"]: h for h in entry["history"]}
        inv_invocations = [inv]  # baseline: one invocation per checkpoint (B will aggregate two)
        total = lambda k: (None if any(i.get(k) is None for i in inv_invocations)  # noqa: E731
                           else sum(i[k] for i in inv_invocations))
        record = {
            "study_id": self.cfg.study_id, "problem_id": self.ctx.key.problem, "arm": self.ctx.key.arm,
            "repetition_id": self.ctx.key.repetition, "checkpoint_index": index + 1, "checkpoint_name": name,
            "status": "complete", "protocol_version": self.ctx.invariants["protocol_version"],
            "model_id": self.ctx.invariants["model"], "claude_cli_version": inv.get("cli_version"),
            "runner_git_sha": self.ctx.invariants["runner_git_sha"],
            "problems_git_sha": self.ctx.invariants["problems_git_sha"],
            "prompt_sha256": hist[BASELINE_RUNNING]["prompt_sha256"],
            "prompt_set_sha256": self.ctx.invariants["prompt_set_sha256"],
            "specification_sha256": (cdir / "specification.sha256").read_text().strip(),
            "before_snapshot_sha256": hist[WORKSPACE_READY]["workspace_sha256"],
            "after_snapshot_sha256": hist[SUBMITTED]["snapshot_sha256"],
            "attempts": entry["attempt"], "agent_status": hist[SUBMITTED]["agent_status"],
            "red_status": None, "green_status": None, "atdd_protocol_violation": None,
            "official_core_pass": ev.official_core_pass, "official_isolated_pass": ev.official_isolated_pass,
            "official_strict_pass": ev.official_strict_pass, "regression_failures": ev.regression_failures,
            "strict_pass_rate": ev.strict_pass_rate, "isolated_pass_rate": ev.isolated_pass_rate,
            "core_pass_rate": ev.core_pass_rate, "pass_counts": ev.pass_counts, "total_counts": ev.total_counts,
            "input_tokens": total("input_tokens"), "output_tokens": total("output_tokens"),
            "cache_read_tokens": total("cache_read_tokens"), "cache_creation_tokens": total("cache_creation_tokens"),
            "estimated_api_equivalent_usd": total("estimated_api_equivalent_usd"),
            "wall_seconds": total("wall_seconds"), "total_turns": total("num_turns"),
            "invocations": len(inv_invocations),
            "protected_path_references": sum(len(i.get("protected_path_references") or []) for i in inv_invocations),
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
