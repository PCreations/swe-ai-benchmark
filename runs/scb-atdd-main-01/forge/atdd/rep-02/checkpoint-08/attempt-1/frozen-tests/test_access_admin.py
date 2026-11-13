"""Acceptance tests for access control, readiness, schema lifecycle and plugins."""
import pytest

from conftest import assert_error, simple_bp


def write(path, text):
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def rules(tmp_path):
    def make(text, name="rules.yaml"):
        return write(tmp_path / name, text)
    return make


@pytest.fixture
def config(tmp_path):
    def make(text, name="config.yaml"):
        return write(tmp_path / name, text)
    return make


ADMIN_RULES = "blueprint:create: admin\nblueprint:delete: admin\n"


def names(forge):
    r = forge.blueprint("list")
    assert r.returncode == 0, r
    return [b["name"] for b in r.json]


def create(forge, name, *flags):
    return forge.run(*flags, "blueprint", "create", stdin=simple_bp(name))


def delete(forge, uuid, *flags):
    return forge.run(*flags, "blueprint", "delete", uuid)


# ---------------------------------------------------------------- scope

def test_no_rules_create_and_delete_proceed(forge):
    r = create(forge, "a")
    assert r.returncode == 0, r
    r2 = delete(forge, r.json["uuid"])
    assert r2.returncode == 0, r2
    assert names(forge) == []


def test_explicit_project_scope_without_rules_proceeds(forge):
    r = create(forge, "a", "--scope", "project")
    assert r.returncode == 0, r
    assert names(forge) == ["a"]


def test_system_scope_create_forbidden_without_rules(forge):
    assert_error(create(forge, "a", "--scope", "system"), "forbidden")
    assert names(forge) == []


def test_system_scope_create_forbidden_even_with_matching_role(forge, rules):
    rf = rules(ADMIN_RULES)
    r = create(forge, "a", "--rules-file", str(rf), "--role", "admin", "--scope", "system")
    assert_error(r, "forbidden")
    assert names(forge) == []


def test_system_scope_delete_forbidden(forge):
    bp = forge.create_ok(simple_bp("a"))
    assert_error(delete(forge, bp["uuid"], "--scope", "system"), "forbidden")
    assert names(forge) == ["a"]


def test_system_scope_allowed_on_unprotected_command(forge):
    forge.create_ok(simple_bp("a"))
    r = forge.run("--scope", "system", "blueprint", "list")
    assert r.returncode == 0, r
    assert [b["name"] for b in r.json] == ["a"]


@pytest.mark.parametrize("value", ["global", "System", "PROJECT", ""])
def test_unrecognized_scope_is_validation_error(forge, value):
    assert_error(forge.run("--scope", value, "blueprint", "list"), "validation_error")


def test_unrecognized_scope_on_create_is_validation_error_and_no_side_effect(forge):
    assert_error(create(forge, "a", "--scope", "tenant"), "validation_error")
    assert names(forge) == []


# ---------------------------------------------------------------- roles

def test_matching_role_allows_create_and_delete(forge, rules):
    rf = rules(ADMIN_RULES)
    r = create(forge, "a", "--rules-file", str(rf), "--role", "admin")
    assert r.returncode == 0, r
    assert r.json["name"] == "a"
    r2 = delete(forge, r.json["uuid"], "--rules-file", str(rf), "--role", "admin")
    assert r2.returncode == 0, r2
    assert names(forge) == []


def test_missing_role_forbidden_on_create(forge, rules):
    rf = rules(ADMIN_RULES)
    assert_error(create(forge, "a", "--rules-file", str(rf)), "forbidden")
    assert names(forge) == []


def test_missing_role_forbidden_on_delete(forge, rules):
    rf = rules(ADMIN_RULES)
    bp = forge.create_ok(simple_bp("a"))
    assert_error(delete(forge, bp["uuid"], "--rules-file", str(rf)), "forbidden")
    assert names(forge) == ["a"]


@pytest.mark.parametrize("role", ["viewer", "Admin", "ADMIN", "admin2", "adm"])
def test_mismatched_role_forbidden(forge, rules, role):
    rf = rules(ADMIN_RULES)
    assert_error(create(forge, "a", "--rules-file", str(rf), "--role", role), "forbidden")
    assert names(forge) == []


def test_mismatched_role_forbidden_on_delete(forge, rules):
    rf = rules(ADMIN_RULES)
    bp = forge.create_ok(simple_bp("a"))
    r = delete(forge, bp["uuid"], "--rules-file", str(rf), "--role", "viewer")
    assert_error(r, "forbidden")
    assert names(forge) == ["a"]


def test_operation_without_rule_entry_proceeds(forge, rules):
    rf = rules("blueprint:create: admin\n")
    bp = forge.create_ok(simple_bp("a"))
    r = delete(forge, bp["uuid"], "--rules-file", str(rf))
    assert r.returncode == 0, r
    assert names(forge) == []
    assert_error(create(forge, "b", "--rules-file", str(rf)), "forbidden")


def test_custom_role_name(forge, rules):
    rf = rules("blueprint:create: ops-team\n")
    assert_error(create(forge, "a", "--rules-file", str(rf), "--role", "admin"), "forbidden")
    r = create(forge, "a", "--rules-file", str(rf), "--role", "ops-team")
    assert r.returncode == 0, r


def test_role_and_rules_flags_accepted_on_unprotected_commands(forge, rules):
    rf = rules(ADMIN_RULES)
    r = forge.run("--rules-file", str(rf), "--role", "viewer", "blueprint", "list")
    assert r.returncode == 0, r
    assert r.json == []


def test_rules_file_from_config(forge, rules, config):
    rf = rules(ADMIN_RULES)
    cf = config(f"rules_file: {rf}\n")
    assert_error(create(forge, "a", "--config", str(cf)), "forbidden")
    assert_error(create(forge, "a", "--config", str(cf), "--role", "user"), "forbidden")
    r = create(forge, "a", "--config", str(cf), "--role", "admin")
    assert r.returncode == 0, r
    assert names(forge) == ["a"]


def test_rules_file_flag_overrides_config(forge, rules, config):
    rf_admin = rules(ADMIN_RULES, "admin.yaml")
    rf_ops = rules("blueprint:create: ops\n", "ops.yaml")
    cf = config(f"rules_file: {rf_admin}\n")
    r = create(forge, "a", "--config", str(cf), "--rules-file", str(rf_ops), "--role", "ops")
    assert r.returncode == 0, r
    r2 = create(forge, "b", "--config", str(cf), "--rules-file", str(rf_ops), "--role", "admin")
    assert_error(r2, "forbidden")
    assert names(forge) == ["a"]


@pytest.mark.parametrize("value", ['""', "5", "[a, b]", "{x: y}", "true"])
def test_invalid_rules_file_config_value(forge, config, value):
    cf = config(f"rules_file: {value}\n")
    r = forge.run("--config", str(cf), "blueprint", "list")
    assert_error(r, "configuration_error")


def test_invalid_rules_file_config_value_blocks_create(forge, config):
    cf = config("rules_file: 42\n")
    assert_error(create(forge, "a", "--config", str(cf)), "configuration_error")
    assert names(forge) == []


# ---------------------------------------------------------------- readiness

def readiness(forge, *flags):
    r = forge.run(*flags, "check", "readiness")
    assert isinstance(r.json, dict), r
    assert r.json.get("status") in ("pass", "fail"), r
    checks = r.json.get("checks")
    assert isinstance(checks, list), r
    for c in checks:
        assert {"detail", "name", "result"} <= set(c), r
    by_name = {c["name"]: c for c in checks}
    assert "rules_file_format" in by_name, r
    overall = "pass" if all(c["result"] == "pass" for c in checks) else "fail"
    assert r.json["status"] == overall, r
    assert r.returncode == (0 if overall == "pass" else 1), r
    return r, by_name["rules_file_format"]["result"]


def test_readiness_no_rules_file_passes(forge):
    r, res = readiness(forge)
    assert res == "pass"
    assert r.json["status"] == "pass"
    assert r.returncode == 0


@pytest.mark.parametrize("name", ["rules.yaml", "rules.yml"])
def test_readiness_yaml_rules_file_passes(forge, rules, name):
    rf = rules(ADMIN_RULES, name)
    r, res = readiness(forge, "--rules-file", str(rf))
    assert res == "pass"
    assert r.json["status"] == "pass"
    assert r.returncode == 0


def test_readiness_yaml_extension_wins_over_json_like_content(forge, rules):
    rf = rules('{"blueprint:create": "admin"}\n', "rules.yaml")
    r, res = readiness(forge, "--rules-file", str(rf))
    assert res == "pass"
    assert r.returncode == 0


def test_readiness_json_extension_fails(forge, rules):
    rf = rules('{"blueprint:create": "admin"}\n', "rules.json")
    r, res = readiness(forge, "--rules-file", str(rf))
    assert res == "fail"
    assert r.json["status"] == "fail"
    assert r.returncode == 1


def test_readiness_json_extension_with_yaml_content_fails(forge, rules):
    rf = rules(ADMIN_RULES, "rules.json")
    r, res = readiness(forge, "--rules-file", str(rf))
    assert res == "fail"
    assert r.returncode == 1


def test_readiness_missing_file_fails(forge, tmp_path):
    r, res = readiness(forge, "--rules-file", str(tmp_path / "absent.yaml"))
    assert res == "fail"
    assert r.returncode == 1


def test_readiness_unknown_extension_brace_content_fails(forge, rules):
    rf = rules('  \n\t {"blueprint:create": "admin"}\n', "rules.txt")
    r, res = readiness(forge, "--rules-file", str(rf))
    assert res == "fail"
    assert r.returncode == 1


def test_readiness_unknown_extension_other_content_fails(forge, rules):
    rf = rules(ADMIN_RULES, "rules.conf")
    r, res = readiness(forge, "--rules-file", str(rf))
    assert res == "fail"
    assert r.returncode == 1


def test_readiness_uses_config_rules_file(forge, rules, config):
    rf = rules('{"blueprint:create": "admin"}\n', "rules.json")
    cf = config(f"rules_file: {rf}\n")
    r, res = readiness(forge, "--config", str(cf))
    assert res == "fail"
    assert r.returncode == 1


def test_readiness_flag_overrides_config_rules_file(forge, rules, config):
    bad = rules('{"blueprint:create": "admin"}\n', "rules.json")
    good = rules(ADMIN_RULES, "rules.yaml")
    cf = config(f"rules_file: {bad}\n")
    r, res = readiness(forge, "--config", str(cf), "--rules-file", str(good))
    assert res == "pass"
    assert r.returncode == 0


# ---------------------------------------------------------------- schema

def test_schema_init_then_version(forge):
    r = forge.run("schema", "init")
    assert r.returncode == 0, r
    assert r.json == {"status": "created"}, r
    v = forge.run("schema", "version")
    assert v.returncode == 0, v
    assert v.json == {"version": "1"}, v


def test_schema_init_twice_conflict(forge):
    assert forge.run("schema", "init").returncode == 0
    assert_error(forge.run("schema", "init"), "conflict")
    v = forge.run("schema", "version")
    assert v.returncode == 0, v
    assert v.json["version"] == "1"


def test_schema_version_without_init_not_found(forge):
    assert_error(forge.run("schema", "version"), "not_found")


def test_schema_upgrade_without_init_not_found(forge):
    assert_error(forge.run("schema", "upgrade"), "not_found")
    assert_error(forge.run("schema", "version"), "not_found")


def test_schema_upgrade_at_head_up_to_date(forge):
    assert forge.run("schema", "init").returncode == 0
    r = forge.run("schema", "upgrade")
    assert r.returncode == 0, r
    assert r.json == {"status": "up_to_date", "version": "1"}, r
    r2 = forge.run("schema", "upgrade")
    assert r2.returncode == 0, r2
    assert r2.json == {"status": "up_to_date", "version": "1"}, r2


# ---------------------------------------------------------------- plugins

def make_plugin(forge, name):
    (forge.data_dir / "plugins" / name).mkdir(parents=True, exist_ok=True)


def test_registered_plugins_allow_startup(forge, config):
    make_plugin(forge, "scanner_alpha")
    make_plugin(forge, "scanner_beta")
    cf = config("enabled_plugins:\n  - scanner_alpha\n  - scanner_beta\n")
    r = forge.run("--config", str(cf), "blueprint", "list")
    assert r.returncode == 0, r
    assert r.json == []


def test_unregistered_plugin_configuration_error_without_revision(forge, config):
    make_plugin(forge, "scanner_alpha")
    cf = config("enabled_plugins:\n  - scanner_alpha\n  - scanner_gamma\n")
    r = forge.run("--config", str(cf), "blueprint", "list")
    assert r.returncode == 1, r
    assert isinstance(r.raw, dict), r
    assert r.raw.get("error") == "configuration_error", r
    assert "detail" in r.raw, r
    assert "revision" not in r.raw, r


def test_unregistered_plugin_error_even_with_revision_flag(forge, config):
    cf = config("enabled_plugins:\n  - scanner_alpha\n")
    r = forge.run("--config", str(cf), "--revision", "1.2", "blueprint", "list")
    assert r.returncode == 1, r
    assert r.raw.get("error") == "configuration_error", r
    assert "revision" not in r.raw, r


def test_unregistered_plugin_blocks_create(forge, config):
    cf = config("enabled_plugins:\n  - nope\n")
    r = create(forge, "a", "--config", str(cf))
    assert r.returncode == 1, r
    assert r.raw.get("error") == "configuration_error", r
    assert names(forge) == []


def test_plugin_must_be_directory(forge, config):
    (forge.data_dir / "plugins").mkdir()
    (forge.data_dir / "plugins" / "scanner_file").write_text("x")
    cf = config("enabled_plugins:\n  - scanner_file\n")
    r = forge.run("--config", str(cf), "blueprint", "list")
    assert r.returncode == 1, r
    assert r.raw.get("error") == "configuration_error", r


@pytest.mark.parametrize("body", ["enabled_plugins: []\n", "{}\n"])
def test_empty_or_absent_plugins_no_validation(forge, config, body):
    cf = config(body)
    r = forge.run("--config", str(cf), "blueprint", "list")
    assert r.returncode == 0, r
    assert r.json == []


@pytest.mark.parametrize(
    "value",
    ["scanner_alpha", "5", "{a: b}", "[1, 2]", "[scanner_alpha, 3]", "[[scanner_alpha]]"],
)
def test_invalid_enabled_plugins_shape(forge, config, value):
    make_plugin(forge, "scanner_alpha")
    cf = config(f"enabled_plugins: {value}\n")
    r = forge.run("--config", str(cf), "blueprint", "list")
    assert r.returncode == 1, r
    assert isinstance(r.raw, dict), r
    assert r.raw.get("error") == "configuration_error", r
