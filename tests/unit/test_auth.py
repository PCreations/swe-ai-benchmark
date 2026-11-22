import json
from pathlib import Path

import pytest

from scb_atdd import auth

SECRET = "sk-ant-api03-SUPERSECRETVALUE1234567890"


def test_billing_env_reported_by_name_never_by_value():
    findings = auth.scan_environment({"ANTHROPIC_API_KEY": SECRET, "PATH": "/bin"})
    assert [f.level for f in findings] == ["FAIL"]
    assert "ANTHROPIC_API_KEY" in findings[0].message
    assert SECRET not in json.dumps([f.message for f in findings])


@pytest.mark.parametrize("name", sorted(auth.BILLING_ENV_VARS))
def test_every_billing_or_provider_var_fails(name):
    assert any(f.code == "billing_env_var" for f in auth.scan_environment({name: "x"}))


def test_empty_billing_var_still_fails():
    assert auth.scan_environment({"ANTHROPIC_API_KEY": ""})


def test_nested_claude_session_detected():
    findings = auth.scan_environment({"CLAUDECODE": "1"})
    assert findings[0].code == "nested_claude_session"


def test_child_env_is_allowlisted():
    parent = {"PATH": "/bin", "HOME": "/h", "ANTHROPIC_API_KEY": SECRET, "AWS_SECRET_ACCESS_KEY": "x",
              "CLAUDE_CODE_USE_BEDROCK": "1", "LC_ALL": "C", "HTTPS_PROXY": "http://proxy", "RANDOM": "y"}
    env = auth.build_child_env(parent, passthrough=["HTTPS_PROXY"])
    assert env["PATH"] == "/bin" and env["HOME"] == "/h" and env["LC_ALL"] == "C"
    assert env["HTTPS_PROXY"] == "http://proxy"
    for banned in ("ANTHROPIC_API_KEY", "AWS_SECRET_ACCESS_KEY", "CLAUDE_CODE_USE_BEDROCK", "RANDOM"):
        assert banned not in env
    assert env["DISABLE_AUTOUPDATER"] == "1"


def test_billing_var_cannot_be_smuggled_through_passthrough():
    with pytest.raises(auth.AuthError):
        auth.build_child_env({"ANTHROPIC_API_KEY": SECRET}, passthrough=["ANTHROPIC_API_KEY"])


def test_nested_marker_cannot_be_passed_through():
    with pytest.raises(auth.AuthError):
        auth.build_child_env({"CLAUDECODE": "1"}, passthrough=["CLAUDECODE"])


SUB = {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty",
       "email": "person@example.com", "orgName": "Secret Org"}


def test_subscription_session_accepted_and_identity_not_retained():
    v = auth.classify_auth_status(SUB, ["claude.ai"])
    assert v.ok and v.code == "subscription_session"
    assert "email" not in v.observed and "orgName" not in v.observed
    assert "person@example.com" not in v.message


@pytest.mark.parametrize("payload,code", [
    ({**SUB, "authMethod": "api_key"}, "api_key_auth"),
    ({**SUB, "authMethod": "api_key_helper"}, "api_key_auth"),
    ({**SUB, "authMethod": "third_party"}, "third_party_provider"),
    ({**SUB, "apiProvider": "bedrock"}, "third_party_provider"),
    ({**SUB, "apiKeySource": "ANTHROPIC_API_KEY"}, "api_key_auth"),
    ({**SUB, "authMethod": "oauth_token"}, "auth_method_ambiguous"),
    ({**SUB, "authMethod": "something_new"}, "auth_method_ambiguous"),
    ({**SUB, "loggedIn": False}, "not_logged_in"),
    ({**SUB, "authMethod": "none"}, "not_logged_in"),
    ({"authMethod": "claude.ai"}, "not_logged_in"),
    (None, "auth_status_unparseable"),
    ("garbage", "auth_status_unparseable"),
])
def test_non_subscription_states_fail_closed(payload, code):
    v = auth.classify_auth_status(payload, ["claude.ai"])
    assert not v.ok and v.code == code


def test_oauth_token_accepted_only_when_explicitly_configured():
    assert auth.classify_auth_status({**SUB, "authMethod": "oauth_token"}, ["claude.ai", "oauth_token"]).ok


def test_missing_api_provider_field_is_tolerated_for_claude_ai():
    payload = {k: v for k, v in SUB.items() if k != "apiProvider"}
    assert auth.classify_auth_status(payload, ["claude.ai"]).ok


def _settings(tmp_path: Path, data) -> Path:
    p = tmp_path / "settings.json"
    p.write_text(json.dumps(data) if not isinstance(data, str) else data)
    return p


@pytest.mark.parametrize("data", [
    {"apiKeyHelper": "/usr/local/bin/print-key"},
    {"forceLoginMethod": "console"},
    {"env": {"ANTHROPIC_API_KEY": SECRET}},
    {"env": {"CLAUDE_CODE_USE_VERTEX": "1"}},
    {"awsAuthRefresh": "aws sso login"},
])
def test_settings_forcing_api_fail_without_leaking_values(tmp_path, data):
    findings = auth.scan_settings_file(_settings(tmp_path, data))
    assert any(f.level == "FAIL" for f in findings)
    assert SECRET not in json.dumps([f.message for f in findings])
    assert "print-key" not in json.dumps([f.message for f in findings])


def test_benign_settings_pass(tmp_path):
    assert auth.scan_settings_file(_settings(tmp_path, {"forceLoginMethod": "claudeai", "model": "x"})) == []


def test_unparseable_settings_fail_closed(tmp_path):
    assert auth.scan_settings_file(_settings(tmp_path, "{nope"))[0].level == "FAIL"


def test_missing_settings_file_is_fine(tmp_path):
    assert auth.scan_settings_file(tmp_path / "absent.json") == []


def test_never_reads_credential_store(tmp_path):
    cred = tmp_path / ".credentials.json"
    cred.write_text('{"claudeAiOauth": {"accessToken": "secret"}}')
    with pytest.raises(auth.AuthError):
        auth.scan_settings_file(cred)


def test_settings_files_respect_claude_config_dir(tmp_path):
    files = auth.settings_files(tmp_path, "linux", str(tmp_path / "cfg"))
    assert files[0] == tmp_path / "cfg" / "settings.json"
    assert Path("/etc/claude-code/managed-settings.json") in files
    assert all(f.name != ".credentials.json" for f in files)


def test_require_subscription_auth_rejects_api_key_before_calling_cli():
    with pytest.raises(auth.AuthError, match="ANTHROPIC_API_KEY"):
        auth.require_subscription_auth("/nonexistent/claude", ["claude.ai"], {"ANTHROPIC_API_KEY": SECRET})


def test_require_subscription_auth_with_fake_cli(fake_claude):
    import os
    env = {"PATH": os.environ["PATH"], "HOME": "/tmp"}
    assert auth.require_subscription_auth(str(fake_claude.binary), ["claude.ai"], env).ok
    fake_claude.set(auth={"loggedIn": True, "authMethod": "api_key", "apiProvider": "firstParty"})
    with pytest.raises(auth.AuthError, match="api_key_auth"):
        auth.require_subscription_auth(str(fake_claude.binary), ["claude.ai"], env)


def test_waived_findings_become_warnings_and_credentials_still_fail():
    env = {"ANTHROPIC_BASE_URL": "https://gw", "CLAUDECODE": "1", "ANTHROPIC_API_KEY": SECRET}
    f = {x.code: x.level for x in auth.scan_environment(env, tolerated=["ANTHROPIC_BASE_URL"], allow_nested=True)}
    assert f["billing_env_var_waived"] == "WARN" and f["nested_claude_session_waived"] == "WARN"
    assert f["billing_env_var"] == "FAIL"  # the API key is never waived
    child = auth.build_child_env({"ANTHROPIC_BASE_URL": "https://gw", "CLAUDECODE": "1", "PATH": "/bin"})
    assert "ANTHROPIC_BASE_URL" not in child and "CLAUDECODE" not in child


# ------------------------------------------------------------------ account pin

def test_account_fingerprint_is_stable_one_way_and_case_insensitive():
    a = {"loggedIn": True, "authMethod": "claude.ai", "email": "Person@Example.com", "orgId": "org-1"}
    b = {**a, "email": "person@example.com"}
    v = auth.classify_auth_status(a, ["claude.ai"])
    assert v.ok and v.account_fingerprint == auth.classify_auth_status(b, ["claude.ai"]).account_fingerprint
    assert len(v.account_fingerprint) == 16 and "person" not in v.account_fingerprint
    assert auth.classify_auth_status({**a, "orgId": "org-2"}, ["claude.ai"]).account_fingerprint != v.account_fingerprint
    assert v.account_label == "P***@Example.com" and "erson" not in v.account_label
    assert auth.classify_auth_status({"loggedIn": True, "authMethod": "claude.ai"}, ["claude.ai"]).account_fingerprint is None


# ------------------------------------------------------------------ recorded account change (repin)

def _verdict(email, ok=True):
    payload = {"loggedIn": True, "authMethod": "claude.ai", "email": email, "orgId": "o", "subscriptionType": "max"}
    return auth.classify_auth_status(payload, ["claude.ai"]) if ok else auth.AuthVerdict(False, "x", "not logged in")


def test_repin_records_the_change_and_the_study_continues(tmp_path):
    import json
    from scb_atdd import study as st
    from scb_atdd.claude_print import check_account_pin
    from scb_atdd.config import StudyConfig
    cfg = StudyConfig(project_root=tmp_path)
    cfg.paths.runs_dir = tmp_path / "runs"
    pin = st.account_pin_path(cfg)
    old, new = _verdict("old@example.com"), _verdict("new@example.com")
    with pytest.raises(st.RepinError, match="no call yet"):
        st.repin_account(cfg, "quota exhausted on the first account", checker=lambda e: new)
    check_account_pin(pin, old)  # the study's first call pins the old account
    (pin.parent / "ledger.json").write_text(json.dumps({"total_calls": 812}))
    with pytest.raises(auth.AuthError, match="repin"):
        check_account_pin(pin, new)
    with pytest.raises(st.RepinError, match="reason"):
        st.repin_account(cfg, "", checker=lambda e: new)
    with pytest.raises(st.RepinError, match="already"):
        st.repin_account(cfg, "quota exhausted", checker=lambda e: old)
    with pytest.raises(st.RepinError, match="not a usable"):
        st.repin_account(cfg, "quota exhausted", checker=lambda e: _verdict("x", ok=False))
    preview = st.repin_account(cfg, "quota exhausted on the first account", checker=lambda e: new)
    assert preview["calls_before_change"] == 812 and json.loads(pin.read_text())["account_fingerprint"] == \
        old.account_fingerprint  # dry run: nothing written
    st.repin_account(cfg, "quota exhausted on the first account", checker=lambda e: new, apply=True)
    data = json.loads(pin.read_text())
    assert data["account_fingerprint"] == new.account_fingerprint
    assert data["changes"][0]["from"] == old.account_fingerprint and data["changes"][0]["calls_before_change"] == 812
    assert "new@example.com" not in pin.read_text() and "old@example.com" not in pin.read_text()
    check_account_pin(pin, new)  # later calls pass
    with pytest.raises(auth.AuthError, match="account_changed"):
        check_account_pin(pin, old)  # and the old account is now refused


def test_repin_refuses_while_the_study_is_running(tmp_path):
    import os
    from scb_atdd import study as st
    from scb_atdd.config import StudyConfig
    cfg = StudyConfig(project_root=tmp_path)
    cfg.paths.runs_dir = tmp_path / "runs"
    st.account_pin_path(cfg).parent.mkdir(parents=True)
    st.account_pin_path(cfg).write_text('{"account_fingerprint": "aaaa"}')
    (st.study_dir(cfg) / ".run.lock").write_text(str(os.getpid()))
    with pytest.raises(st.RepinError, match="running"):
        st.repin_account(cfg, "quota exhausted", checker=lambda e: _verdict("new@example.com"))
