"""Study configuration: loading, defaults and validation.

Relative paths in a config file are resolved against the *project root*,
defined as the parent of the directory that contains the config file
(``configs/pilot.yaml`` -> repository root).
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from collections.abc import Mapping
from typing import Any

import yaml


class ConfigError(ValueError):
    """Raised for invalid or unsafe configuration."""


# Flags that must never reach the claude CLI. Each one either breaks the
# subscription-only guarantee, changes the model behind our back, reuses
# conversational context across invocations, or disables permission checks.
FORBIDDEN_CLI_FLAGS: dict[str, str] = {
    "--bare": "disables OAuth/keychain auth; requires an API key",
    "--dangerously-skip-permissions": "disables permission checks",
    "--allow-dangerously-skip-permissions": "enables bypassing permission checks",
    "--fallback-model": "silently switches models; arms must use one pinned model",
    "--continue": "reuses a previous conversation",
    "-c": "reuses a previous conversation",
    "--resume": "reuses a previous conversation",
    "-r": "reuses a previous conversation",
    "--fork-session": "reuses a previous conversation",
    "--betas": "beta headers apply to API-key users only",
    "--max-budget-usd": "per-call budgets are enforced by the harness, identically for both arms",
}
FORBIDDEN_PERMISSION_MODES = frozenset({"bypassPermissions"})
DEFAULT_TOOLS = ("Bash", "Read", "Edit", "Write", "Glob", "Grep", "TodoWrite")
ALWAYS_DISALLOWED_TOOLS = ("WebFetch", "WebSearch")


@dataclass
class ClaudeSettings:
    binary: str = "claude"
    # Exact CLI version, e.g. "2.1.316". None = not pinned (doctor fails).
    cli_version: str | None = None
    # Full model identifier available through the subscription. None = not pinned.
    model: str | None = None
    effort: str | None = "medium"
    # `claude auth status --json` authMethod values accepted as a subscription
    # session. Anything else fails closed (see docs/security.md).
    accepted_auth_methods: list[str] = field(default_factory=lambda: ["claude.ai"])
    # The account (a hash of the identity fields of `claude auth status`) is frozen at the study's
    # first call and checked before every call. Without identity fields, calls are refused unless
    # this is false (then the account cannot be verified; diagnostic runs only).
    require_account_identity: bool = True
    # Dedicated Claude Code config directory for the bench (e.g. "~/.claude-scb"): its own login,
    # separate from your everyday account in ~/.claude. Forced as CLAUDE_CONFIG_DIR for every
    # claude process the harness starts, and protected from the agents. None = default login.
    config_dir: str | None = None
    output_format: str = "stream-json"  # stream-json keeps a tool trace
    prompt_via: str = "stdin"  # "stdin" or "argv"
    restricted: bool = True  # --restricted: ignore user/project/local settings files
    safe_mode: bool = True  # --safe-mode: no CLAUDE.md, plugins, hooks, skills
    permission_mode: str = "dontAsk"
    tools: list[str] = field(default_factory=lambda: list(DEFAULT_TOOLS))
    disallowed_tools: list[str] = field(default_factory=lambda: list(ALWAYS_DISALLOWED_TOOLS))
    extra_args: list[str] = field(default_factory=list)
    # Non-secret environment variables passed through to claude (proxies, CA
    # bundles). Billing/provider variables are always stripped regardless.
    env_passthrough: list[str] = field(
        default_factory=lambda: [
            "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy",
            "no_proxy", "SSL_CERT_FILE", "NODE_EXTRA_CA_CERTS",
        ]
    )


@dataclass
class Limits:
    invocation_timeout_seconds: float = 3600.0
    kill_grace_seconds: float = 10.0
    max_turns: int = 60


@dataclass
class Safeguards:
    """Harness-side caps. Internal safety nets, not a view of remaining quota."""

    max_total_calls: int = 0  # 0 = no model calls allowed at all
    max_total_estimated_api_equivalent_usd: float | None = None
    daily_call_limit: int | None = None


@dataclass
class SandboxSettings:
    enabled: bool = True
    network_allowed_domains: list[str] = field(
        default_factory=lambda: ["pypi.org", "files.pythonhosted.org"]
    )
    extra_deny_read: list[str] = field(default_factory=list)


@dataclass
class Paths:
    upstream_dir: Path = Path("upstream")
    runs_dir: Path = Path("runs")
    # Agent workspaces live OUTSIDE the project tree so that no relative path
    # from a workspace leads to upstream/ or runs/.
    workspaces_dir: Path = Path("~/scb-atdd-work")
    upstream_lock: Path = Path("configs/upstream.lock.yaml")
    # Long-horizon studies (protocol 0.8.0): a problem root kept in this repository (extended problems)
    # instead of upstream/scb-problems, pinned by a content hash in `problems_lock`. Both or neither.
    problems_dir: str | None = None
    problems_lock: str | None = None


ARMS = ("baseline", "atdd")


@dataclass
class Design:
    """Experimental design. Fix before any comparative run (preregistration)."""

    problems: list[str] = field(default_factory=lambda: ["file_backup"])
    arms: list[str] = field(default_factory=lambda: ["baseline"])
    repetitions: int = 1
    run_order_seed: int = 20261102  # randomizes run order, NOT the model's RNG
    # Truncate every trajectory to its first N checkpoints (smoke tests only).
    checkpoints_limit: int | None = None
    # A crashed/interrupted invocation is retried on a reset workspace at most
    # this many times in total; afterwards the checkpoint is INVALID_RUN.
    max_attempts_per_checkpoint: int = 2
    # Refuse to run unless every scheduled checkpoint was calibrated (`scb-atdd calibrate`) and
    # its hidden tests gave identical results across repeated reference runs.
    require_deterministic_problems: bool = True
    # Preregistered primary outcome (a trajectory metric of scb_atdd.statistics).
    primary_outcome: str = "strict_rate_itt"


@dataclass
class Qa:
    """Protocol 0.4.0: the hidden tests act as QA. A rejected checkpoint goes back to the agent with a
    bug report (scenario names + short expected/actual messages, never the test code), until QA accepts
    it or ``max_rounds`` fix rounds are used. Same per-round budget for both arms."""

    enabled: bool = False
    max_rounds: int = 3
    max_reported_failures: int = 20
    message_chars: int = 200
    # Protocol 0.6.0: report the lines that differ (pytest's "- expected / + obtained" diff) and keep the
    # "expected" part of long messages, instead of cutting each message after its first characters
    # (which could hide the expected value entirely). False = the 0.4.0/0.5.0 report.
    report_diffs: bool = False
    # Protocol 0.7.0: an LLM QA engineer (separate claude -p call, own workspace, reads the hidden tests)
    # writes the bug report; the verdict stays the deterministic tests'. Its tokens are not a developer cost.
    agent: bool = False
    agent_max_turns: int = 30
    agent_timeout_seconds: float = 1200.0
    agent_max_issues: int = 8
    agent_issue_chars: int = 1200
    # What the harness does with an issue that fails a leak check (test-code vocabulary, a passage copied
    # from the scenarios): "reject" drops it (0.7.0); "audit" keeps it and records a flag (0.7.1), and
    # truncates an oversize issue instead of dropping it.
    agent_filter: str = "reject"


# Parent-environment variables that may be TOLERATED under an explicit waiver.
# They are always stripped from the claude child env; credential-bearing
# variables (API keys, tokens) can never be waived.
WAIVABLE_PARENT_ENV_VARS = frozenset({"ANTHROPIC_BASE_URL"})


@dataclass
class Waivers:
    """Explicit, recorded deviations from the protocol's non-negotiables. All off by default.

    Only for clearly labelled diagnostic runs (e.g. a smoke test inside a hosted
    Claude Code session). Every value is stored in the study manifest and in
    every result row.
    """

    allow_nested_claude_session: bool = False
    tolerated_parent_env_vars: list[str] = field(default_factory=list)
    reason: str | None = None

    @property
    def active(self) -> bool:
        return self.allow_nested_claude_session or bool(self.tolerated_parent_env_vars)


@dataclass
class Atdd:
    """ATDD arm parameters (preregistered; identical turn/time totals as the baseline)."""

    # Share of the per-checkpoint turn and wall-clock budget available to the
    # TEST phase. IMPLEMENT receives the total minus what TEST actually used.
    test_phase_share: float = 1 / 3
    acceptance_dir: str = "tests/acceptance"
    # Sandbox for harness-run agent tests: auto (bwrap on Linux, sandbox-exec on
    # macOS) | bwrap | sandbox-exec | none (development only; doctor fails).
    isolation: str = "auto"
    python_version: str = "3.12"  # same interpreter line as the official Docker env
    pytest_requirement: str = "pytest==8.3.5"
    test_run_timeout_seconds: float = 600.0
    # Protocol 0.3.0: any single test is stopped (and fails) after this many seconds, so one
    # hanging test no longer costs the whole suite and the report can name it.
    per_test_timeout_seconds: float = 60.0
    # Deterministic gate (protocol 0.2.0): GREEN iff the acceptance command exits 0 in
    # `gate_runs` consecutive harness runs with identical results. While RED and budget
    # remains, IMPLEMENT is re-invoked with the failure report (at most `max_repair_rounds`).
    gate_runs: int = 2
    max_repair_rounds: int = 5
    # Protocol 0.5.0: TEST, IMPLEMENT and the gate repairs of one delivery run in ONE session (the harness
    # resumes it by id between phases, after its own checks). False = one fresh session per phase (<= 0.4.0).
    same_session: bool = False
    min_repair_seconds: float = 60.0


@dataclass
class Evaluation:
    # Official SCBench environment (relative to the project root). Docker is the
    # study default; local-py is the fallback when no Docker daemon exists.
    environment: Path = Path("upstream/slop-code-bench/configs/environments/docker-python3.12-uv.yaml")
    timeout_seconds: float = 1800.0
    # `scb-atdd calibrate` evaluates each reference solution this many times; a checkpoint is
    # deterministic only if every run gives the same outcome for every hidden test.
    calibration_repeats: int = 2


@dataclass
class StudyConfig:
    study_id: str = "scb-atdd-dev"
    protocol_version: str = "0.1.0"
    design: Design = field(default_factory=Design)
    evaluation: Evaluation = field(default_factory=Evaluation)
    atdd: Atdd = field(default_factory=Atdd)
    qa: Qa = field(default_factory=Qa)
    waivers: Waivers = field(default_factory=Waivers)
    claude: ClaudeSettings = field(default_factory=ClaudeSettings)
    limits: Limits = field(default_factory=Limits)
    safeguards: Safeguards = field(default_factory=Safeguards)
    sandbox: SandboxSettings = field(default_factory=SandboxSettings)
    paths: Paths = field(default_factory=Paths)
    project_root: Path = field(default_factory=Path.cwd)

    def resolve(self, p: Path | str) -> Path:
        path = Path(p).expanduser()
        return path if path.is_absolute() else (self.project_root / path)

    @property
    def claude_config_dir(self) -> Path | None:
        c = self.claude.config_dir
        return Path(c).expanduser().absolute() if c else None

    def child_env(self, parent: Mapping[str, str]) -> dict[str, str]:
        """Environment for every claude process: allowlisted, with the bench's own config dir."""
        from scb_atdd.auth import build_child_env
        return build_child_env(parent, self.claude.env_passthrough, self.claude_config_dir)

    @property
    def deny_read_extra(self) -> tuple[str | Path, ...]:
        """Extra protected paths: configured ones plus the bench's Claude config dir."""
        return (*self.sandbox.extra_deny_read, *([self.claude_config_dir] if self.claude_config_dir else []))

    @property
    def upstream_dir(self) -> Path:
        return self.resolve(self.paths.upstream_dir)

    @property
    def runs_dir(self) -> Path:
        return self.resolve(self.paths.runs_dir)

    @property
    def workspaces_dir(self) -> Path:
        return self.resolve(self.paths.workspaces_dir)

    @property
    def upstream_lock(self) -> Path:
        return self.resolve(self.paths.upstream_lock)

    @property
    def problems_dir(self) -> Path:
        if self.paths.problems_dir:
            return self.resolve(Path(self.paths.problems_dir))
        return self.upstream_dir / "scb-problems"

    @property
    def problems_lock(self) -> Path | None:
        return self.resolve(Path(self.paths.problems_lock)) if self.paths.problems_lock else None

    @property
    def runner_dir(self) -> Path:
        return self.upstream_dir / "slop-code-bench"

    @property
    def prompts_dir(self) -> Path:
        return self.project_root / "configs" / "prompts"

    @property
    def eval_environment(self) -> Path:
        return self.resolve(self.evaluation.environment)


def _build(cls: type, data: dict[str, Any] | None, where: str) -> Any:
    data = dict(data or {})
    known = {f.name: f for f in fields(cls)}
    unknown = sorted(set(data) - set(known))
    if unknown:
        raise ConfigError(f"{where}: unknown key(s) {unknown}")
    kwargs: dict[str, Any] = {}
    for name, value in data.items():
        default = getattr(cls(), name)
        if is_dataclass(default):
            kwargs[name] = _build(type(default), value, f"{where}.{name}")
        elif isinstance(default, Path):
            kwargs[name] = Path(value)
        else:
            kwargs[name] = value
    return cls(**kwargs)


def validate(cfg: StudyConfig) -> None:
    c = cfg.claude
    for arg in c.extra_args:
        flag = arg.split("=", 1)[0]
        if flag in FORBIDDEN_CLI_FLAGS:
            raise ConfigError(f"claude.extra_args: {flag} is forbidden ({FORBIDDEN_CLI_FLAGS[flag]})")
    if c.permission_mode in FORBIDDEN_PERMISSION_MODES:
        raise ConfigError(f"claude.permission_mode={c.permission_mode!r} is forbidden")
    if c.prompt_via not in ("stdin", "argv"):
        raise ConfigError("claude.prompt_via must be 'stdin' or 'argv'")
    if c.output_format not in ("json", "stream-json"):
        raise ConfigError("claude.output_format must be 'json' or 'stream-json'")
    cdir = cfg.claude_config_dir
    if cdir is not None:
        for name, root in (("the project", cfg.project_root.absolute()), ("workspaces_dir", cfg.workspaces_dir)):
            if cdir == root or root in cdir.parents:
                raise ConfigError(f"claude.config_dir must be outside {name} ({root})")
    missing = [t for t in ALWAYS_DISALLOWED_TOOLS if t not in c.disallowed_tools]
    if missing:
        raise ConfigError(f"claude.disallowed_tools must include {missing}")
    if any(t in c.tools for t in ALWAYS_DISALLOWED_TOOLS):
        raise ConfigError(f"claude.tools must not include {list(ALWAYS_DISALLOWED_TOOLS)}")
    if cfg.limits.max_turns <= 0 or cfg.limits.invocation_timeout_seconds <= 0:
        raise ConfigError("limits.max_turns and limits.invocation_timeout_seconds must be > 0")
    if cfg.safeguards.max_total_calls < 0:
        raise ConfigError("safeguards.max_total_calls must be >= 0")
    d = cfg.design
    bad_arms = [a for a in d.arms if a not in ARMS]
    if bad_arms or not d.arms or len(set(d.arms)) != len(d.arms):
        raise ConfigError(f"design.arms must be distinct values from {ARMS}, got {d.arms}")
    if d.repetitions < 1 or d.max_attempts_per_checkpoint < 1:
        raise ConfigError("design.repetitions and design.max_attempts_per_checkpoint must be >= 1")
    if d.checkpoints_limit is not None and d.checkpoints_limit < 1:
        raise ConfigError("design.checkpoints_limit must be >= 1 or null")
    w = cfg.waivers
    bad = sorted(set(w.tolerated_parent_env_vars) - WAIVABLE_PARENT_ENV_VARS)
    if bad:
        raise ConfigError(f"waivers.tolerated_parent_env_vars: {bad} can never be waived")
    if set(w.tolerated_parent_env_vars) & set(cfg.claude.env_passthrough):
        raise ConfigError("a waived variable can never be passed through to claude")
    if w.active and not (w.reason and w.reason.strip()):
        raise ConfigError("waivers require a non-empty waivers.reason")
    a = cfg.atdd
    if not 0 < a.test_phase_share < 1:
        raise ConfigError("atdd.test_phase_share must be strictly between 0 and 1")
    if cfg.evaluation.calibration_repeats < 2:
        raise ConfigError("evaluation.calibration_repeats must be >= 2")
    if not 0 < a.per_test_timeout_seconds < a.test_run_timeout_seconds:
        raise ConfigError("atdd.per_test_timeout_seconds must be > 0 and below atdd.test_run_timeout_seconds")
    q = cfg.qa
    if q.agent and not (0 < q.agent_max_turns <= cfg.limits.max_turns
                        and 0 < q.agent_timeout_seconds <= cfg.limits.invocation_timeout_seconds):
        raise ConfigError("qa.agent_max_turns / agent_timeout_seconds must be > 0 and within limits.*")
    if q.agent_filter not in ("reject", "audit"):
        raise ConfigError("qa.agent_filter must be 'reject' or 'audit'")
    if q.max_rounds < 0 or q.max_reported_failures < 1 or q.message_chars < 40:
        raise ConfigError("qa.max_rounds must be >= 0, qa.max_reported_failures >= 1, qa.message_chars >= 40")
    from scb_atdd.statistics import PRIMARY_CHOICES
    if cfg.design.primary_outcome not in PRIMARY_CHOICES:
        raise ConfigError(f"design.primary_outcome must be one of {sorted(PRIMARY_CHOICES)}")
    if a.gate_runs < 2:
        raise ConfigError("atdd.gate_runs must be >= 2 (determinism is checked by repetition)")
    if a.max_repair_rounds < 0 or a.min_repair_seconds <= 0:
        raise ConfigError("atdd.max_repair_rounds must be >= 0 and atdd.min_repair_seconds > 0")
    if a.isolation not in ("auto", "bwrap", "sandbox-exec", "none"):
        raise ConfigError("atdd.isolation must be auto, bwrap, sandbox-exec or none")
    if a.acceptance_dir.startswith("/") or ".." in Path(a.acceptance_dir).parts:
        raise ConfigError("atdd.acceptance_dir must be a relative path inside the workspace")
    if bool(cfg.paths.problems_dir) != bool(cfg.paths.problems_lock):
        raise ConfigError("paths.problems_dir and paths.problems_lock must be set together")
    if cfg.paths.problems_dir:
        root, pd = cfg.project_root.resolve(), cfg.problems_dir.resolve()
        if root != pd and root not in pd.parents:
            raise ConfigError("paths.problems_dir must be inside the project tree (which agents cannot read)")
    if not cfg.sandbox.enabled:
        raise ConfigError("sandbox.enabled=false is not supported (hidden tests must stay unreadable)")


def load_config(path: Path | str) -> StudyConfig:
    path = Path(path).resolve()
    raw = yaml.safe_load(path.read_text()) or {}
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: top level must be a mapping")
    raw.pop("project_root", None)
    cfg = _build(StudyConfig, raw, path.name)
    cfg.project_root = path.parent.parent
    validate(cfg)
    return cfg
