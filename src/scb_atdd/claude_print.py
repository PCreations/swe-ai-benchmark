"""`claude -p` subprocess adapter, subscription-only.

``ClaudePrintSubscriptionAgent.run(prompt, cwd, artifacts_dir, identity)`` runs
one non-interactive invocation and returns a ``ClaudeRunResult``. Guarantees:

* argv list, never ``shell=True``; prompt sent on stdin (or as a single argv
  element after ``--``), so specification text is never shell-interpreted;
* allowlisted child environment (billing/provider variables cannot pass);
* CLI version and subscription auth re-checked before every call;
* forbidden flags (``--bare``, ``--fallback-model``, ``--continue``,
  ``--dangerously-skip-permissions``...) are rejected;
* every call is counted in the usage ledger *before* it starts;
* quota exhaustion, auth failure, or any sign of API-key use raise
  ``StopStudy`` after the artifacts are persisted. There is no retry and no
  fallback of any kind.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path

from scb_atdd import auth, cancel
from scb_atdd.config import FORBIDDEN_CLI_FLAGS, ConfigError, StudyConfig
from scb_atdd.sandbox import IsolationError, SandboxPolicy, temp_roots, verify_isolation, write_settings
from scb_atdd.telemetry import UsageLedger, atomic_write_text, redact, redact_jsonl, redact_obj
from scb_atdd.workspace import tree_changes, tree_digest

# ---------------------------------------------------------------- statuses

SUCCESS = "success"
MAX_TURNS = "max_turns"  # agent ran out of its turn budget: a legitimate outcome
QUOTA_EXHAUSTED = "quota_exhausted"
PAID_CREDIT_OFFERED = "paid_credit_offered"
AUTH_FAILURE = "auth_failure"
API_KEY_DETECTED = "api_key_detected"
MODEL_MISMATCH = "model_mismatch"
TIMEOUT = "timeout"
INTERRUPTED = "interrupted"
MALFORMED_OUTPUT = "malformed_output"
API_OVERLOADED = "api_overloaded"
CLI_MISSING = "cli_missing"
CLI_ERROR = "cli_error"

# Any of these stops the whole study cleanly; resume later, never switch to an API.
FATAL_STATUSES = frozenset({QUOTA_EXHAUSTED, PAID_CREDIT_OFFERED, AUTH_FAILURE, API_KEY_DETECTED,
                            MODEL_MISMATCH, CLI_MISSING})
# Infrastructure censoring: not a programming failure of the agent.
# TIMEOUT is deliberately absent: the wall-clock limit is part of the per-checkpoint
# budget (plan §4.4), like MAX_TURNS, so the code is submitted and evaluated.
INFRA_STATUSES = frozenset({QUOTA_EXHAUSTED, PAID_CREDIT_OFFERED, AUTH_FAILURE, INTERRUPTED,
                            MALFORMED_OUTPUT, API_OVERLOADED, CLI_MISSING, CLI_ERROR})
BUDGET_EXHAUSTED_STATUSES = frozenset({MAX_TURNS, TIMEOUT})

_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (PAID_CREDIT_OFFERED, re.compile(r"(?i)credit balance is too low|extra usage|purchase (more )?credits|buy credits")),
    (QUOTA_EXHAUSTED, re.compile(
        r"(?i)hit your (session |weekly |usage )?limit|usage limit|rate[ _]limit|limit reached|resets? at|\b429\b")),
    (AUTH_FAILURE, re.compile(
        r"(?i)not logged in|please run /login|login expired|invalid api key|authentication_error|"
        r"oauth token (has )?expired|\b401\b|unauthori[sz]ed")),
    (API_OVERLOADED, re.compile(r"(?i)overloaded|\b529\b|\b5\d\d\b.*error|internal server error")),
]


class StopStudy(RuntimeError):
    """Fatal condition: stop cleanly, record it, resume later without any API fallback."""

    def __init__(self, result: "ClaudeRunResult") -> None:
        super().__init__(f"{result.status}: {result.error_detail}")
        self.result = result


class CliVersionMismatch(RuntimeError):
    pass


_PIN_LOCK = threading.Lock()


def check_account_pin(path: Path, verdict: auth.AuthVerdict) -> None:
    """Freeze the account at the study's first call; refuse any later call from another account.

    The pin holds only the fingerprint (a hash), never the email or organization.
    """
    fp = verdict.account_fingerprint
    with _PIN_LOCK:
        if not path.exists():
            if fp is None:
                return  # require_account_identity=false: nothing to pin
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                pass  # another process pinned it first: compare below
            else:
                with os.fdopen(fd, "w") as fh:
                    json.dump({"account_fingerprint": fp, "subscription_type": verdict.observed.get("subscriptionType"),
                               "pinned_at": _now()}, fh, indent=2, sort_keys=True)
                return
        pinned = json.loads(path.read_text()).get("account_fingerprint")
    if pinned != fp:
        raise auth.AuthError(
            f"account_changed: the logged-in Claude account (fingerprint {fp}) is not the one this study "
            f"started with ({pinned}). Log back in to the original account (`claude auth login`) and resume; "
            "a different account needs a new study_id, or a recorded change: `scb-atdd repin`.")


# ---------------------------------------------------------------- result

@dataclass
class ClaudeRunResult:
    identity: dict[str, str]
    started_at: str
    ended_at: str
    wall_seconds: float
    exit_code: int | None
    status: str
    error_detail: str | None
    cli_version: str | None
    model_requested: str | None
    models_observed: list[str]
    auth_mode_observed: str | None
    api_key_source_observed: str | None
    account_fingerprint_observed: str | None  # hash only, checked against the study pin
    subscription_type_observed: str | None
    num_turns: int | None
    input_tokens: int | None
    output_tokens: int | None
    cache_creation_tokens: int | None
    cache_read_tokens: int | None
    # Client-side estimate at API list prices. NOT the subscription bill.
    estimated_api_equivalent_usd: float | None
    # Not inferable from CLI output; within plan allowance it is usually zero.
    subscription_incremental_cost: None
    permission_denials: int | None
    protected_path_references: list[str]
    # Session of this call. Protocol 0.5.0: B's TEST, IMPLEMENT and gate repairs of one delivery share
    # one session, resumed by the HARNESS with its exact id (never --continue, never across deliveries).
    session_id: str | None
    prompt_sha256: str
    settings_sha256: str
    argv: list[str]
    stdout_path: str
    stderr_path: str
    tool_trace_path: str
    initial_snapshot_sha256: str
    final_snapshot_sha256: str | None
    changeset_paths: list[str] = field(default_factory=list)
    resumed_session: str | None = None  # the session this call continued, if any
    raw_result_usage: dict | None = None  # usage as the CLI reported it (may be cumulative on resume)
    usage_was_cumulative: bool | None = None  # True: per-call usage was derived from the stream/deltas

    @property
    def is_fatal(self) -> bool:
        return self.status in FATAL_STATUSES

    @property
    def is_infra_censored(self) -> bool:
        return self.status in INFRA_STATUSES


# ---------------------------------------------------------------- parsing

def _json_objects(text: str) -> list[dict]:
    """All JSON objects found line by line; non-JSON lines (banners, warnings) are skipped."""
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    if not out:
        # single pretty-printed object (output-format json) possibly surrounded by text
        start, end = text.find("{"), text.rfind("}")
        if 0 <= start < end:
            try:
                obj = json.loads(text[start:end + 1])
                if isinstance(obj, dict):
                    out.append(obj)
            except json.JSONDecodeError:
                pass
    return out


@dataclass
class ParsedOutput:
    result: dict | None
    events: list[dict]
    init: dict | None


def parse_cli_output(stdout: str) -> ParsedOutput:
    events = _json_objects(stdout)
    results = [e for e in events if e.get("type") == "result"]
    init = next((e for e in events if e.get("type") == "system" and e.get("subtype") == "init"), None)
    return ParsedOutput(result=results[-1] if results else None, events=events, init=init)


def _int_or_none(d: Mapping, key: str) -> int | None:
    v = d.get(key)
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def extract_usage(result: dict | None) -> dict[str, int | float | None]:
    usage = (result or {}).get("usage") or {}
    cost = (result or {}).get("total_cost_usd")
    return {
        "input_tokens": _int_or_none(usage, "input_tokens"),
        "output_tokens": _int_or_none(usage, "output_tokens"),
        "cache_creation_tokens": _int_or_none(usage, "cache_creation_input_tokens"),
        "cache_read_tokens": _int_or_none(usage, "cache_read_input_tokens"),
        "estimated_api_equivalent_usd": float(cost) if isinstance(cost, (int, float)) else None,
        "num_turns": _int_or_none(result or {}, "num_turns"),
    }


def stream_usage(events: list[dict]) -> dict[str, int]:
    """Exact input-side usage of THIS call: one API request per distinct assistant message id."""
    seen: dict[str, dict] = {}
    for e in events:
        if e.get("type") == "assistant":
            m = e.get("message") or {}
            if m.get("id") and m.get("usage") and m["id"] not in seen:
                seen[m["id"]] = m["usage"]
    total = lambda k: sum(int(u.get(k) or 0) for u in seen.values())  # noqa: E731
    return {"requests": len(seen), "input_tokens": total("input_tokens"),
            "cache_creation_tokens": total("cache_creation_input_tokens"),
            "cache_read_tokens": total("cache_read_input_tokens")}


def per_call_usage(usage: dict, events: list[dict], previous_raw: dict | None) -> tuple[dict, bool]:
    """On a resumed session the CLI may report totals since the session started. If the result's input
    totals exceed what this call's own requests used, use the stream's exact input usage and subtract
    the previous call's reported totals for output, cost and turns."""
    s = stream_usage(events)
    if not s["requests"] or usage.get("cache_read_tokens") is None:
        return usage, False
    cumulative = ((usage.get("cache_read_tokens") or 0) > s["cache_read_tokens"] + 1
                  or (usage.get("cache_creation_tokens") or 0) > s["cache_creation_tokens"] + 1)
    if not cumulative:
        return usage, False
    prev = previous_raw or {}
    out = dict(usage)
    for k in ("input_tokens", "cache_creation_tokens", "cache_read_tokens"):
        out[k] = s[k]
    for k in ("output_tokens", "estimated_api_equivalent_usd", "num_turns"):
        if usage.get(k) is not None and prev.get(k) is not None:
            out[k] = usage[k] - prev[k]
        elif k == "num_turns":
            out[k] = s["requests"]
        else:
            out[k] = None  # unknown without the previous totals: never guessed
    return out, True


def models_observed(parsed: ParsedOutput) -> list[str]:
    models: set[str] = set()
    if parsed.result:
        mu = parsed.result.get("modelUsage") or parsed.result.get("model_usage") or {}
        if isinstance(mu, dict):
            models.update(str(k) for k in mu)
    if parsed.init and isinstance(parsed.init.get("model"), str):
        models.add(parsed.init["model"])
    return sorted(models)


def tool_uses(events: list[dict]) -> list[dict]:
    uses = []
    for e in events:
        msg = e.get("message")
        if e.get("type") != "assistant" or not isinstance(msg, dict):
            continue
        for block in msg.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                uses.append({"name": block.get("name"), "input": block.get("input")})
    return uses


def protected_references(uses: list[dict], protected: tuple[Path, ...]) -> list[str]:
    needles = {str(p.resolve()) for p in protected} | {str(p) for p in protected}
    hits = set()
    for u in uses:
        blob = json.dumps(u.get("input"), ensure_ascii=False)
        for n in needles:
            if n and n in blob:
                hits.add(f"{u.get('name')}:{n}")
    return sorted(hits)


def classify(*, exit_code: int | None, parsed: ParsedOutput, stderr: str, timed_out: bool,
             interrupted: bool) -> tuple[str, str | None]:
    """Map raw process outcome to a status. Error text is only pattern-matched on failure."""
    if interrupted:
        return INTERRUPTED, "harness interrupted (SIGINT/SIGTERM)"
    if timed_out:
        return TIMEOUT, "invocation exceeded wall-clock timeout"
    init = parsed.init or {}
    key_source = init.get("apiKeySource")
    if key_source not in (None, "none"):
        return API_KEY_DETECTED, f"session reported apiKeySource={key_source!r}"
    res = parsed.result
    if res is not None and res.get("is_error") is False and res.get("subtype") == "success" and exit_code == 0:
        return SUCCESS, None
    if res is not None and res.get("subtype") == "error_max_turns":
        return MAX_TURNS, "max turns reached"
    texts = [stderr]
    if res is not None:
        texts += [str(res.get("result") or ""), json.dumps(res.get("errors") or []),
                  str(res.get("api_error_status") or "")]
    blob = "\n".join(texts)
    for status, pattern in _PATTERNS:
        if pattern.search(blob):
            return status, redact(blob.strip())[:500]
    if res is None:
        return MALFORMED_OUTPUT, f"no result object in stdout (exit={exit_code})"
    return CLI_ERROR, redact(blob.strip())[:500] or f"exit={exit_code}"


# ---------------------------------------------------------------- argv

def build_argv(cfg: StudyConfig, settings_path: Path, prompt: str | None, *, max_turns: int | None = None,
               resume: str | None = None, persist: bool = False) -> list[str]:
    """``resume``: an exact session id from an earlier call of the SAME delivery (harness-controlled).
    ``persist``: keep the session on disk (in the bench's protected config dir) so it can be resumed."""
    c = cfg.claude
    if not c.model:
        raise ConfigError("claude.model is not pinned")
    argv = [
        c.binary, "-p",
        "--output-format", c.output_format,
        "--model", c.model,
        "--max-turns", str(max_turns or cfg.limits.max_turns),
        "--permission-mode", c.permission_mode,
        "--settings", str(settings_path),
        "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
        "--disable-slash-commands",
        "--tools", ",".join(c.tools),
        "--disallowedTools", ",".join(c.disallowed_tools),
    ]
    if c.output_format == "stream-json":
        argv.append("--verbose")  # required by the CLI for stream-json in -p mode
    if c.effort:
        argv += ["--effort", c.effort]
    if c.restricted:
        argv.append("--restricted")
    if c.safe_mode:
        argv.append("--safe-mode")
    if not (persist or resume):
        argv.append("--no-session-persistence")
    argv += list(c.extra_args)
    for arg in argv:
        flag = arg.split("=", 1)[0]
        if flag in FORBIDDEN_CLI_FLAGS:
            raise ConfigError(f"forbidden flag {flag}: {FORBIDDEN_CLI_FLAGS[flag]}")
    if "bypassPermissions" in argv:
        raise ConfigError("bypassPermissions is forbidden")
    if resume is not None:
        if not re.fullmatch(r"[0-9a-fA-F-]{8,64}", resume):
            raise ConfigError(f"invalid session id to resume: {resume!r}")
        argv += ["--resume", resume]  # added after the forbidden-flag check: harness use only
    if prompt is not None:
        argv += ["--", prompt]
    return argv


_VERSION_RE = re.compile(r"(\d+\.\d+\.\d+)")


def read_cli_version(binary: str, env: Mapping[str, str]) -> str | None:
    try:
        out = subprocess.run([binary, "--version"], capture_output=True, text=True, env=dict(env),
                             timeout=30, stdin=subprocess.DEVNULL, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    m = _VERSION_RE.search(out.stdout)
    return m.group(1) if m else None


def model_matches(requested: str, observed: list[str]) -> bool:
    """Observed ids may carry a date/context suffix (e.g. claude-x-1-20260101, claude-x[1m])."""
    return any(o == requested or o.startswith(requested + "-") or o.startswith(requested + "[")
               for o in observed)


# ---------------------------------------------------------------- process

def _kill_group(proc: subprocess.Popen, grace: float) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


AuthChecker = Callable[[Mapping[str, str]], auth.AuthVerdict]


class ClaudePrintSubscriptionAgent:
    def __init__(
        self,
        cfg: StudyConfig,
        ledger: UsageLedger,
        *,
        protected_paths: tuple[Path, ...],
        parent_env: Mapping[str, str] | None = None,
        auth_checker: AuthChecker | None = None,
        account_pin: Path | None = None,
    ) -> None:
        self.cfg = cfg
        self.account_pin = account_pin  # runs/<study>/account.json; None = no study (probes, tests)
        self.ledger = ledger
        self.protected_paths = protected_paths
        self.parent_env = dict(os.environ if parent_env is None else parent_env)
        self._auth_checker = auth_checker or (
            lambda env: auth.check_subscription_auth(cfg.claude.binary, env, cfg.claude.accepted_auth_methods)
        )

    # -- preflight, run before every invocation (no model call)
    def preflight(self) -> tuple[dict[str, str], str, auth.AuthVerdict]:
        w = self.cfg.waivers
        fails = [f for f in auth.scan_environment(self.parent_env, tolerated=w.tolerated_parent_env_vars,
                                                  allow_nested=w.allow_nested_claude_session) if f.level == "FAIL"]
        if fails:
            raise auth.AuthError("; ".join(f.message for f in fails))
        env = self.cfg.child_env(self.parent_env)
        version = read_cli_version(self.cfg.claude.binary, env)
        if version is None:
            raise FileNotFoundError(f"cannot run `{self.cfg.claude.binary} --version`")
        pinned = self.cfg.claude.cli_version
        if not pinned:
            raise ConfigError("claude.cli_version is not pinned")
        if version != pinned:
            raise CliVersionMismatch(f"claude CLI is {version}, study pinned {pinned} (auto-update?)")
        verdict = self._auth_checker(env)
        if not verdict.ok:
            raise auth.AuthError(f"{verdict.code}: {verdict.message}")
        if verdict.account_fingerprint is None and self.cfg.claude.require_account_identity:
            raise auth.AuthError(
                "account_unidentified: `claude auth status --json` reports no account identity "
                f"(fields: {sorted(verdict.observed)}), so the account cannot be checked between calls. "
                "Run `scb-atdd doctor`; see docs/security.md (account pin).")
        if self.account_pin is not None:
            check_account_pin(self.account_pin, verdict)
        return env, version, verdict

    def run(self, prompt: str, cwd: Path, artifacts_dir: Path, identity: Mapping[str, str], *,
            max_turns: int | None = None, timeout_seconds: float | None = None, resume_session: str | None = None,
            persist_session: bool = False, previous_raw_usage: dict | None = None) -> ClaudeRunResult:
        """``max_turns``/``timeout_seconds`` narrow the configured limits (ATDD phases); never widen them.

        Every invocation gets a FRESH private temp dir (``TMPDIR`` and ``CLAUDE_CODE_TMPDIR``),
        deleted afterwards. Otherwise Claude Code's shared temp root (e.g. ``/tmp/claude-<uid>``)
        lets one trajectory see another's scratch files and the user's other sessions (pilot
        2026-11-05). The user's real temp roots are added to the protected paths.
        """
        tmp = Path(tempfile.mkdtemp(prefix="scb-", dir="/tmp")).resolve()  # short path: socket length limits
        os.chmod(tmp, 0o700)
        try:
            return self._run(prompt, cwd, artifacts_dir, identity, tmp=tmp, max_turns=max_turns,
                             timeout_seconds=timeout_seconds, resume_session=resume_session,
                             persist_session=persist_session, previous_raw_usage=previous_raw_usage)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def _run(self, prompt: str, cwd: Path, artifacts_dir: Path, identity: Mapping[str, str], *, tmp: Path,
             max_turns: int | None, timeout_seconds: float | None, resume_session: str | None = None,
             persist_session: bool = False, previous_raw_usage: dict | None = None) -> ClaudeRunResult:
        cwd = cwd.resolve()
        if max_turns is not None and not 0 < max_turns <= self.cfg.limits.max_turns:
            raise ConfigError(f"max_turns override {max_turns} outside (0, {self.cfg.limits.max_turns}]")
        if timeout_seconds is not None and not 0 < timeout_seconds <= self.cfg.limits.invocation_timeout_seconds:
            raise ConfigError("timeout override outside (0, limits.invocation_timeout_seconds]")
        artifacts_dir = artifacts_dir.resolve()
        artifacts_dir.mkdir(parents=True, exist_ok=True)
        env, version, verdict = self.preflight()
        env = {**env, "TMPDIR": str(tmp), "CLAUDE_CODE_TMPDIR": str(tmp)}
        protected = (*self.protected_paths, *temp_roots(self.parent_env, keep=tmp))

        policy = SandboxPolicy(
            workspace=cwd,
            protected_paths=protected,
            extra_write=(tmp,),
            tools=tuple(self.cfg.claude.tools),
            disallowed_tools=tuple(self.cfg.claude.disallowed_tools),
            network_allowed_domains=tuple(self.cfg.sandbox.network_allowed_domains),
            permission_mode=self.cfg.claude.permission_mode,
        )
        settings_path, settings_sha = write_settings(policy, artifacts_dir / "claude-settings.json")
        problems = verify_isolation(policy, settings_path)
        if problems:
            raise IsolationError("; ".join(problems))

        via_stdin = self.cfg.claude.prompt_via == "stdin"
        argv = build_argv(self.cfg, settings_path, None if via_stdin else prompt, max_turns=max_turns,
                          resume=resume_session, persist=persist_session)
        prompt_sha = hashlib.sha256(prompt.encode()).hexdigest()
        atomic_write_text(artifacts_dir / "prompt.txt", prompt)
        before_sha = tree_digest(cwd)
        before_files = tree_digest(cwd, per_file=True)

        self.ledger.reserve()  # counted even if anything below crashes
        stdout_path = artifacts_dir / "stdout.jsonl"
        stderr_path = artifacts_dir / "stderr.log"
        started_at, t0 = _now(), time.monotonic()
        exit_code: int | None = None
        timed_out = interrupted = False
        pending: BaseException | None = None
        try:
            with stdout_path.open("wb") as out, stderr_path.open("wb") as err:
                proc = subprocess.Popen(
                    argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=out, stderr=err,
                    start_new_session=True,  # own process group: clean kill of all children
                )
                try:
                    try:
                        if via_stdin:
                            proc.stdin.write(prompt.encode())
                        proc.stdin.close()
                    except BrokenPipeError:  # exited before reading: classified from its output
                        pass
                    if not cancel.wait(proc, timeout_seconds or self.cfg.limits.invocation_timeout_seconds):
                        timed_out = True
                        _kill_group(proc, self.cfg.limits.kill_grace_seconds)
                except BaseException as exc:  # KeyboardInterrupt / SIGTERM's SystemExit / cancel.Cancelled
                    interrupted = True
                    pending = exc
                    _kill_group(proc, self.cfg.limits.kill_grace_seconds)
                exit_code = proc.returncode
        except FileNotFoundError:
            exit_code = None
            stderr_path.write_text(f"executable not found: {argv[0]}")
            status, detail = CLI_MISSING, f"executable not found: {argv[0]}"
            parsed = ParsedOutput(None, [], None)
        else:
            parsed = None  # computed below
        wall = time.monotonic() - t0
        ended_at = _now()

        # Parse the RAW output in memory first; only the persisted copies are redacted
        # (JSON-aware, so persisted stream-json stays valid JSON).
        raw_stdout = stdout_path.read_text(errors="replace")
        stderr_text = redact(stderr_path.read_text(errors="replace"))
        stdout_path.write_text(redact_jsonl(raw_stdout))
        stderr_path.write_text(stderr_text)

        if parsed is None:
            parsed = parse_cli_output(raw_stdout)
            status, detail = classify(exit_code=exit_code, parsed=parsed, stderr=stderr_text,
                                      timed_out=timed_out, interrupted=interrupted)
        observed = models_observed(parsed)
        if status == SUCCESS and observed and not model_matches(self.cfg.claude.model or "", observed):
            status, detail = MODEL_MISMATCH, f"requested {self.cfg.claude.model}, observed {observed}"

        uses = tool_uses(parsed.events)
        trace_path = artifacts_dir / "tool_trace.jsonl"
        atomic_write_text(trace_path, "".join(json.dumps(redact_obj(u), ensure_ascii=False) + "\n" for u in uses))
        denials = (parsed.result or {}).get("permission_denials")
        after_files = tree_digest(cwd, per_file=True)
        raw_usage = extract_usage(parsed.result)
        usage, cumulative = (per_call_usage(raw_usage, parsed.events, previous_raw_usage) if resume_session
                             else (raw_usage, False))
        session = (parsed.init or {}).get("session_id") or (parsed.result or {}).get("session_id")

        result = ClaudeRunResult(
            identity=dict(identity),
            started_at=started_at, ended_at=ended_at, wall_seconds=round(wall, 3),
            exit_code=exit_code, status=status, error_detail=detail,
            cli_version=version, model_requested=self.cfg.claude.model, models_observed=observed,
            auth_mode_observed=str(verdict.observed.get("authMethod")),
            account_fingerprint_observed=verdict.account_fingerprint,
            subscription_type_observed=verdict.observed.get("subscriptionType"),
            api_key_source_observed=(parsed.init or {}).get("apiKeySource"),
            num_turns=usage["num_turns"],
            input_tokens=usage["input_tokens"], output_tokens=usage["output_tokens"],
            cache_creation_tokens=usage["cache_creation_tokens"], cache_read_tokens=usage["cache_read_tokens"],
            estimated_api_equivalent_usd=usage["estimated_api_equivalent_usd"],
            subscription_incremental_cost=None,
            permission_denials=len(denials) if isinstance(denials, list) else None,
            protected_path_references=protected_references(uses, protected),
            session_id=str(session) if session else None,
            resumed_session=resume_session, raw_result_usage=raw_usage, usage_was_cumulative=cumulative,
            prompt_sha256=prompt_sha, settings_sha256=settings_sha,
            argv=argv if via_stdin else [*argv[:-1], "<prompt>"],
            stdout_path=str(stdout_path), stderr_path=str(stderr_path), tool_trace_path=str(trace_path),
            initial_snapshot_sha256=before_sha, final_snapshot_sha256=tree_digest(cwd),
            changeset_paths=tree_changes(before_files, after_files),
        )
        self.ledger.settle(status=status, estimated_usd=result.estimated_api_equivalent_usd)
        atomic_write_text(artifacts_dir / "invocation.json", json.dumps(asdict(result), indent=2, sort_keys=True))
        if pending is not None:
            raise pending
        if result.is_fatal:
            raise StopStudy(result)
        return result

