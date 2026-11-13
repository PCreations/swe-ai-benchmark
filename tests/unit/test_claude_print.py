import json
import os
import signal
import threading
import time
from pathlib import Path

import pytest

from conftest import make_agent
from scb_atdd import claude_print as cp
from scb_atdd.auth import AuthError
from scb_atdd.config import FORBIDDEN_CLI_FLAGS, ConfigError
from scb_atdd.sandbox import IsolationError
from scb_atdd.telemetry import BudgetExceeded

ID = {"problem": "p", "arm": "baseline", "rep": "1", "checkpoint": "checkpoint_1"}


def _run(e, prompt="Implement the spec."):
    agent, ledger = make_agent(e)
    return agent.run(prompt, e.workspace, e.artifacts, ID), ledger


def test_success_parses_usage_and_records_contract(env, fake_claude):
    res, ledger = _run(env)
    assert res.status == cp.SUCCESS and not res.is_infra_censored
    assert (res.input_tokens, res.output_tokens, res.cache_creation_tokens, res.cache_read_tokens) == (100, 20, 5, 50)
    assert res.estimated_api_equivalent_usd == pytest.approx(0.0123)
    assert res.subscription_incremental_cost is None and res.session_id  # recorded, never reused across deliveries
    assert res.models_observed == ["claude-test-model-1"]
    assert res.auth_mode_observed == "claude.ai" and res.api_key_source_observed == "none"
    assert res.cli_version == "2.1.316" and res.num_turns == 2
    for p in (res.stdout_path, res.stderr_path, res.tool_trace_path):
        assert Path(p).exists()
    saved = json.loads((env.artifacts / "invocation.json").read_text())
    assert saved["status"] == "success" and saved["identity"] == ID
    assert ledger.state.total_calls == 1
    assert len(fake_claude.calls()) == 1


def test_argv_flags_and_no_forbidden_flags(env, fake_claude):
    _run(env)
    argv = fake_claude.calls()[0]["argv"]
    for flag in ("-p", "--no-session-persistence", "--strict-mcp-config", "--disable-slash-commands",
                 "--restricted", "--safe-mode"):
        assert flag in argv
    assert argv[argv.index("--model") + 1] == "claude-test-model-1"
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
    assert argv[argv.index("--max-turns") + 1] == "60"
    assert "WebFetch" in argv[argv.index("--disallowedTools") + 1]
    assert json.loads(argv[argv.index("--mcp-config") + 1]) == {"mcpServers": {}}
    assert not set(argv) & set(FORBIDDEN_CLI_FLAGS)
    assert "bypassPermissions" not in argv


def test_child_env_has_no_billing_vars_and_cwd_is_workspace(env, fake_claude):
    _run(env)
    call = fake_claude.calls()[0]
    assert not [k for k in call["env"] if k.startswith("ANTHROPIC_") or k.startswith("CLAUDE_CODE_USE")]
    assert "CLAUDECODE" not in call["env"]
    assert call["env"]["DISABLE_AUTOUPDATER"] == "1"
    assert Path(call["cwd"]).resolve() == env.workspace.resolve()


def test_api_key_in_parent_env_blocks_before_any_call(env, fake_claude):
    agent, ledger = make_agent(env, parent_env={**env.parent_env, "ANTHROPIC_API_KEY": "sk-ant-xxxxxxxxxxxx"})
    with pytest.raises(AuthError, match="ANTHROPIC_API_KEY"):
        agent.run("x", env.workspace, env.artifacts, ID)
    assert fake_claude.calls() == [] and ledger.state.total_calls == 0


def test_nested_session_blocks_before_any_call(env, fake_claude):
    agent, _ = make_agent(env, parent_env={**env.parent_env, "CLAUDECODE": "1"})
    with pytest.raises(AuthError, match="nested|independent"):
        agent.run("x", env.workspace, env.artifacts, ID)
    assert fake_claude.calls() == []


def test_non_subscription_auth_blocks_before_any_call(env, fake_claude):
    fake_claude.set(mode="success", auth={"loggedIn": True, "authMethod": "api_key", "apiProvider": "firstParty"})
    agent, ledger = make_agent(env)
    with pytest.raises(AuthError):
        agent.run("x", env.workspace, env.artifacts, ID)
    assert fake_claude.calls() == [] and ledger.state.total_calls == 0


def test_prompt_is_never_shell_interpreted(env, fake_claude, tmp_path):
    canary = tmp_path / "pwned"
    prompt = f"Spec with $(touch {canary}) and `touch {canary}` ; touch {canary} && echo 'q\"uote'"
    _run(env, prompt)
    assert not canary.exists()
    assert fake_claude.calls()[0]["stdin"] == prompt


def test_prompt_via_argv_is_single_element_after_double_dash(env, fake_claude):
    env.cfg.claude.prompt_via = "argv"
    res, _ = _run(env, "hello; rm -rf /")
    argv = fake_claude.calls()[0]["argv"]
    assert argv[-2:] == ["--", "hello; rm -rf /"]
    assert res.argv[-1] == "<prompt>"


def test_extra_text_around_json_is_tolerated(env, fake_claude):
    fake_claude.set(mode="extra_text")
    assert _run(env)[0].status == cp.SUCCESS


def test_single_json_object_output_format(env, fake_claude):
    env.cfg.claude.output_format = "json"
    fake_claude.set(mode="json_single")
    res, _ = _run(env)
    assert res.status == cp.SUCCESS and res.input_tokens == 100
    assert "--verbose" not in fake_claude.calls()[0]["argv"]


def test_missing_fields_become_null_not_zero(env, fake_claude):
    fake_claude.set(mode="missing_fields")
    res, ledger = _run(env)
    assert res.status == cp.SUCCESS
    assert res.input_tokens is None and res.estimated_api_equivalent_usd is None
    assert ledger.state.total_estimated_api_equivalent_usd == 0


def test_malformed_output_is_infra_censored_not_fatal(env, fake_claude):
    fake_claude.set(mode="malformed")
    res, _ = _run(env)
    assert res.status == cp.MALFORMED_OUTPUT and res.is_infra_censored and not res.is_fatal


@pytest.mark.parametrize("mode,status", [
    ("auth_error", cp.AUTH_FAILURE),
    ("quota", cp.QUOTA_EXHAUSTED),
    ("credit", cp.PAID_CREDIT_OFFERED),
    ("success_api_key_source", cp.API_KEY_DETECTED),
    ("success_wrong_model", cp.MODEL_MISMATCH),
])
def test_fatal_conditions_stop_cleanly_without_retry_or_fallback(env, fake_claude, mode, status):
    if mode == "success_api_key_source":
        fake_claude.set(mode="success", api_key_source="ANTHROPIC_API_KEY")
    elif mode == "success_wrong_model":
        fake_claude.set(mode="success", model="claude-other-model")
    else:
        fake_claude.set(mode=mode)
    agent, ledger = make_agent(env)
    with pytest.raises(cp.StopStudy) as exc:
        agent.run("x", env.workspace, env.artifacts, ID)
    assert exc.value.result.status == status
    assert len(fake_claude.calls()) == 1  # exactly one attempt: no retry, no fallback
    assert json.loads((env.artifacts / "invocation.json").read_text())["status"] == status
    assert ledger.state.calls_by_status == {status: 1}
    argv = fake_claude.calls()[0]["argv"]
    assert "--fallback-model" not in argv and "--continue" not in argv


def test_max_turns_is_an_agent_outcome_not_infra(env, fake_claude):
    fake_claude.set(mode="max_turns")
    res, _ = _run(env)
    assert res.status == cp.MAX_TURNS and not res.is_infra_censored and not res.is_fatal


def test_overloaded_is_infra_but_not_fatal(env, fake_claude):
    fake_claude.set(mode="overloaded")
    res, _ = _run(env)
    assert res.status == cp.API_OVERLOADED and res.is_infra_censored and not res.is_fatal


def test_agent_text_mentioning_rate_limit_is_not_misclassified(env, fake_claude):
    fake_claude.set(mode="success", text="Implemented the rate limit: 429 returned when limit reached.")
    assert _run(env)[0].status == cp.SUCCESS


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:  # zombie reaped later counts as dead
        with open(f"/proc/{pid}/stat") as fh:
            return fh.read().split()[2] != "Z"
    except FileNotFoundError:
        return False


def _wait_dead(pid: int, seconds: float = 5) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    return False


def test_timeout_kills_whole_process_group(env, fake_claude, tmp_path):
    pid_file = tmp_path / "child.pid"
    fake_claude.set(mode="sleep", child_pid_path=str(pid_file))
    env.cfg.limits.invocation_timeout_seconds = 1.5
    res, ledger = _run(env)
    assert res.status == cp.TIMEOUT and not res.is_infra_censored and not res.is_fatal  # budget outcome
    assert _wait_dead(int(pid_file.read_text()))
    assert ledger.state.total_calls == 1


@pytest.mark.parametrize("sig,exc_type", [(signal.SIGINT, KeyboardInterrupt), (signal.SIGTERM, SystemExit)])
def test_interrupt_kills_child_persists_artifacts_and_reraises(env, fake_claude, tmp_path, sig, exc_type):
    from scb_atdd.cli import _sigterm_to_exit
    pid_file = tmp_path / "child.pid"
    fake_claude.set(mode="sleep", child_pid_path=str(pid_file))
    old = signal.signal(signal.SIGTERM, _sigterm_to_exit)

    def fire():
        while not pid_file.exists():
            time.sleep(0.05)
        os.kill(os.getpid(), sig)

    threading.Thread(target=fire, daemon=True).start()
    agent, _ = make_agent(env)
    try:
        with pytest.raises(exc_type):
            agent.run("x", env.workspace, env.artifacts, ID)
    finally:
        signal.signal(signal.SIGTERM, old)
    assert json.loads((env.artifacts / "invocation.json").read_text())["status"] == cp.INTERRUPTED
    assert _wait_dead(int(pid_file.read_text()))


def test_cli_version_drift_blocks_call(env, fake_claude):
    fake_claude.set(mode="success", version="2.2.0")
    agent, ledger = make_agent(env)
    with pytest.raises(cp.CliVersionMismatch):
        agent.run("x", env.workspace, env.artifacts, ID)
    assert fake_claude.calls() == [] and ledger.state.total_calls == 0


@pytest.mark.parametrize("field", ["model", "cli_version"])
def test_unpinned_model_or_version_blocks_call(env, fake_claude, field):
    setattr(env.cfg.claude, field, None)
    agent, _ = make_agent(env)
    with pytest.raises(ConfigError):
        agent.run("x", env.workspace, env.artifacts, ID)
    assert fake_claude.calls() == []


def test_call_cap_blocks_further_calls(env, fake_claude):
    agent, ledger = make_agent(env, max_total_calls=1)
    agent.run("x", env.workspace, env.artifacts, ID)
    with pytest.raises(BudgetExceeded):
        agent.run("x", env.workspace, env.artifacts, ID)
    assert len(fake_claude.calls()) == 1


def test_zero_call_budget_means_no_call(env, fake_claude):
    agent, _ = make_agent(env, max_total_calls=0)
    with pytest.raises(BudgetExceeded):
        agent.run("x", env.workspace, env.artifacts, ID)
    assert fake_claude.calls() == []


def test_ledger_aggregates_estimated_cost_across_calls(env, fake_claude):
    agent, ledger = make_agent(env)
    for i in range(3):
        agent.run("x", env.workspace, env.artifacts / str(i), ID)
    assert ledger.state.total_calls == 3
    assert ledger.state.total_estimated_api_equivalent_usd == pytest.approx(3 * 0.0123)


def test_changeset_and_snapshot_digests(env, fake_claude):
    (env.workspace / "existing.py").write_text("x = 1\n")
    fake_claude.set(mode="success", write_files={"app/main.py": "print('hi')\n", ".claude/settings.json": "{}"})
    res, _ = _run(env)
    assert res.changeset_paths == ["A app/main.py"]  # .claude/* ignored like upstream snapshots
    assert res.initial_snapshot_sha256 != res.final_snapshot_sha256


def test_secrets_redacted_in_persisted_stdout(env, fake_claude):
    fake_claude.set(mode="secret_in_output")
    res, _ = _run(env)
    text = Path(res.stdout_path).read_text()
    assert "sk-ant-api03" not in text and "me@example.com" not in text


def test_workspace_inside_project_tree_is_refused_before_call(env, fake_claude):
    ws = env.project / "runs" / "ws"
    ws.mkdir(parents=True)
    agent, ledger = make_agent(env)
    with pytest.raises(IsolationError):
        agent.run("x", ws, env.artifacts, ID)
    assert fake_claude.calls() == [] and ledger.state.total_calls == 0


def test_symlink_escape_is_refused_before_call(env, fake_claude):
    (env.workspace / "peek").symlink_to(env.project)
    agent, _ = make_agent(env)
    with pytest.raises(IsolationError, match="symlink"):
        agent.run("x", env.workspace, env.artifacts, ID)
    assert fake_claude.calls() == []


def test_settings_file_written_outside_workspace_with_protections(env, fake_claude):
    _run(env)
    argv = fake_claude.calls()[0]["argv"]
    settings_path = Path(argv[argv.index("--settings") + 1])
    assert env.workspace.resolve() not in settings_path.resolve().parents
    s = json.loads(settings_path.read_text())
    assert s["sandbox"]["failIfUnavailable"] is True and s["sandbox"]["allowUnsandboxedCommands"] is False
    assert "/" + str(env.project.resolve()) in s["sandbox"]["filesystem"]["denyRead"]


def test_protected_path_references_in_tool_calls_are_flagged(env, fake_claude):
    target = str(env.project.resolve() / "upstream" / "scb-problems" / "file_backup" / "tests")
    fake_claude.set(mode="success", tool_use=["Bash", {"command": f"ls {target}"}])
    res, _ = _run(env)
    assert res.protected_path_references
    assert json.loads(Path(res.tool_trace_path).read_text().splitlines()[0])["name"] == "Bash"


def test_build_argv_rejects_forbidden_extra_args(env):
    env.cfg.claude.extra_args = ["--fallback-model", "haiku"]
    with pytest.raises(ConfigError):
        cp.build_argv(env.cfg, Path("/tmp/s.json"), None)


@pytest.mark.parametrize("observed,ok", [
    (["claude-test-model-1"], True),
    (["claude-test-model-1-20260101"], True),
    (["claude-test-model-1[1m]"], True),
    (["claude-test-model-10"], False),
    (["claude-other"], False),
])
def test_model_matching(observed, ok):
    assert cp.model_matches("claude-test-model-1", observed) is ok


def test_pytest_decorators_in_output_do_not_break_parsing_and_files_stay_valid_json(env, fake_claude):
    """Regression (pilot 2026-11-03): redacting raw JSON turned '\\n@pytest.fixture' into an invalid escape,
    so a successful TEST phase was misclassified as malformed_output."""
    code = "Wrote tests:\n@pytest.fixture\ndef schedule(): ...\n@pytest.mark.parametrize('x', [1])\nmail me@example.com"
    fake_claude.set(mode="success", text=code,
                    tool_use=["Write", {"file_path": "tests/acceptance/test_x.py",
                                        "content": "import pytest\n@pytest.fixture\ndef f(): ...\n"}])
    res, _ = _run(env)
    assert res.status == cp.SUCCESS and res.num_turns == 2
    for path in (res.stdout_path, res.tool_trace_path):
        for line in Path(path).read_text().splitlines():
            if line.startswith("{"):
                json.loads(line)  # persisted copies stay valid JSON
    out = Path(res.stdout_path).read_text()
    assert "me@example.com" not in out and "@pytest.fixture" in out
    assert json.loads(Path(res.tool_trace_path).read_text().splitlines()[0])["name"] == "Write"


def test_each_invocation_gets_a_fresh_private_tmpdir_and_shared_temp_is_protected(env, fake_claude, tmp_path):
    """Regression (pilot 2026-11-05): agents shared Claude Code's temp root across trajectories."""
    user_tmp = tmp_path / "user-T"
    user_tmp.mkdir()
    stale = Path("/tmp") / "scb-stale-test-leftover"
    stale.mkdir(exist_ok=True)
    try:
        fake_claude.set(mode="success", write_tmp=True)
        agent, _ = make_agent(env, parent_env={**env.parent_env, "TMPDIR": str(user_tmp)})
        res = agent.run("x", env.workspace, env.artifacts, ID)
        calls = fake_claude.calls()
        child_env = calls[0]["env"]
        tmp = Path(child_env["TMPDIR"])
        assert child_env["CLAUDE_CODE_TMPDIR"] == str(tmp) and tmp.name.startswith("scb-")
        assert calls[1]["tmp_mode"] == "0o700"
        assert not tmp.exists()  # deleted after the invocation
        settings = json.loads((env.artifacts / "claude-settings.json").read_text())
        deny = settings["sandbox"]["filesystem"]["denyRead"]
        assert "/" + str(user_tmp.resolve()) in deny and "/" + str(stale.resolve()) in deny
        assert "/" + str(tmp) in settings["sandbox"]["filesystem"]["allowWrite"]
        assert not any(d == "/" + str(tmp) or str(tmp).startswith(d[1:] + "/") for d in deny)
        assert res.status == cp.SUCCESS
        fake_claude.record_path.unlink()
        agent.run("x", env.workspace, env.artifacts / "2", ID)
        assert Path(fake_claude.calls()[0]["env"]["TMPDIR"]) != tmp  # never shared between invocations
    finally:
        stale.rmdir()


# ------------------------------------------------------------------ account pin

SUB_AUTH = {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty", "subscriptionType": "max"}


def test_account_is_pinned_at_first_call_and_a_switch_is_refused_before_any_call(env, fake_claude, tmp_path):
    pin = tmp_path / "study" / "account.json"
    fake_claude.set(mode="success", auth={**SUB_AUTH, "email": "me@example.com", "orgId": "org-a"})
    agent, ledger = make_agent(env)
    agent.account_pin = pin
    res = agent.run("p", env.workspace, env.artifacts, ID)
    stored = pin.read_text()
    assert "me@example.com" not in stored and "org-a" not in stored  # hash only
    assert json.loads(stored)["account_fingerprint"] == res.account_fingerprint_observed
    assert res.subscription_type_observed == "max"
    agent.run("p", env.workspace, env.artifacts, ID)  # same account: fine
    fake_claude.set(mode="success", auth={**SUB_AUTH, "email": "other@example.com", "orgId": "org-b"})
    with pytest.raises(AuthError, match="account_changed"):
        agent.run("p", env.workspace, env.artifacts, ID)
    assert ledger.state.total_calls == 2  # refused before the call: nothing counted, nothing sent


def test_account_without_identity_is_refused_unless_explicitly_allowed(env, fake_claude):
    fake_claude.set(mode="success", auth=SUB_AUTH)
    agent, ledger = make_agent(env)
    with pytest.raises(AuthError, match="account_unidentified"):
        agent.run("p", env.workspace, env.artifacts, ID)
    assert ledger.state.total_calls == 0
    env.cfg.claude.require_account_identity = False
    assert agent.run("p", env.workspace, env.artifacts, ID).account_fingerprint_observed is None


# ------------------------------------------------------------------ dedicated bench login

def test_bench_config_dir_is_forced_for_every_claude_process_and_protected(env, fake_claude, tmp_path):
    from scb_atdd.sandbox import default_protected_paths
    bench = tmp_path / "bench-login"
    bench.mkdir()
    env.cfg.claude.config_dir = str(bench)
    agent, _ = make_agent(env, parent_env={**env.parent_env, "CLAUDE_CONFIG_DIR": str(tmp_path / "everyday")})
    agent.run("p", env.workspace, env.artifacts, ID)
    calls = fake_claude.calls()
    assert calls and all(c["env"]["CLAUDE_CONFIG_DIR"] == str(bench) for c in calls)  # version, auth, -p
    protected = default_protected_paths(env.project, env.home, env.cfg.deny_read_extra,
                                        env={"CLAUDE_CONFIG_DIR": str(tmp_path / "everyday")})
    assert bench.resolve() in protected and (tmp_path / "everyday").resolve() in protected
    assert env.home / ".claude" in protected  # the everyday login stays hidden too


def test_bench_config_dir_must_be_outside_project_and_workspaces(env):
    from scb_atdd.config import validate
    env.cfg.claude.config_dir = str(env.cfg.workspaces_dir / "login")
    with pytest.raises(ConfigError, match="outside workspaces_dir"):
        validate(env.cfg)
    env.cfg.claude.config_dir = str(env.project / "login")
    with pytest.raises(ConfigError, match="outside the project"):
        validate(env.cfg)


# ------------------------------------------------------------------ continued sessions (protocol 0.5.0)

def test_sessions_are_not_persisted_unless_asked(env, fake_claude):
    _run(env)
    argv = fake_claude.calls()[-1]["argv"]
    assert "--no-session-persistence" in argv and "--resume" not in argv


def test_harness_resumes_an_exact_session_and_keeps_it_persisted(env, fake_claude):
    agent, _ = make_agent(env)
    first = agent.run("TEST phase", env.workspace, env.artifacts / "a", ID, persist_session=True)
    assert first.session_id and "--no-session-persistence" not in fake_claude.calls()[-1]["argv"]
    second = agent.run("IMPLEMENT", env.workspace, env.artifacts / "b", ID, resume_session=first.session_id,
                       previous_raw_usage=first.raw_result_usage)
    argv = fake_claude.calls()[-1]["argv"]
    assert argv[argv.index("--resume") + 1] == first.session_id and "--no-session-persistence" not in argv
    assert second.resumed_session == first.session_id and second.session_id == first.session_id
    assert second.usage_was_cumulative is False


def test_resume_flag_stays_forbidden_in_user_extra_args(env):
    env.cfg.claude.extra_args = ["--resume", "abc"]
    with pytest.raises(ConfigError, match="--resume"):
        cp.build_argv(env.cfg, env.project / "s.json", None)
    env.cfg.claude.extra_args = []
    with pytest.raises(ConfigError, match="invalid session id"):
        cp.build_argv(env.cfg, env.project / "s.json", None, resume="x; rm -rf /")


def test_session_totals_on_resume_are_turned_into_per_call_usage(env, fake_claude):
    fake_claude.set(mode="success", cumulative_usage=True)
    agent, _ = make_agent(env)
    first = agent.run("TEST phase", env.workspace, env.artifacts / "a", ID, persist_session=True)
    second = agent.run("IMPLEMENT", env.workspace, env.artifacts / "b", ID, resume_session=first.session_id,
                       previous_raw_usage=first.raw_result_usage)
    assert second.usage_was_cumulative is True
    assert (second.cache_read_tokens, second.cache_creation_tokens, second.input_tokens) == (50, 5, 100)
    assert second.output_tokens == 20 and second.num_turns == 2
    assert second.estimated_api_equivalent_usd == pytest.approx(0.0123)
    assert second.raw_result_usage["output_tokens"] == 40  # the CLI's own figure is kept too
