"""Acceptance tests for access control, readiness check, schema lifecycle and
startup-time plugin configuration validation."""
import json
import os
import subprocess
import sys

import pytest

from conftest import FORGE, ROOT, TIMEOUT, Result, assert_error

BP = {"name": "bp-acl", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]}


@pytest.fixture
def data_dir(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    return d


def run(data_dir, *args, stdin=None):
    if stdin is not None and not isinstance(stdin, str):
        stdin = json.dumps(stdin)
    proc = subprocess.run(
        [sys.executable, str(FORGE), "--data-dir", str(data_dir), *args],
        input=stdin if stdin is not None else "",
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        cwd=str(ROOT),
        env=dict(os.environ),
    )
    return Result(proc)


def ok(result):
    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    body = result.raw
    assert isinstance(body, dict), body
    return body


def write(path, text):
    path.write_text(text, encoding="utf-8")
    return str(path)


def rules(tmp_path, text="blueprint:create: admin\nblueprint:delete: admin\n", name="rules.yaml"):
    return write(tmp_path / name, text)


def bp_names(data_dir):
    body = ok(run(data_dir, "blueprint", "list"))
    return [bp["name"] for bp in body["blueprints"]]


def create_bp(data_dir, *flags, payload=BP):
    return run(data_dir, *flags, "blueprint", "create", stdin=payload)


# ------------------------------------------------------------ access control

def test_no_rules_file_create_and_delete_proceed(data_dir):
    body = ok(create_bp(data_dir))
    assert body["name"] == "bp-acl"
    ok(run(data_dir, "blueprint", "delete", body["uuid"]))
    assert bp_names(data_dir) == []


def test_create_matching_role_allowed(tmp_path, data_dir):
    rf = rules(tmp_path)
    body = ok(create_bp(data_dir, "--rules-file", rf, "--role", "admin"))
    assert body["name"] == "bp-acl"
    assert bp_names(data_dir) == ["bp-acl"]


def test_create_missing_role_forbidden(tmp_path, data_dir):
    rf = rules(tmp_path)
    assert_error(create_bp(data_dir, "--rules-file", rf), "forbidden")
    assert bp_names(data_dir) == []


def test_create_wrong_role_forbidden(tmp_path, data_dir):
    rf = rules(tmp_path)
    assert_error(create_bp(data_dir, "--rules-file", rf, "--role", "viewer"), "forbidden")
    assert bp_names(data_dir) == []


def test_role_match_is_case_sensitive(tmp_path, data_dir):
    rf = rules(tmp_path)
    assert_error(create_bp(data_dir, "--rules-file", rf, "--role", "Admin"), "forbidden")
    assert bp_names(data_dir) == []


def test_explicit_project_scope_allowed(tmp_path, data_dir):
    rf = rules(tmp_path)
    ok(create_bp(data_dir, "--rules-file", rf, "--role", "admin", "--scope", "project"))
    assert bp_names(data_dir) == ["bp-acl"]


def test_delete_gated_by_role(tmp_path, data_dir):
    body = ok(create_bp(data_dir))
    rf = rules(tmp_path)
    assert_error(run(data_dir, "--rules-file", rf, "blueprint", "delete", body["uuid"]), "forbidden")
    assert_error(run(data_dir, "--rules-file", rf, "--role", "ops", "blueprint", "delete",
                     body["uuid"]), "forbidden")
    assert bp_names(data_dir) == ["bp-acl"]
    ok(run(data_dir, "--rules-file", rf, "--role", "admin", "blueprint", "delete", body["uuid"]))
    assert bp_names(data_dir) == []


def test_operation_without_rule_entry_proceeds(tmp_path, data_dir):
    rf = rules(tmp_path, "blueprint:delete: admin\n")
    ok(create_bp(data_dir, "--rules-file", rf))
    ok(create_bp(data_dir, "--rules-file", rf, "--role", "someone",
                 payload={**BP, "name": "bp-2"}))
    assert sorted(bp_names(data_dir)) == ["bp-2", "bp-acl"]


def test_different_roles_per_operation(tmp_path, data_dir):
    rf = rules(tmp_path, "blueprint:create: creator\nblueprint:delete: deleter\n")
    body = ok(create_bp(data_dir, "--rules-file", rf, "--role", "creator"))
    assert_error(run(data_dir, "--rules-file", rf, "--role", "creator", "blueprint", "delete",
                     body["uuid"]), "forbidden")
    ok(run(data_dir, "--rules-file", rf, "--role", "deleter", "blueprint", "delete", body["uuid"]))


def test_system_scope_forbidden_without_rules(data_dir):
    assert_error(create_bp(data_dir, "--scope", "system"), "forbidden")
    assert_error(create_bp(data_dir, "--scope", "system", "--role", "admin"), "forbidden")
    assert bp_names(data_dir) == []


def test_system_scope_forbidden_with_matching_role(tmp_path, data_dir):
    rf = rules(tmp_path)
    assert_error(create_bp(data_dir, "--rules-file", rf, "--role", "admin", "--scope", "system"),
                 "forbidden")
    assert bp_names(data_dir) == []


def test_system_scope_forbidden_on_delete(data_dir):
    body = ok(create_bp(data_dir))
    assert_error(run(data_dir, "--scope", "system", "blueprint", "delete", body["uuid"]),
                 "forbidden")
    assert bp_names(data_dir) == ["bp-acl"]


def test_system_scope_not_forbidden_for_unprotected_commands(tmp_path, data_dir):
    ok(create_bp(data_dir))
    rf = rules(tmp_path)
    body = ok(run(data_dir, "--rules-file", rf, "--scope", "system", "--role", "x",
                  "blueprint", "list"))
    assert [bp["name"] for bp in body["blueprints"]] == ["bp-acl"]


def test_flags_accepted_on_other_commands(tmp_path, data_dir):
    rf = rules(tmp_path)
    body = ok(run(data_dir, "--rules-file", rf, "--role", "viewer", "--scope", "project",
                  "unit", "list"))
    assert body["units"] == []


@pytest.mark.parametrize("cmd", [["blueprint", "list"], ["unit", "list"],
                                 ["blueprint", "create"]])
def test_unrecognized_scope_is_validation_error(data_dir, cmd):
    r = run(data_dir, "--scope", "galaxy", *cmd, stdin=BP)
    assert_error(r, "validation_error")
    assert bp_names(data_dir) == []


def test_config_rules_file_used(tmp_path, data_dir):
    rf = rules(tmp_path)
    cfg = write(tmp_path / "forge.yaml", f"rules_file: {json.dumps(rf)}\n")
    assert_error(create_bp(data_dir, "--config", cfg, "--role", "viewer"), "forbidden")
    ok(create_bp(data_dir, "--config", cfg, "--role", "admin"))
    assert bp_names(data_dir) == ["bp-acl"]


def test_rules_file_flag_overrides_config(tmp_path, data_dir):
    cfg_rules = rules(tmp_path, "blueprint:create: cfgrole\n", name="cfg-rules.yaml")
    flag_rules = rules(tmp_path, "blueprint:create: flagrole\n", name="flag-rules.yaml")
    cfg = write(tmp_path / "forge.yaml", f"rules_file: {json.dumps(cfg_rules)}\n")
    assert_error(create_bp(data_dir, "--config", cfg, "--rules-file", flag_rules,
                           "--role", "cfgrole"), "forbidden")
    ok(create_bp(data_dir, "--config", cfg, "--rules-file", flag_rules, "--role", "flagrole"))


@pytest.mark.parametrize("value", ['""', "5", "[a, b]", "true"])
def test_invalid_rules_file_config_value(tmp_path, data_dir, value):
    cfg = write(tmp_path / "forge.yaml", f"rules_file: {value}\n")
    assert_error(run(data_dir, "--config", cfg, "blueprint", "list"), "configuration_error")


def test_invalid_rules_file_config_before_revision_negotiation(tmp_path, data_dir):
    cfg = write(tmp_path / "forge.yaml", "rules_file: 5\n")
    r = run(data_dir, "--config", cfg, "--revision", "99.0", "blueprint", "list")
    assert_error(r, "configuration_error")


# ------------------------------------------------------------ readiness

def readiness(data_dir, *flags):
    r = run(data_dir, *flags, "check", "readiness")
    body = r.raw
    assert isinstance(body, dict), body
    assert body.get("status") in ("pass", "fail"), body
    assert isinstance(body.get("checks"), list), body
    for c in body["checks"]:
        assert {"detail", "name", "result"} <= set(c), c
    return r, body


def rules_check(body):
    found = [c for c in body["checks"] if c["name"] == "rules_file_format"]
    assert len(found) == 1, body
    return found[0]


def test_readiness_pass_without_rules_file(data_dir):
    r, body = readiness(data_dir)
    assert r.returncode == 0, r.stdout
    assert body["status"] == "pass"
    assert rules_check(body)["result"] == "pass"
    assert all(c["result"] == "pass" for c in body["checks"])


@pytest.mark.parametrize("name,content", [
    ("rules.yaml", "blueprint:create: admin\n"),
    ("rules.yml", "blueprint:create: admin\n"),
    ("rules.yaml", '{"blueprint:create": "admin"}\n'),
])
def test_readiness_yaml_extension_passes(tmp_path, data_dir, name, content):
    rf = write(tmp_path / name, content)
    r, body = readiness(data_dir, "--rules-file", rf)
    assert rules_check(body)["result"] == "pass", body
    assert body["status"] == "pass"
    assert r.returncode == 0


@pytest.mark.parametrize("name,content", [
    ("rules.json", '{"blueprint:create": "admin"}\n'),
    ("rules.json", "blueprint:create: admin\n"),
    ("rules.txt", '  \n {"blueprint:create": "admin"}\n'),
    ("rules.txt", "blueprint:create: admin\n"),
    ("rules", "blueprint:create: admin\n"),
])
def test_readiness_non_yaml_fails(tmp_path, data_dir, name, content):
    rf = write(tmp_path / name, content)
    r, body = readiness(data_dir, "--rules-file", rf)
    assert rules_check(body)["result"] == "fail", body
    assert body["status"] == "fail"
    assert r.returncode == 1


def test_readiness_missing_file_fails(tmp_path, data_dir):
    r, body = readiness(data_dir, "--rules-file", str(tmp_path / "nope.yaml"))
    assert rules_check(body)["result"] == "fail", body
    assert body["status"] == "fail"
    assert r.returncode == 1


def test_readiness_uses_config_rules_file(tmp_path, data_dir):
    rf = write(tmp_path / "rules.json", '{"blueprint:create": "admin"}\n')
    cfg = write(tmp_path / "forge.yaml", f"rules_file: {json.dumps(rf)}\n")
    r, body = readiness(data_dir, "--config", cfg)
    assert rules_check(body)["result"] == "fail", body
    assert r.returncode == 1


def test_readiness_flag_overrides_config(tmp_path, data_dir):
    bad = write(tmp_path / "rules.json", '{"blueprint:create": "admin"}\n')
    good = write(tmp_path / "rules.yaml", "blueprint:create: admin\n")
    cfg = write(tmp_path / "forge.yaml", f"rules_file: {json.dumps(bad)}\n")
    r, body = readiness(data_dir, "--config", cfg, "--rules-file", good)
    assert rules_check(body)["result"] == "pass", body
    assert r.returncode == 0


# ------------------------------------------------------------ schema lifecycle

def test_schema_init_then_version(data_dir):
    body = ok(run(data_dir, "schema", "init"))
    assert body["status"] == "created"
    body = ok(run(data_dir, "schema", "version"))
    assert body["version"] == "1"


def test_schema_responses_carry_revision(data_dir):
    body = ok(run(data_dir, "schema", "init"))
    assert "revision" in body, body


def test_schema_init_twice_conflict(data_dir):
    ok(run(data_dir, "schema", "init"))
    assert_error(run(data_dir, "schema", "init"), "conflict")
    assert ok(run(data_dir, "schema", "version"))["version"] == "1"


def test_schema_version_without_init_not_found(data_dir):
    assert_error(run(data_dir, "schema", "version"), "not_found")


def test_schema_upgrade_without_init_not_found(data_dir):
    assert_error(run(data_dir, "schema", "upgrade"), "not_found")


def test_schema_upgrade_up_to_date(data_dir):
    ok(run(data_dir, "schema", "init"))
    body = ok(run(data_dir, "schema", "upgrade"))
    assert body["status"] == "up_to_date"
    assert body["version"] == "1"
    body = ok(run(data_dir, "schema", "upgrade"))
    assert body["status"] == "up_to_date"


# ------------------------------------------------------------ plugins

def test_registered_plugins_allow_startup(tmp_path, data_dir):
    (data_dir / "plugins" / "scanner_alpha").mkdir(parents=True)
    (data_dir / "plugins" / "scanner_beta").mkdir(parents=True)
    cfg = write(tmp_path / "forge.yaml",
                "enabled_plugins:\n  - scanner_alpha\n  - scanner_beta\n")
    body = ok(run(data_dir, "--config", cfg, "blueprint", "list"))
    assert body["blueprints"] == []


def test_unregistered_plugin_configuration_error(tmp_path, data_dir):
    (data_dir / "plugins" / "scanner_alpha").mkdir(parents=True)
    cfg = write(tmp_path / "forge.yaml",
                "enabled_plugins:\n  - scanner_alpha\n  - scanner_gamma\n")
    body = assert_error(run(data_dir, "--config", cfg, "blueprint", "list"),
                        "configuration_error")
    assert "revision" not in body, body


def test_unregistered_plugin_blocks_command_side_effects(tmp_path, data_dir):
    cfg = write(tmp_path / "forge.yaml", "enabled_plugins:\n  - ghost\n")
    body = assert_error(create_bp(data_dir, "--config", cfg), "configuration_error")
    assert "revision" not in body
    assert bp_names(data_dir) == []


def test_unregistered_plugin_checked_before_revision(tmp_path, data_dir):
    cfg = write(tmp_path / "forge.yaml", "enabled_plugins:\n  - ghost\n")
    body = assert_error(run(data_dir, "--config", cfg, "--revision", "99.0",
                            "blueprint", "list"), "configuration_error")
    assert "revision" not in body


def test_plugin_file_not_directory_is_unregistered(tmp_path, data_dir):
    (data_dir / "plugins").mkdir()
    (data_dir / "plugins" / "scanner_alpha").write_text("x")
    cfg = write(tmp_path / "forge.yaml", "enabled_plugins:\n  - scanner_alpha\n")
    assert_error(run(data_dir, "--config", cfg, "blueprint", "list"), "configuration_error")


@pytest.mark.parametrize("text", ["enabled_plugins: []\n", "other_key: 1\n"])
def test_empty_or_absent_plugins_ok(tmp_path, data_dir, text):
    cfg = write(tmp_path / "forge.yaml", text)
    ok(run(data_dir, "--config", cfg, "blueprint", "list"))


@pytest.mark.parametrize("text", [
    "enabled_plugins: scanner_alpha\n",
    "enabled_plugins:\n  - 5\n",
    "enabled_plugins:\n  a: b\n",
])
def test_bad_plugins_shape_configuration_error(tmp_path, data_dir, text):
    (data_dir / "plugins" / "scanner_alpha").mkdir(parents=True)
    cfg = write(tmp_path / "forge.yaml", text)
    assert_error(run(data_dir, "--config", cfg, "blueprint", "list"), "configuration_error")
