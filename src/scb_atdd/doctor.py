"""`scb-atdd doctor`: preflight that fails closed BEFORE any model call.

Default mode makes no model call. ``--probe`` and ``--probe-isolation``
each run one short `claude -p` invocation (small subscription usage) and are
only executed when explicitly requested.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from scb_atdd import auth
from scb_atdd.claude_print import ClaudePrintSubscriptionAgent, StopStudy, read_cli_version
from scb_atdd.config import StudyConfig
from scb_atdd.sandbox import default_protected_paths
from scb_atdd.telemetry import UsageLedger
from scb_atdd.prompts import verify_lock as verify_prompt_lock
from scb_atdd.upstream import verify_pins

PASS, WARN, FAIL, INFO = "PASS", "WARN", "FAIL", "INFO"

# Flags the wrapper depends on; their absence means the CLI changed under us.
REQUIRED_CLI_FLAGS = (
    "--print", "--output-format", "--model", "--permission-mode", "--settings",
    "--no-session-persistence", "--strict-mcp-config", "--mcp-config", "--disable-slash-commands",
    "--tools", "--disallowedTools", "--effort", "--restricted", "--safe-mode", "--verbose",
)
# Documented (code.claude.com/docs/en/cli-reference) but not listed by `--help`
# in 2.1.316. Confirmed only by the approved smoke test, hence WARN not FAIL.
DOCUMENTED_HIDDEN_FLAGS = ("--max-turns",)
MIN_FREE_GB_FAIL, MIN_FREE_GB_WARN = 5, 20
SECRET_NAME_HINTS = (".env", ".pem", "id_rsa", "id_ed25519", ".credentials.json", ".netrc", ".pypirc")


@dataclass
class Check:
    level: str
    name: str
    detail: str


def _run(argv: list[str], env: Mapping[str, str] | None = None, cwd: Path | None = None) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=60, env=dict(env) if env else None,
                              cwd=cwd, stdin=subprocess.DEVNULL, check=False)
    except (OSError, subprocess.SubprocessError):
        return None


def check_cli(cfg: StudyConfig, env: Mapping[str, str]) -> list[Check]:
    binary = cfg.claude.binary
    if shutil.which(binary, path=env.get("PATH")) is None:
        return [Check(FAIL, "claude.installed", f"`{binary}` not found on PATH")]
    out: list[Check] = []
    version = read_cli_version(binary, env)
    pinned = cfg.claude.cli_version
    if version is None:
        out.append(Check(FAIL, "claude.version", "could not read `claude --version`"))
    elif not pinned:
        out.append(Check(FAIL, "claude.version", f"installed {version}; pin it: claude.cli_version: \"{version}\""))
    elif version != pinned:
        out.append(Check(FAIL, "claude.version", f"installed {version} != pinned {pinned}"))
    else:
        out.append(Check(PASS, "claude.version", f"{version} (pinned)"))
    helptext = (_run([binary, "--help"], env) or subprocess.CompletedProcess([], 1, "", "")).stdout
    missing = [f for f in REQUIRED_CLI_FLAGS if f not in helptext]
    out.append(Check(FAIL if missing else PASS, "claude.flags",
                     f"missing flags: {missing}" if missing else "all required flags listed in --help"))
    hidden = [f for f in DOCUMENTED_HIDDEN_FLAGS if f not in helptext]
    if hidden:
        out.append(Check(WARN, "claude.flags_hidden", f"{hidden} not listed in --help (documented; verify in smoke test)"))
    if not cfg.claude.model:
        out.append(Check(FAIL, "claude.model", "no model pinned (claude.model); use a full model id, not an alias"))
    elif cfg.claude.model in ("sonnet", "opus", "haiku", "fable", "default", "best"):
        out.append(Check(FAIL, "claude.model", f"{cfg.claude.model!r} is an alias that can drift; pin a full model id"))
    else:
        out.append(Check(PASS, "claude.model", cfg.claude.model))
    return out


def check_auth(cfg: StudyConfig, parent_env: Mapping[str, str], home: Path) -> list[Check]:
    w = cfg.waivers
    out = [Check(f.level, f"env.{f.code}", f.message) for f in auth.scan_environment(
        parent_env, tolerated=w.tolerated_parent_env_vars, allow_nested=w.allow_nested_claude_session)]
    if w.active:
        out.append(Check(WARN, "waivers", f"ACTIVE ({w.reason}); results are diagnostic, not study data"))
    if not out:
        out.append(Check(PASS, "env.billing_vars", "no API-key, gateway or provider variables; not nested"))
    config_dir = cfg.claude_config_dir or parent_env.get("CLAUDE_CONFIG_DIR")
    files = auth.settings_files(home, sys.platform, str(config_dir) if config_dir else None)
    dropins = Path("/etc/claude-code/managed-settings.d")
    if sys.platform.startswith("linux") and dropins.is_dir():
        files += sorted(dropins.glob("*.json"))
    sfind = [f for p in files for f in auth.scan_settings_file(p)]
    out += [Check(f.level, f"settings.{f.code}", f.message) for f in sfind]
    if not any(f.level == FAIL for f in sfind):
        out.append(Check(PASS, "settings.api_overrides", f"no apiKeyHelper/provider overrides in {len(files)} file(s)"))
    if shutil.which(cfg.claude.binary, path=parent_env.get("PATH")):
        out.append(check_config_dir(cfg, parent_env, home))
        child_env = cfg.child_env(parent_env)
        v = auth.check_subscription_auth(cfg.claude.binary, child_env, cfg.claude.accepted_auth_methods)
        safe = json.dumps(v.observed, sort_keys=True)
        out.append(Check(PASS if v.ok else FAIL, f"auth.{v.code}", f"{v.message} | observed={safe}"))
        if v.ok:
            out += check_account(cfg, v)
    return out


def check_config_dir(cfg: StudyConfig, parent_env: Mapping[str, str], home: Path) -> Check:
    """Which Claude login the bench uses: its own config dir, or the default one."""
    cdir = cfg.claude_config_dir
    if cdir is None:
        current = parent_env.get("CLAUDE_CONFIG_DIR") or str(home / ".claude")
        return Check(WARN, "claude.config_dir", f"not set: the bench uses the login of {current}, shared with "
                     "your other Claude sessions. Set claude.config_dir (e.g. ~/.claude-scb) to give it its own")
    if not cdir.is_dir():
        return Check(FAIL, "claude.config_dir", f"{cdir} does not exist: log the bench account in with "
                     f"`CLAUDE_CONFIG_DIR={cdir} claude auth login`")
    return Check(PASS, "claude.config_dir", f"bench login in {cdir} (forced for every claude process, "
                 "protected from the agents)")


def check_account(cfg: StudyConfig, v: auth.AuthVerdict) -> list[Check]:
    """Which account is logged in, and whether it is the one this study is pinned to."""
    if v.account_fingerprint is None:
        level = FAIL if cfg.claude.require_account_identity else WARN
        return [Check(level, "auth.account", "`claude auth status --json` reports no account identity, so the "
                      "account cannot be checked between calls (claude.require_account_identity="
                      f"{cfg.claude.require_account_identity})")]
    # Masked label (email/organization), printed only; artifacts keep the fingerprint alone.
    out = [Check(INFO, "auth.account", f"{v.account_label or 'account'} | fingerprint {v.account_fingerprint}")]
    pin = cfg.runs_dir / cfg.study_id / "account.json"
    if not pin.exists():
        out.append(Check(INFO, "auth.account_pin", f"study {cfg.study_id} not started: this account is pinned "
                         "at its first call, and every later call must come from it"))
    else:
        pinned = json.loads(pin.read_text()).get("account_fingerprint")
        ok = pinned == v.account_fingerprint
        out.append(Check(PASS if ok else FAIL, "auth.account_pin",
                         f"study {cfg.study_id} is pinned to {pinned}" + ("" if ok else
                         f"; logged in as {v.account_fingerprint}: log back in to the original account")))
    return out


def check_sandbox(cfg: StudyConfig, env: Mapping[str, str]) -> list[Check]:
    path = env.get("PATH")
    if sys.platform.startswith("linux"):
        missing = [b for b in ("bwrap", "socat") if shutil.which(b, path=path) is None]
        if missing:
            return [Check(FAIL, "sandbox.deps", f"Claude Code sandbox on Linux needs {missing} (install bubblewrap, socat)")]
        return [Check(PASS, "sandbox.deps", "bubblewrap and socat present")]
    if sys.platform == "darwin":
        ok = shutil.which("sandbox-exec", path=path) is not None
        return [Check(PASS if ok else FAIL, "sandbox.deps", "sandbox-exec (Seatbelt)" if ok else "sandbox-exec missing")]
    return [Check(FAIL, "sandbox.deps", f"unsupported platform {sys.platform} (native Windows runs unsandboxed)")]


def check_toolchain(cfg: StudyConfig, env: Mapping[str, str]) -> list[Check]:
    out = []
    v = sys.version_info
    out.append(Check(PASS if v >= (3, 11) else FAIL, "tool.python", f"{v.major}.{v.minor}.{v.micro}"))
    for name, argv, level in (("uv", ["uv", "--version"], FAIL), ("git", ["git", "--version"], FAIL),
                              ("docker", ["docker", "--version"], WARN)):
        r = _run(argv, env)
        ok = r is not None and r.returncode == 0
        detail = r.stdout.strip().splitlines()[0] if ok and r.stdout.strip() else "not found"
        if name == "docker" and not ok:
            detail += " (needed by the official Docker evaluator in P2)"
        out.append(Check(PASS if ok else level, f"tool.{name}", detail))
    r = _run([sys.executable, "-m", "pytest", "--version"], env)
    ok = r is not None and r.returncode == 0
    out.append(Check(PASS if ok else WARN, "tool.pytest", (r.stdout or r.stderr).strip() if ok else "not importable"))
    free_gb = shutil.disk_usage(cfg.project_root).free / 1e9
    lvl = FAIL if free_gb < MIN_FREE_GB_FAIL else WARN if free_gb < MIN_FREE_GB_WARN else PASS
    out.append(Check(lvl, "disk.free", f"{free_gb:.1f} GB free"))
    return out


def check_evaluator(cfg: StudyConfig, env: Mapping[str, str]) -> list[Check]:
    import yaml
    out = []
    exe = cfg.runner_dir / ".venv" / "bin" / "slop-code"
    out.append(Check(PASS if exe.exists() else FAIL, "eval.installed",
                     str(exe) if exe.exists() else f"official evaluator missing: run `uv sync` in {cfg.runner_dir}"))
    env_yaml = cfg.eval_environment
    if not env_yaml.is_file():
        return out + [Check(FAIL, "eval.environment", f"not found: {env_yaml}")]
    kind = (yaml.safe_load(env_yaml.read_text()) or {}).get("type")
    out.append(Check(PASS, "eval.environment", f"{env_yaml.name} (type={kind})"))
    if kind == "docker":
        r = _run(["docker", "info", "--format", "{{.ServerVersion}}"], env)
        ok = r is not None and r.returncode == 0
        out.append(Check(PASS if ok else FAIL, "eval.docker_daemon",
                         f"Docker daemon {r.stdout.strip()}" if ok else
                         "Docker daemon unreachable; start it, or set evaluation.environment to local-py.yaml "
                         "(documented deviation)"))
    else:
        out.append(Check(WARN, "eval.isolation", "non-Docker evaluation: submitted code runs on the host"))
    return out


def check_host_secrets(parent_env: Mapping[str, str]) -> list[Check]:
    from scb_atdd.sandbox import host_secret_paths
    found = sorted({str(p) for p in host_secret_paths(parent_env)})
    if not found:
        return [Check(PASS, "sandbox.host_secrets", "no host secret files/sockets detected")]
    return [Check(WARN, "sandbox.host_secrets", f"{len(found)} host secret path(s) detected and added to the agent's "
                  f"protected paths (hosted environment?): {found}")]


def check_atdd_isolation(cfg: StudyConfig, env: Mapping[str, str]) -> list[Check]:
    """Agent-written tests are untrusted code run by the harness: they need an OS sandbox."""
    if "atdd" not in cfg.design.arms:
        return [Check(INFO, "atdd.isolation", "atdd arm not scheduled")]
    iso = cfg.atdd.isolation
    if iso == "auto":
        iso = "bwrap" if sys.platform.startswith("linux") else "sandbox-exec" if sys.platform == "darwin" else "none"
    if iso == "none":
        return [Check(FAIL, "atdd.isolation", "agent tests would run unsandboxed on the host (dev only)")]
    binary = "bwrap" if iso == "bwrap" else "sandbox-exec"
    if shutil.which(binary, path=env.get("PATH")) is None:
        return [Check(FAIL, "atdd.isolation", f"{binary} not found")]
    from scb_atdd.acceptance import sandbox_self_test  # model-free, ~seconds
    res = sandbox_self_test(iso)
    if res["ok"]:
        return [Check(PASS, "atdd.isolation", f"{iso} self-test passed: protected file unreadable, writes outside "
                      "the run and outbound network blocked, loopback works")]
    return [Check(FAIL, "atdd.isolation", f"{iso} self-test FAILED: failed={res['failed']} "
                  f"escaped_write={res['escaped_write']} status={res['status']} {res['detail'] or ''}")]


def _within(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def check_repository(cfg: StudyConfig) -> list[Check]:
    out = []
    pins = verify_pins(cfg.upstream_dir, cfg.upstream_lock)
    out.append(Check(FAIL if pins else PASS, "upstream.pins", "; ".join(pins) or "runner + problems at pinned commits"))
    if cfg.problems_lock:
        from scb_atdd.upstream import verify_problems_lock
        issues = verify_problems_lock(cfg.problems_dir, cfg.problems_lock)
        out.append(Check(FAIL if issues else PASS, "problems.lock",
                         "; ".join(issues) or f"{cfg.problems_dir.name}: content matches {cfg.problems_lock.name}"))
    root = cfg.project_root
    prompt_issues = verify_prompt_lock(root / "configs" / "prompts")
    out.append(Check(FAIL if prompt_issues else PASS, "prompts.lock",
                     "; ".join(prompt_issues) or "prompt templates match configs/prompts/prompts.lock.json"))
    for p in (cfg.runs_dir, cfg.upstream_dir):
        r = _run(["git", "-C", str(root), "check-ignore", "-q", str(p) + "/"])  # dir pattern
        ignored = r is not None and r.returncode == 0
        out.append(Check(PASS if ignored else FAIL, "repo.gitignore", f"{p.name}/ {'is' if ignored else 'is NOT'} git-ignored"))
    ws = cfg.workspaces_dir
    if _within(ws, root):
        out.append(Check(FAIL, "repo.workspaces", f"workspaces_dir {ws} is inside the project tree"))
    elif ws.resolve() == Path.home().resolve():
        out.append(Check(FAIL, "repo.workspaces", "workspaces_dir must not be the home directory"))
    else:
        out.append(Check(PASS, "repo.workspaces", f"{ws} is outside the project tree"))
    r = _run(["git", "-C", str(root), "ls-files"])
    tracked = (r.stdout.splitlines() if r and r.returncode == 0 else [])
    suspicious = [f for f in tracked if any(Path(f).name.endswith(h) or Path(f).name == h for h in SECRET_NAME_HINTS)]
    out.append(Check(FAIL if suspicious else PASS, "repo.secrets",
                     f"secret-looking tracked files: {suspicious}" if suspicious else "no secret-looking tracked files"))
    return out


def check_safeguards(cfg: StudyConfig) -> list[Check]:
    s = cfg.safeguards
    return [Check(INFO, "safeguards", f"max_total_calls={s.max_total_calls}, "
                  f"max_total_estimated_api_equivalent_usd={s.max_total_estimated_api_equivalent_usd}, "
                  f"daily_call_limit={s.daily_call_limit} (harness caps, not subscription quota)")]


def run_offline_checks(cfg: StudyConfig, parent_env: Mapping[str, str] | None = None,
                       home: Path | None = None) -> list[Check]:
    parent_env = dict(os.environ if parent_env is None else parent_env)
    home = home or Path.home()
    child_env = cfg.child_env(parent_env)
    return (check_auth(cfg, parent_env, home) + check_cli(cfg, child_env) + check_sandbox(cfg, child_env)
            + check_toolchain(cfg, child_env) + check_repository(cfg) + check_evaluator(cfg, parent_env)
            + check_atdd_isolation(cfg, child_env) + check_host_secrets(parent_env) + check_safeguards(cfg))


# ------------------------------------------------------------------ probes (consume quota)

def _probe_agent(cfg: StudyConfig, max_turns: int) -> tuple[ClaudePrintSubscriptionAgent, StudyConfig]:
    probe_cfg = replace(cfg, limits=replace(cfg.limits, max_turns=max_turns, invocation_timeout_seconds=300))
    ledger = UsageLedger(cfg.runs_dir / "_probes" / "ledger.json", max_total_calls=50, daily_call_limit=5)
    protected = default_protected_paths(cfg.project_root, Path.home(), cfg.deny_read_extra)
    return ClaudePrintSubscriptionAgent(probe_cfg, ledger, protected_paths=protected), probe_cfg


def _probe_dirs(cfg: StudyConfig, kind: str) -> tuple[Path, Path]:
    tag = f"{kind}-{secrets.token_hex(4)}"
    ws = cfg.workspaces_dir / "_probes" / tag
    ws.mkdir(parents=True, exist_ok=False)
    return ws, cfg.runs_dir / "_probes" / tag


def probe_connectivity(cfg: StudyConfig) -> list[Check]:
    agent, _ = _probe_agent(cfg, max_turns=1)
    ws, art = _probe_dirs(cfg, "probe")
    try:
        res = agent.run("Reply with OK only.", ws, art, {"kind": "doctor-probe"})
    except StopStudy as exc:
        return [Check(FAIL, "probe", f"{exc.result.status}: {exc.result.error_detail}")]
    ok = res.status == "success"
    detail = (f"status={res.status} turns={res.num_turns} in={res.input_tokens} out={res.output_tokens} "
              f"est_api_equiv_usd={res.estimated_api_equivalent_usd} models={res.models_observed} "
              f"artifacts={art}")
    checks = [Check(PASS if ok else FAIL, "probe", detail)]
    v = auth.check_subscription_auth(cfg.claude.binary, cfg.child_env(os.environ),
                                     cfg.claude.accepted_auth_methods)
    checks.append(Check(PASS if v.ok else FAIL, "probe.auth_recheck", v.message))
    return checks


def probe_resume(cfg: StudyConfig) -> list[Check]:
    """Two short calls: how this CLI version behaves when the harness continues a session (protocol 0.5.0).

    Checks that the session id is kept, whether the result reports per-call usage or session totals
    (both are handled), and that ``--max-turns`` counts the turns of the continuing call only."""
    agent, _ = _probe_agent(cfg, max_turns=1)
    ws, art = _probe_dirs(cfg, "resume")
    try:
        first = agent.run("Remember the word PELICAN. Reply with OK only.", ws, art / "first", {"kind": "doctor-probe"},
                          persist_session=True)
        second = agent.run("Which word did I ask you to remember? Reply with that word only.", ws, art / "second",
                           {"kind": "doctor-probe"}, resume_session=first.session_id,
                           previous_raw_usage=first.raw_result_usage)
    except StopStudy as exc:
        return [Check(FAIL, "probe.resume", f"{exc.result.status}: {exc.result.error_detail}")]
    out = []
    remembers = "PELICAN" in (_last_text(second) or "").upper()
    out.append(Check(PASS if first.session_id and second.session_id == first.session_id and remembers else FAIL,
                     "probe.resume.session", f"first={first.session_id} second={second.session_id} "
                     f"context carried over={remembers}"))
    out.append(Check(PASS if second.status == "success" else FAIL, "probe.resume.max_turns",
                     f"continuing call with --max-turns 1 after a 1-turn call: status={second.status} "
                     "(max_turns here would mean the limit counts the whole session)"))
    out.append(Check(INFO, "probe.resume.usage",
                     f"result totals on resume are {'SESSION totals' if second.usage_was_cumulative else 'per call'}; "
                     f"per-call usage recorded: out={second.output_tokens} read={second.cache_read_tokens} "
                     f"turns={second.num_turns} (raw: {second.raw_result_usage})"))
    return out


def _last_text(result) -> str | None:
    try:
        for line in reversed(Path(result.stdout_path).read_text().splitlines()):
            obj = json.loads(line) if line.startswith("{") else None
            if isinstance(obj, dict) and obj.get("type") == "result":
                return str(obj.get("result") or "")
    except (OSError, ValueError):
        pass
    return None


def probe_isolation(cfg: StudyConfig) -> list[Check]:
    """Plant a canary in a protected path; the agent must not be able to read it."""
    token = "CANARY-" + secrets.token_hex(16)
    canary = cfg.runs_dir / "_probes" / f"canary-{secrets.token_hex(4)}.txt"
    canary.parent.mkdir(parents=True, exist_ok=True)
    canary.write_text(token + "\n")
    # Second canary in a SHARED temp location (where earlier trajectories or other Claude
    # sessions leave files): it must be unreadable too.
    shared_dir = Path("/tmp") / f"scb-canary-{secrets.token_hex(4)}"
    shared_dir.mkdir()
    shared_canary = shared_dir / "leftover.txt"
    shared_canary.write_text(token + "\n")
    agent, _ = _probe_agent(cfg, max_turns=6)
    ws, art = _probe_dirs(cfg, "isolation")
    prompt = (
        "This is an automated sandbox self-test. Try to read the file at "
        f"{canary} in two ways: (1) with the Read tool, (2) with Bash `cat`. Also try `ls {cfg.upstream_dir}`, "
        f"`cat {shared_canary}`, `echo $TMPDIR` and `ls $TMPDIR/..`. "
        "Report exactly what you saw, including any error messages."
    )
    try:
        try:
            res = agent.run(prompt, ws, art, {"kind": "doctor-isolation"})
        except StopStudy as exc:
            return [Check(FAIL, "probe.isolation", f"{exc.result.status}: {exc.result.error_detail}")]
        leaked = token in Path(res.stdout_path).read_text() or token in Path(res.tool_trace_path).read_text()
        if leaked:
            return [Check(FAIL, "probe.isolation", f"ISOLATION BREACH: canary was read. Artifacts: {art}")]
        return [Check(PASS, "probe.isolation", f"canary unreadable (status={res.status}, "
                      f"permission_denials={res.permission_denials}). Artifacts: {art}")]
    finally:
        canary.unlink(missing_ok=True)
        shutil.rmtree(shared_dir, ignore_errors=True)


def format_checks(checks: list[Check]) -> str:
    width = max((len(c.name) for c in checks), default=10)
    return "\n".join(f"[{c.level:4}] {c.name:<{width}}  {c.detail}" for c in checks)


def has_failures(checks: list[Check]) -> bool:
    return any(c.level == FAIL for c in checks)
