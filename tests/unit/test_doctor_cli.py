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
    (env.home / ".claude-scb").mkdir()
    env.cfg.claude.config_dir = str(env.home / ".claude-scb")
    checks = doctor.run_offline_checks(env.cfg, env.parent_env, env.home)
    for prefix in ("env.", "settings.", "auth.", "claude."):
        relevant = [c for c in by_name(checks, prefix) if c.name != "claude.flags_hidden"]
        assert all(c.level == "PASS" or (c.name.startswith("auth.account") and c.level == "INFO")
                   for c in relevant), doctor.format_checks(checks)
    assert "person@example.com" not in doctor.format_checks(checks)
    assert "p***@example.com" in doctor.format_checks(checks)  # recognizable account, masked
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


def test_cli_dry_run_never_calls_and_reports_preflight(fake_claude, capsys):
    rc = cli.main(["run", "--config", str(Path(__file__).resolve().parents[2] / "configs" / "pilot.yaml"), "--dry-run"])
    out = capsys.readouterr().out
    assert rc == 1 and "PREFLIGHT FAILED (no model call made)" in out and "with every repair and QA round" in out
    assert fake_claude.calls() == []


@pytest.mark.parametrize("args,cap,expected", [
    (["--dry-run"], 10, "--dry-run: no model call made"),
    ([], 10, "requires --yes"),
    (["--yes"], 0, "allows no further call"),
])
def test_cli_run_requires_explicit_authorization(env, fake_claude, tmp_path, monkeypatch, capsys, args, cap, expected):
    from scb_atdd import study
    monkeypatch.setattr(study, "preflight", lambda cfg: [])
    monkeypatch.setattr(study, "plan", lambda cfg: {"planned_calls": 4, "calls_already_used": 0})
    monkeypatch.setattr(study, "format_plan", lambda p: "PLAN")
    monkeypatch.setattr(study, "run_study", lambda cfg: pytest.fail("must not run"))
    cfg_path = _cli_config(env, fake_claude, tmp_path)
    data = yaml.safe_load(cfg_path.read_text())
    data["safeguards"] = {"max_total_calls": cap}
    cfg_path.write_text(yaml.safe_dump(data))
    cli.main(["run", "--config", str(cfg_path), *args])
    assert expected in capsys.readouterr().out
    assert fake_claude.calls() == []


def test_cli_resume_requires_started_study(env, fake_claude, tmp_path, capsys):
    assert cli.main(["resume", "--config", str(_cli_config(env, fake_claude, tmp_path))]) == 2
    assert "nothing to resume" in capsys.readouterr().err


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


def test_evaluator_checks(env, fake_claude, tmp_path):
    import yaml as _y
    envfile = env.project / "e.yaml"
    env.cfg.evaluation.environment = envfile
    envfile.write_text(_y.safe_dump({"type": "docker"}))
    checks = doctor.check_evaluator(env.cfg, {"PATH": str(tmp_path / "nodocker")})
    levels = {c.name: c.level for c in checks}
    assert levels["eval.installed"] == "FAIL" and levels["eval.docker_daemon"] == "FAIL"
    envfile.write_text(_y.safe_dump({"type": "local"}))
    assert {c.name: c.level for c in doctor.check_evaluator(env.cfg, {})}["eval.isolation"] == "WARN"


def test_doctor_flags_an_account_other_than_the_pinned_one(env, fake_claude):
    pin = env.cfg.runs_dir / env.cfg.study_id / "account.json"
    pin.parent.mkdir(parents=True)
    pin.write_text(json.dumps({"account_fingerprint": "0000000000000000"}))
    checks = doctor.run_offline_checks(env.cfg, env.parent_env, env.home)
    [c] = [c for c in checks if c.name == "auth.account_pin"]
    assert c.level == "FAIL" and "log back in" in c.detail


def test_doctor_explains_the_bench_login_directory(env, fake_claude):
    checks = {c.name: c for c in doctor.run_offline_checks(env.cfg, env.parent_env, env.home)}
    assert checks["claude.config_dir"].level == "WARN" and "shared with" in checks["claude.config_dir"].detail
    env.cfg.claude.config_dir = str(env.home / ".claude-scb")
    checks = {c.name: c for c in doctor.run_offline_checks(env.cfg, env.parent_env, env.home)}
    assert checks["claude.config_dir"].level == "FAIL" and "claude auth login" in checks["claude.config_dir"].detail


def test_probe_resume_reports_session_behaviour(env, fake_claude, monkeypatch):
    fake_claude.set(mode="success", text="PELICAN")
    from conftest import make_agent
    monkeypatch.setattr(doctor, "_probe_dirs", lambda cfg, kind: (env.workspace, env.artifacts))
    monkeypatch.setattr(doctor, "_probe_agent", lambda cfg, max_turns: (make_agent(env)[0], cfg))
    checks = {c.name: c for c in doctor.probe_resume(env.cfg)}
    assert checks["probe.resume.session"].level == "PASS"
    assert checks["probe.resume.max_turns"].level == "PASS"
    assert "per call" in checks["probe.resume.usage"].detail
    argv = fake_claude.calls()[-1]["argv"]
    assert "--resume" in argv
