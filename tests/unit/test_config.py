from pathlib import Path

import pytest
import yaml

from scb_atdd.config import ConfigError, load_config

REPO = Path(__file__).resolve().parents[2]


def _write(tmp_path: Path, data: dict) -> Path:
    (tmp_path / "configs").mkdir(exist_ok=True)
    p = tmp_path / "configs" / "c.yaml"
    p.write_text(yaml.safe_dump(data))
    return p


def test_repository_pilot_config_loads_and_allows_no_calls():
    cfg = load_config(REPO / "configs" / "pilot.yaml")
    assert cfg.project_root == REPO
    assert cfg.safeguards.max_total_calls == 0
    assert cfg.claude.model is None and cfg.claude.cli_version is None  # must be pinned by the user
    assert "WebFetch" in cfg.claude.disallowed_tools and "WebSearch" in cfg.claude.disallowed_tools
    assert cfg.claude.permission_mode == "dontAsk"


def test_relative_paths_resolve_against_project_root(tmp_path):
    cfg = load_config(_write(tmp_path, {"paths": {"runs_dir": "runs"}}))
    assert cfg.runs_dir == tmp_path / "runs"


@pytest.mark.parametrize("flag", ["--bare", "--dangerously-skip-permissions", "--fallback-model=haiku",
                                  "--continue", "--resume", "--max-budget-usd"])
def test_forbidden_flags_rejected(tmp_path, flag):
    with pytest.raises(ConfigError):
        load_config(_write(tmp_path, {"claude": {"extra_args": [flag]}}))


def test_bypass_permissions_rejected(tmp_path):
    with pytest.raises(ConfigError):
        load_config(_write(tmp_path, {"claude": {"permission_mode": "bypassPermissions"}}))


def test_web_tools_cannot_be_enabled(tmp_path):
    with pytest.raises(ConfigError):
        load_config(_write(tmp_path, {"claude": {"tools": ["Bash", "WebFetch"]}}))
    with pytest.raises(ConfigError):
        load_config(_write(tmp_path, {"claude": {"disallowed_tools": ["WebSearch"]}}))


def test_sandbox_cannot_be_disabled(tmp_path):
    with pytest.raises(ConfigError):
        load_config(_write(tmp_path, {"sandbox": {"enabled": False}}))


def test_unknown_keys_rejected(tmp_path):
    with pytest.raises(ConfigError, match="unknown"):
        load_config(_write(tmp_path, {"claude": {"api_key": "x"}}))


def test_waivers_are_explicit_limited_and_need_a_reason(tmp_path):
    ok = load_config(_write(tmp_path, {"waivers": {"allow_nested_claude_session": True,
                                                   "tolerated_parent_env_vars": ["ANTHROPIC_BASE_URL"],
                                                   "reason": "hosted smoke test"}}))
    assert ok.waivers.active
    assert not load_config(REPO / "configs" / "pilot.yaml").waivers.active
    with pytest.raises(ConfigError, match="never be waived"):
        load_config(_write(tmp_path, {"waivers": {"tolerated_parent_env_vars": ["ANTHROPIC_API_KEY"], "reason": "x"}}))
    with pytest.raises(ConfigError, match="reason"):
        load_config(_write(tmp_path, {"waivers": {"allow_nested_claude_session": True}}))
