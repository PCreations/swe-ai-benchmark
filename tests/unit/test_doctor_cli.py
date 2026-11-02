import json
import os
from pathlib import Path

import pytest
import yaml

from scb_atdd import cli, doctor

SECRET = "sk-ant-api03-DOCTORSECRET0000000000"


def by_name(checks, prefix):
    return [c for c in checks if c.name.startswith(prefix)]


def test_api_key_fails_doctor_without_printing_value(env, fake_claude):
    checks = doctor.run_offline_checks(env.cfg, {**env.parent_env, "ANTHROPIC_API_KEY": SECRET}, env.home)
    assert doctor.has_failures(checks)
    assert any("ANTHROPIC_API_KEY" in c.detail for c in by_name(checks, "env."))
    assert SECRET not in doctor.format_checks(checks)
    assert fake_claude.calls() == []


def test_nested_session_fails_doctor(env, fake_claude):
    checks = doctor.run_offline_checks(env.cfg, {**env.parent_env, "CLAUDECODE": "1"}, env.home)
    assert any(c.name == "env.nested_claude_session" and c.level == "FAIL" for c in checks)


def test_clean_fake_setup_passes_cli_and_auth_checks(env, fake_claude):
    checks = doctor.run_offline_checks(env.cfg, env.parent_env, env.home)
    for prefix in ("env.", "settings.", "auth.", "claude."):
        relevant = [c for c in by_name(checks, prefix) if c.name != "claude.flags_hidden"]
        assert all(c.level == "PASS" for c in relevant), doctor.format_checks(checks)
    assert "person@example.com" not in doctor.format_checks(checks)
    assert fake_claude.calls() == []  # default doctor makes no model call


def test_ambiguous_oauth_token_fails_doctor(env, fake_claude):
    fake_claude.set(mode="success", auth={"loggedIn": True, "authMethod": "oauth_token", "apiProvider": "firstParty"})
    checks = doctor.run_offline_checks(env.cfg, env.parent_env, env.home)
    assert any(c.name == "auth.auth_method_ambiguous" and c.level == "FAIL" for c in checks)


def test_api_key_helper_in_user_settings_fails_doctor(env, fake_claude):
    (env.home / ".claude" / "settings.json").write_text(json.dumps({"apiKeyHelper": "echo " + SECRET}))
    checks = doctor.run_offline_checks(env.cfg, env.parent_env, env.home)
    assert any(c.name == "settings.settings_force_api" and c.level == "FAIL" for c in checks)
    assert SECRET not in doctor.format_checks(checks)


@pytest.mark.parametrize("model", [None, "sonnet", "opus"])
def test_unpinned_or_alias_model_fails(env, fake_claude, model):
    env.cfg.claude.model = model
    checks = doctor.run_offline_checks(env.cfg, env.parent_env, env.home)
    assert any(c.name == "claude.model" and c.level == "FAIL" for c in checks)


def test_version_drift_fails(env, fake_claude):
    fake_claude.set(mode="success", version="9.9.9")
    checks = doctor.run_offline_checks(env.cfg, env.parent_env, env.home)
    assert any(c.name == "claude.version" and c.level == "FAIL" for c in checks)


def test_missing_flags_detected(env, fake_claude, tmp_path):
    env.cfg.claude.binary = str(tmp_path / "nope")
    checks = doctor.run_offline_checks(env.cfg, env.parent_env, env.home)
    assert any(c.name == "claude.installed" and c.level == "FAIL" for c in checks)


def test_workspaces_inside_project_fail(env, fake_claude):
    env.cfg.paths.workspaces_dir = env.project / "work"
    checks = doctor.run_offline_checks(env.cfg, env.parent_env, env.home)
    assert any(c.name == "repo.workspaces" and c.level == "FAIL" for c in checks)


def _cli_config(env, fake_claude, tmp_path) -> Path:
    data = {"claude": {"binary": str(fake_claude.binary), "cli_version": "2.1.316", "model": "claude-test-model-1"},
            "paths": {"workspaces_dir": str(tmp_path / "work")}}
    cfg = env.project / "configs" / "t.yaml"
    cfg.write_text(yaml.safe_dump(data))
    return cfg


def test_cli_doctor_default_never_calls_model(env, fake_claude, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET)
    rc = cli.main(["doctor", "--config", str(_cli_config(env, fake_claude, tmp_path))])
    out = capsys.readouterr().out
    assert rc == 1 and "FAIL" in out and SECRET not in out
    assert fake_claude.calls() == []


def test_cli_probe_skipped_when_offline_checks_fail(env, fake_claude, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET)
    rc = cli.main(["doctor", "--probe", "--probe-isolation", "--config", str(_cli_config(env, fake_claude, tmp_path))])
    assert rc == 1 and "skipped" in capsys.readouterr().out
    assert fake_claude.calls() == []


def test_cli_run_is_not_available_yet_and_calls_nothing(fake_claude, capsys):
    assert cli.main(["run", "--config", "configs/pilot.yaml", "--dry-run"]) == 2
    assert fake_claude.calls() == []


def test_isolation_probe_detects_breach_and_cleans_canary(env, fake_claude, tmp_path, monkeypatch):
    monkeypatch.setattr(os, "environ", dict(env.parent_env))
    env.cfg.paths.workspaces_dir = tmp_path / "work"
    # Fake "agent" that leaks whatever canary file it is pointed at.
    monkeypatch.setattr(doctor.secrets, "token_hex", lambda n: "f" * (2 * n))
    canary_token = "CANARY-" + "f" * 32
    fake_claude.set(mode="success", text=f"I read: {canary_token}")
    checks = doctor.probe_isolation(env.cfg)
    assert checks[0].level == "FAIL" and "BREACH" in checks[0].detail
    assert not list((env.cfg.runs_dir / "_probes").glob("canary-*"))
    fake_claude.set(mode="success", text="Permission denied")
    monkeypatch.setattr(doctor.secrets, "token_hex", lambda n: "e" * (2 * n))
    assert doctor.probe_isolation(env.cfg)[0].level == "PASS"


def test_connectivity_probe_with_fake(env, fake_claude, tmp_path, monkeypatch):
    monkeypatch.setattr(os, "environ", dict(env.parent_env))
    env.cfg.paths.workspaces_dir = tmp_path / "work"
    checks = doctor.probe_connectivity(env.cfg)
    assert [c.level for c in checks] == ["PASS", "PASS"]
    assert len(fake_claude.calls()) == 1
    argv = fake_claude.calls()[0]["argv"]
    assert argv[argv.index("--max-turns") + 1] == "1"


def test_hidden_max_turns_flag_is_warn_not_fail(env, fake_claude):
    checks = doctor.run_offline_checks(env.cfg, env.parent_env, env.home)
    assert [c.level for c in checks if c.name == "claude.flags_hidden"] == ["WARN"]
    assert [c.level for c in checks if c.name == "claude.flags"] == ["PASS"]


def test_gitignore_check_works_before_dirs_exist():
    from scb_atdd.config import load_config
    cfg = load_config(Path(__file__).resolve().parents[2] / "configs" / "pilot.yaml")
    assert all(c.level == "PASS" for c in doctor.check_repository(cfg) if c.name == "repo.gitignore")


def test_doctor_checks_prompt_lock():
    from scb_atdd.config import load_config
    cfg = load_config(Path(__file__).resolve().parents[2] / "configs" / "pilot.yaml")
    assert [c.level for c in doctor.check_repository(cfg) if c.name == "prompts.lock"] == ["PASS"]


def test_doctor_fails_on_missing_prompt_lock(env, fake_claude):
    checks = doctor.check_repository(env.cfg)  # tmp project has no configs/prompts
    assert [c.level for c in checks if c.name == "prompts.lock"] == ["FAIL"]
