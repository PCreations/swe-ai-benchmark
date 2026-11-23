"""Acceptance tests for access control, readiness check, schema lifecycle and plugin validation."""
import json
import subprocess
import sys

import pytest

from conftest import FORGE, Result

BP = {"name": "bp-one", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]}


@pytest.fixture
def env(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()

    class Env:
        tmp = tmp_path
        data = data_dir

        def run(self, *args, stdin=None):
            if stdin is not None and not isinstance(stdin, str):
                stdin = json.dumps(stdin)
            proc = subprocess.run(
                [sys.executable, str(FORGE), "--data-dir", str(data_dir), *args],
                input=stdin if stdin is not None else "",
                capture_output=True,
                text=True,
                timeout=30,
                cwd=str(tmp_path),
            )
            return Result(proc)

        def write(self, name, text):
            p = tmp_path / name
            p.write_text(text, encoding="utf-8")
            return str(p)

    return Env()


def assert_error(res, category):
    assert res.code == 1, res
    assert isinstance(res.raw, dict), res
    assert res.raw.get("error") == category, res


def assert_ok(res):
    assert res.code == 0, res
    assert isinstance(res.raw, dict), res
    assert "error" not in res.raw, res
    return res.raw


ADMIN_RULES = "blueprint:create: admin\nblueprint:delete: admin\n"


def bp_names(env):
    res = env.run("blueprint", "list")
    assert res.code == 0, res
    return [b["name"] for b in res.json]


# ---------------------------------------------------------------- access control

def test_create_without_rules_file_needs_no_role(env):
    body = assert_ok(env.run("blueprint", "create", stdin=BP))
    assert body["name"] == "bp-one"


def test_create_with_matching_role_succeeds(env):
    rules = env.write("rules.yaml", ADMIN_RULES)
    body = assert_ok(env.run("--rules-file", rules, "--role", "admin", "blueprint", "create", stdin=BP))
    assert body["name"] == "bp-one"
    assert bp_names(env) == ["bp-one"]


def test_create_missing_role_forbidden(env):
    rules = env.write("rules.yaml", ADMIN_RULES)
    res = env.run("--rules-file", rules, "blueprint", "create", stdin=BP)
    assert_error(res, "forbidden")
    assert bp_names(env) == []


def test_create_wrong_role_forbidden(env):
    rules = env.write("rules.yaml", ADMIN_RULES)
    res = env.run("--rules-file", rules, "--role", "viewer", "blueprint", "create", stdin=BP)
    assert_error(res, "forbidden")
    assert bp_names(env) == []


def test_role_match_is_case_sensitive(env):
    rules = env.write("rules.yaml", ADMIN_RULES)
    res = env.run("--rules-file", rules, "--role", "Admin", "blueprint", "create", stdin=BP)
    assert_error(res, "forbidden")


def test_system_scope_forbidden_without_rules_file(env):
    res = env.run("--scope", "system", "blueprint", "create", stdin=BP)
    assert_error(res, "forbidden")
    assert bp_names(env) == []


def test_system_scope_forbidden_even_with_matching_role(env):
    rules = env.write("rules.yaml", ADMIN_RULES)
    res = env.run("--rules-file", rules, "--role", "admin", "--scope", "system",
                  "blueprint", "create", stdin=BP)
    assert_error(res, "forbidden")


def test_explicit_project_scope_allowed(env):
    rules = env.write("rules.yaml", ADMIN_RULES)
    res = env.run("--rules-file", rules, "--role", "admin", "--scope", "project",
                  "blueprint", "create", stdin=BP)
    assert_ok(res)


def test_operation_without_rule_entry_proceeds(env):
    rules = env.write("rules.yaml", "blueprint:delete: admin\n")
    assert_ok(env.run("--rules-file", rules, "blueprint", "create", stdin=BP))


def test_delete_gated_by_rules(env):
    uuid = assert_ok(env.run("blueprint", "create", stdin=BP))["uuid"]
    rules = env.write("rules.yaml", ADMIN_RULES)
    assert_error(env.run("--rules-file", rules, "blueprint", "delete", uuid), "forbidden")
    assert_error(env.run("--rules-file", rules, "--role", "ops", "blueprint", "delete", uuid), "forbidden")
    assert bp_names(env) == ["bp-one"]
    assert_ok(env.run("--rules-file", rules, "--role", "admin", "blueprint", "delete", uuid))
    assert bp_names(env) == []


def test_delete_system_scope_forbidden(env):
    uuid = assert_ok(env.run("blueprint", "create", stdin=BP))["uuid"]
    assert_error(env.run("--scope", "system", "blueprint", "delete", uuid), "forbidden")
    assert bp_names(env) == ["bp-one"]


def test_delete_without_rule_entry_proceeds(env):
    uuid = assert_ok(env.run("blueprint", "create", stdin=BP))["uuid"]
    rules = env.write("rules.yaml", "blueprint:create: admin\n")
    assert_ok(env.run("--rules-file", rules, "blueprint", "delete", uuid))
    assert bp_names(env) == []


def test_rules_file_from_config(env):
    rules = env.write("rules.yaml", ADMIN_RULES)
    cfg = env.write("config.yaml", f"rules_file: {json.dumps(rules)}\n")
    assert_error(env.run("--config", cfg, "blueprint", "create", stdin=BP), "forbidden")
    assert_ok(env.run("--config", cfg, "--role", "admin", "blueprint", "create", stdin=BP))


def test_rules_file_flag_overrides_config(env):
    strict = env.write("strict.yaml", ADMIN_RULES)
    loose = env.write("loose.yaml", "blueprint:create: editor\n")
    cfg = env.write("config.yaml", f"rules_file: {json.dumps(strict)}\n")
    res = env.run("--config", cfg, "--rules-file", loose, "--role", "editor",
                  "blueprint", "create", stdin=BP)
    assert_ok(res)


@pytest.mark.parametrize("value", ['""', "42", "[a, b]", "null", "{x: 1}"])
def test_invalid_rules_file_config_value(env, value):
    cfg = env.write("config.yaml", f"rules_file: {value}\n")
    assert_error(env.run("--config", cfg, "blueprint", "list"), "configuration_error")


def test_unprotected_command_ignores_role_and_scope(env):
    rules = env.write("rules.yaml", ADMIN_RULES)
    res = env.run("--rules-file", rules, "--role", "nobody", "--scope", "system", "blueprint", "list")
    assert res.code == 0, res
    assert res.json == []


@pytest.mark.parametrize("args", [("blueprint", "list"), ("schema", "version"), ("check", "readiness")])
def test_unrecognized_scope_is_validation_error(env, args):
    assert_error(env.run("--scope", "galaxy", *args), "validation_error")


def test_unrecognized_scope_on_create_is_validation_error(env):
    assert_error(env.run("--scope", "SYSTEM", "blueprint", "create", stdin=BP), "validation_error")
    assert bp_names(env) == []


# ---------------------------------------------------------------- readiness

def readiness(env, *flags):
    res = env.run(*flags, "check", "readiness")
    assert isinstance(res.raw, dict), res
    checks = res.raw.get("checks")
    assert isinstance(checks, list), res
    for c in checks:
        assert {"detail", "name", "result"} <= set(c), res
    by_name = {c["name"]: c for c in checks}
    assert "rules_file_format" in by_name, res
    return res, by_name["rules_file_format"]


def test_readiness_no_rules_file_passes(env):
    res, check = readiness(env)
    assert check["result"] == "pass"
    assert res.raw["status"] == "pass"
    assert res.code == 0


@pytest.mark.parametrize("name", ["rules.yaml", "rules.yml"])
def test_readiness_yaml_extension_passes(env, name):
    rules = env.write(name, ADMIN_RULES)
    res, check = readiness(env, "--rules-file", rules)
    assert check["result"] == "pass"
    assert res.raw["status"] == "pass"
    assert res.code == 0


def test_readiness_yaml_extension_with_brace_content_passes(env):
    rules = env.write("rules.yaml", '{"blueprint:create": "admin"}\n')
    res, check = readiness(env, "--rules-file", rules)
    assert check["result"] == "pass"
    assert res.code == 0


def test_readiness_json_extension_fails(env):
    rules = env.write("rules.json", '{"blueprint:create": "admin"}\n')
    res, check = readiness(env, "--rules-file", rules)
    assert check["result"] == "fail"
    assert res.raw["status"] == "fail"
    assert res.code == 1


def test_readiness_missing_file_fails(env):
    res, check = readiness(env, "--rules-file", str(env.tmp / "nope.yaml"))
    assert check["result"] == "fail"
    assert res.raw["status"] == "fail"
    assert res.code == 1


def test_readiness_unknown_extension_brace_fails(env):
    rules = env.write("rules.conf", '  \n {"blueprint:create": "admin"}\n')
    res, check = readiness(env, "--rules-file", rules)
    assert check["result"] == "fail"
    assert res.code == 1


def test_readiness_unknown_extension_other_content_fails(env):
    rules = env.write("rules.txt", ADMIN_RULES)
    res, check = readiness(env, "--rules-file", rules)
    assert check["result"] == "fail"
    assert res.raw["status"] == "fail"
    assert res.code == 1


def test_readiness_uses_rules_file_from_config(env):
    rules = env.write("rules.json", "{}\n")
    cfg = env.write("config.yaml", f"rules_file: {json.dumps(rules)}\n")
    res, check = readiness(env, "--config", cfg)
    assert check["result"] == "fail"
    assert res.code == 1


# ---------------------------------------------------------------- schema lifecycle

def test_schema_version_before_init_not_found(env):
    assert_error(env.run("schema", "version"), "not_found")


def test_schema_upgrade_before_init_not_found(env):
    assert_error(env.run("schema", "upgrade"), "not_found")


def test_schema_init_then_version(env):
    body = assert_ok(env.run("schema", "init"))
    assert body["status"] == "created"
    body = assert_ok(env.run("schema", "version"))
    assert body["version"] == "1"


def test_schema_init_twice_conflict(env):
    assert_ok(env.run("schema", "init"))
    assert_error(env.run("schema", "init"), "conflict")
    assert assert_ok(env.run("schema", "version"))["version"] == "1"


def test_schema_upgrade_up_to_date(env):
    assert_ok(env.run("schema", "init"))
    body = assert_ok(env.run("schema", "upgrade"))
    assert body["status"] == "up_to_date"
    assert body["version"] == "1"
    assert assert_ok(env.run("schema", "version"))["version"] == "1"


def test_schema_responses_keep_revision_envelope(env):
    body = assert_ok(env.run("--revision", "1.1", "schema", "init"))
    assert body.get("revision") == "1.1"


# ---------------------------------------------------------------- plugins

def test_unregistered_plugin_configuration_error(env):
    cfg = env.write("config.yaml", "enabled_plugins:\n  - scanner_alpha\n")
    res = env.run("--config", cfg, "blueprint", "list")
    assert_error(res, "configuration_error")
    assert "revision" not in res.raw


def test_registered_plugins_allowed(env):
    (env.data / "plugins" / "scanner_alpha").mkdir(parents=True)
    (env.data / "plugins" / "scanner_beta").mkdir(parents=True)
    cfg = env.write("config.yaml", "enabled_plugins:\n  - scanner_alpha\n  - scanner_beta\n")
    res = env.run("--config", cfg, "blueprint", "list")
    assert res.code == 0, res
    assert res.json == []


def test_one_unregistered_among_registered_fails(env):
    (env.data / "plugins" / "scanner_alpha").mkdir(parents=True)
    cfg = env.write("config.yaml", "enabled_plugins:\n  - scanner_alpha\n  - scanner_beta\n")
    res = env.run("--config", cfg, "blueprint", "list")
    assert_error(res, "configuration_error")
    assert "revision" not in res.raw


def test_plugin_validation_runs_before_command(env):
    cfg = env.write("config.yaml", "enabled_plugins:\n  - ghost\n")
    res = env.run("--config", cfg, "blueprint", "create", stdin=BP)
    assert_error(res, "configuration_error")
    assert bp_names(env) == []


def test_plugin_validation_precedes_revision_errors(env):
    cfg = env.write("config.yaml", "enabled_plugins:\n  - ghost\n")
    res = env.run("--config", cfg, "--revision", "9.9", "blueprint", "list")
    assert_error(res, "configuration_error")
    assert "revision" not in res.raw


@pytest.mark.parametrize("text", ["enabled_plugins: []\n", "other: 1\n"])
def test_empty_or_absent_plugins_ok(env, text):
    cfg = env.write("config.yaml", text)
    res = env.run("--config", cfg, "blueprint", "list")
    assert res.code == 0, res


@pytest.mark.parametrize("value", ["scanner_alpha", "[1, 2]", "{a: b}", "[scanner_alpha, 3]"])
def test_enabled_plugins_bad_shape(env, value):
    (env.data / "plugins" / "scanner_alpha").mkdir(parents=True)
    cfg = env.write("config.yaml", f"enabled_plugins: {value}\n")
    assert_error(env.run("--config", cfg, "blueprint", "list"), "configuration_error")


@pytest.mark.parametrize("scope", ["project", "system"])
def test_recognized_scope_accepted_on_unprotected_command(env, scope):
    res = env.run("--scope", scope, "blueprint", "list")
    assert res.code == 0, res
    assert res.json == []
