"""Acceptance tests for access control, readiness check, schema lifecycle
and plugin configuration validation."""
import json
import subprocess
import sys

import pytest

from conftest import FORGE


class R:
    def __init__(self, proc):
        self.code = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        try:
            self.json = json.loads(proc.stdout)
        except (ValueError, TypeError):
            self.json = None

    def __repr__(self):
        return f"R(code={self.code}, stdout={self.stdout!r}, stderr={self.stderr!r})"


@pytest.fixture
def cli(tmp_path):
    data_dir = tmp_path / "data"

    def run(*args, stdin=None, flags=()):
        if stdin is not None and not isinstance(stdin, str):
            stdin = json.dumps(stdin)
        proc = subprocess.run(
            [sys.executable, str(FORGE), "--data-dir", str(data_dir), *flags, *args],
            input=stdin if stdin is not None else "",
            capture_output=True,
            text=True,
            timeout=30,
            cwd=str(tmp_path),
        )
        return R(proc)

    run.data_dir = data_dir
    run.tmp = tmp_path
    return run


def ok(r):
    assert r.code == 0, r
    assert isinstance(r.json, dict), r
    assert "error" not in r.json, r
    return r.json


def err(r, category):
    assert r.code == 1, r
    assert isinstance(r.json, dict), r
    assert r.json.get("error") == category, r
    return r.json


def body_of(obj):
    assert obj.get("revision") == "1.0", obj
    return {k: v for k, v in obj.items() if k != "revision"}


BP = {"name": "bp", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]}


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def rules(cli, text, name="rules.yaml"):
    return write(cli.tmp / name, text)


def config(cli, text, name="config.yaml"):
    return write(cli.tmp / name, text)


def bp_names(cli):
    body = ok(cli("blueprint", "list"))
    return [b["name"] for b in body["blueprints"]]


def create_bp(cli, flags=()):
    return cli("blueprint", "create", stdin=BP, flags=flags)


# ---------------- access control: blueprint create ----------------


def test_create_without_rules_file_proceeds(cli):
    ok(create_bp(cli))
    assert bp_names(cli) == ["bp"]


def test_create_without_rules_file_ignores_role(cli):
    ok(create_bp(cli, flags=["--role", "nobody", "--scope", "project"]))
    assert bp_names(cli) == ["bp"]


def test_create_with_matching_role(cli):
    rf = rules(cli, "blueprint:create: admin\nblueprint:delete: admin\n")
    body = ok(create_bp(cli, flags=["--rules-file", str(rf), "--role", "admin"]))
    assert body["name"] == "bp"
    assert bp_names(cli) == ["bp"]


def test_create_missing_role_forbidden(cli):
    rf = rules(cli, "blueprint:create: admin\n")
    err(create_bp(cli, flags=["--rules-file", str(rf)]), "forbidden")
    assert bp_names(cli) == []


def test_create_wrong_role_forbidden(cli):
    rf = rules(cli, "blueprint:create: admin\n")
    err(create_bp(cli, flags=["--rules-file", str(rf), "--role", "member"]), "forbidden")
    assert bp_names(cli) == []


def test_create_role_case_sensitive(cli):
    rf = rules(cli, "blueprint:create: admin\n")
    err(create_bp(cli, flags=["--rules-file", str(rf), "--role", "Admin"]), "forbidden")
    assert bp_names(cli) == []


def test_forbidden_error_carries_revision(cli):
    rf = rules(cli, "blueprint:create: admin\n")
    body = err(create_bp(cli, flags=["--rules-file", str(rf), "--role", "member"]), "forbidden")
    assert body.get("revision") == "1.0"


def test_create_no_entry_for_operation_proceeds(cli):
    rf = rules(cli, "blueprint:delete: admin\n")
    ok(create_bp(cli, flags=["--rules-file", str(rf)]))
    assert bp_names(cli) == ["bp"]


def test_system_scope_forbidden_without_rules(cli):
    err(create_bp(cli, flags=["--scope", "system"]), "forbidden")
    assert bp_names(cli) == []


def test_system_scope_forbidden_even_with_matching_role(cli):
    rf = rules(cli, "blueprint:create: admin\n")
    err(
        create_bp(cli, flags=["--rules-file", str(rf), "--role", "admin", "--scope", "system"]),
        "forbidden",
    )
    assert bp_names(cli) == []


def test_project_scope_explicit_allowed(cli):
    rf = rules(cli, "blueprint:create: admin\n")
    ok(create_bp(cli, flags=["--rules-file", str(rf), "--role", "admin", "--scope", "project"]))
    assert bp_names(cli) == ["bp"]


# ---------------- access control: blueprint delete ----------------


def test_delete_with_matching_role(cli):
    uuid = ok(create_bp(cli))["uuid"]
    rf = rules(cli, "blueprint:create: admin\nblueprint:delete: admin\n")
    ok(cli("blueprint", "delete", uuid, flags=["--rules-file", str(rf), "--role", "admin"]))
    assert bp_names(cli) == []


def test_delete_missing_role_forbidden(cli):
    uuid = ok(create_bp(cli))["uuid"]
    rf = rules(cli, "blueprint:delete: admin\n")
    err(cli("blueprint", "delete", uuid, flags=["--rules-file", str(rf)]), "forbidden")
    assert bp_names(cli) == ["bp"]


def test_delete_wrong_role_forbidden(cli):
    uuid = ok(create_bp(cli))["uuid"]
    rf = rules(cli, "blueprint:delete: operator\n")
    err(cli("blueprint", "delete", uuid, flags=["--rules-file", str(rf), "--role", "admin"]), "forbidden")
    assert bp_names(cli) == ["bp"]


def test_delete_system_scope_forbidden(cli):
    uuid = ok(create_bp(cli))["uuid"]
    err(cli("blueprint", "delete", uuid, flags=["--scope", "system"]), "forbidden")
    assert bp_names(cli) == ["bp"]


def test_delete_no_entry_proceeds(cli):
    uuid = ok(create_bp(cli))["uuid"]
    rf = rules(cli, "blueprint:create: admin\n")
    ok(cli("blueprint", "delete", uuid, flags=["--rules-file", str(rf)]))
    assert bp_names(cli) == []


def test_unprotected_operation_not_gated(cli):
    ok(create_bp(cli))
    rf = rules(cli, "blueprint:create: admin\nblueprint:delete: admin\n")
    body = ok(cli("blueprint", "list", flags=["--rules-file", str(rf), "--role", "member"]))
    assert [b["name"] for b in body["blueprints"]] == ["bp"]


def test_system_scope_allowed_on_unprotected_operation(cli):
    body = ok(cli("blueprint", "list", flags=["--scope", "system"]))
    assert body["blueprints"] == []


# ---------------- scope validation ----------------


@pytest.mark.parametrize("value", ["global", "System", "PROJECT", "", "tenant"])
def test_unrecognized_scope_validation_error_on_list(cli, value):
    err(cli("blueprint", "list", flags=["--scope", value]), "validation_error")


def test_unrecognized_scope_validation_error_on_create(cli):
    err(create_bp(cli, flags=["--scope", "bogus"]), "validation_error")
    assert bp_names(cli) == []


def test_unrecognized_scope_validation_error_on_other_resource(cli):
    err(cli("unit", "list", flags=["--scope", "bogus"]), "validation_error")


# ---------------- rules file via config ----------------


def test_rules_file_from_config(cli):
    rf = rules(cli, "blueprint:create: admin\n")
    cfg = config(cli, f"rules_file: {json.dumps(str(rf))}\n")
    err(create_bp(cli, flags=["--config", str(cfg), "--role", "member"]), "forbidden")
    assert bp_names(cli) == []
    ok(create_bp(cli, flags=["--config", str(cfg), "--role", "admin"]))
    assert bp_names(cli) == ["bp"]


def test_rules_file_flag_overrides_config(cli):
    strict = rules(cli, "blueprint:create: admin\n", name="strict.yaml")
    loose = rules(cli, "blueprint:create: member\n", name="loose.yaml")
    cfg = config(cli, f"rules_file: {json.dumps(str(strict))}\n")
    ok(create_bp(cli, flags=["--config", str(cfg), "--rules-file", str(loose), "--role", "member"]))
    assert bp_names(cli) == ["bp"]


def test_rules_file_flag_overrides_config_forbids(cli):
    strict = rules(cli, "blueprint:create: admin\n", name="strict.yaml")
    loose = rules(cli, "blueprint:create: member\n", name="loose.yaml")
    cfg = config(cli, f"rules_file: {json.dumps(str(loose))}\n")
    err(
        create_bp(cli, flags=["--config", str(cfg), "--rules-file", str(strict), "--role", "member"]),
        "forbidden",
    )
    assert bp_names(cli) == []


def test_config_without_rules_file_key_no_access_checks(cli):
    cfg = config(cli, "enabled_plugins: []\n")
    ok(create_bp(cli, flags=["--config", str(cfg)]))
    assert bp_names(cli) == ["bp"]


@pytest.mark.parametrize("value", ['""', "123", "[a, b]", "{x: 1}", "true", "null"])
def test_rules_file_config_invalid_value(cli, value):
    cfg = config(cli, f"rules_file: {value}\n")
    err(cli("blueprint", "list", flags=["--config", str(cfg)]), "configuration_error")


def test_rules_file_config_invalid_value_blocks_create(cli):
    cfg = config(cli, "rules_file: 42\n")
    err(create_bp(cli, flags=["--config", str(cfg)]), "configuration_error")
    assert bp_names(cli) == []


# ---------------- readiness check ----------------


def readiness(cli, flags=()):
    r = cli("check", "readiness", flags=flags)
    assert isinstance(r.json, dict), r
    assert r.json.get("status") in ("pass", "fail"), r
    checks = r.json.get("checks")
    assert isinstance(checks, list), r
    for c in checks:
        assert set(c) == {"detail", "name", "result"}, c
        assert c["result"] in ("pass", "fail"), c
    overall = "pass" if all(c["result"] == "pass" for c in checks) else "fail"
    assert r.json["status"] == overall, r
    assert r.code == (0 if overall == "pass" else 1), r
    named = [c for c in checks if c["name"] == "rules_file_format"]
    assert len(named) == 1, r
    return r, named[0]


def test_readiness_no_rules_file_passes(cli):
    r, c = readiness(cli)
    assert c["result"] == "pass"
    assert r.json["status"] == "pass"
    assert r.code == 0


def test_readiness_carries_revision(cli):
    r, _ = readiness(cli)
    assert r.json.get("revision") == "1.0", r


@pytest.mark.parametrize("name", ["rules.yaml", "rules.yml"])
def test_readiness_yaml_extension_passes(cli, name):
    rf = rules(cli, "blueprint:create: admin\n", name=name)
    r, c = readiness(cli, flags=["--rules-file", str(rf)])
    assert c["result"] == "pass"
    assert r.json["status"] == "pass"
    assert r.code == 0


def test_readiness_yaml_extension_with_brace_content_passes(cli):
    rf = rules(cli, '  {"blueprint:create": "admin"}\n', name="rules.yaml")
    r, c = readiness(cli, flags=["--rules-file", str(rf)])
    assert c["result"] == "pass"
    assert r.code == 0


def test_readiness_json_extension_fails(cli):
    rf = rules(cli, "blueprint:create: admin\n", name="rules.json")
    r, c = readiness(cli, flags=["--rules-file", str(rf)])
    assert c["result"] == "fail"
    assert r.json["status"] == "fail"
    assert r.code == 1


def test_readiness_missing_file_fails(cli):
    r, c = readiness(cli, flags=["--rules-file", str(cli.tmp / "nope.yaml")])
    assert c["result"] == "fail"
    assert r.json["status"] == "fail"
    assert r.code == 1


def test_readiness_other_extension_brace_content_fails(cli):
    rf = rules(cli, '\n   {"blueprint:create": "admin"}\n', name="rules.txt")
    r, c = readiness(cli, flags=["--rules-file", str(rf)])
    assert c["result"] == "fail"
    assert r.code == 1


def test_readiness_other_extension_yaml_content_fails(cli):
    rf = rules(cli, "blueprint:create: admin\n", name="rules.conf")
    r, c = readiness(cli, flags=["--rules-file", str(rf)])
    assert c["result"] == "fail"
    assert r.code == 1


def test_readiness_no_extension_fails(cli):
    rf = rules(cli, "blueprint:create: admin\n", name="rules")
    r, c = readiness(cli, flags=["--rules-file", str(rf)])
    assert c["result"] == "fail"
    assert r.code == 1


def test_readiness_rules_file_from_config(cli):
    rf = rules(cli, "blueprint:create: admin\n", name="rules.json")
    cfg = config(cli, f"rules_file: {json.dumps(str(rf))}\n")
    r, c = readiness(cli, flags=["--config", str(cfg)])
    assert c["result"] == "fail"
    assert r.code == 1


def test_readiness_flag_overrides_config(cli):
    bad = rules(cli, "blueprint:create: admin\n", name="rules.json")
    good = rules(cli, "blueprint:create: admin\n", name="rules.yml")
    cfg = config(cli, f"rules_file: {json.dumps(str(bad))}\n")
    r, c = readiness(cli, flags=["--config", str(cfg), "--rules-file", str(good)])
    assert c["result"] == "pass"
    assert r.code == 0


# ---------------- schema lifecycle ----------------


def test_schema_version_before_init_not_found(cli):
    err(cli("schema", "version"), "not_found")


def test_schema_upgrade_before_init_not_found(cli):
    err(cli("schema", "upgrade"), "not_found")


def test_schema_init_created(cli):
    assert body_of(ok(cli("schema", "init"))) == {"status": "created"}


def test_schema_version_after_init(cli):
    ok(cli("schema", "init"))
    assert body_of(ok(cli("schema", "version"))) == {"version": "1"}


def test_schema_init_twice_conflict(cli):
    ok(cli("schema", "init"))
    err(cli("schema", "init"), "conflict")
    assert body_of(ok(cli("schema", "version"))) == {"version": "1"}


def test_schema_upgrade_up_to_date(cli):
    ok(cli("schema", "init"))
    assert body_of(ok(cli("schema", "upgrade"))) == {"status": "up_to_date", "version": "1"}
    assert body_of(ok(cli("schema", "upgrade"))) == {"status": "up_to_date", "version": "1"}
    assert body_of(ok(cli("schema", "version"))) == {"version": "1"}


def test_schema_init_does_not_affect_blueprints(cli):
    ok(create_bp(cli))
    ok(cli("schema", "init"))
    assert bp_names(cli) == ["bp"]


# ---------------- plugin configuration validation ----------------


def make_plugin(cli, name):
    (cli.data_dir / "plugins" / name).mkdir(parents=True, exist_ok=True)


def test_registered_plugins_accepted(cli):
    make_plugin(cli, "scanner_alpha")
    make_plugin(cli, "scanner_beta")
    cfg = config(cli, "enabled_plugins:\n  - scanner_alpha\n  - scanner_beta\n")
    body = ok(cli("blueprint", "list", flags=["--config", str(cfg)]))
    assert body["blueprints"] == []


def test_unregistered_plugin_configuration_error(cli):
    make_plugin(cli, "scanner_alpha")
    cfg = config(cli, "enabled_plugins:\n  - scanner_alpha\n  - scanner_gamma\n")
    body = err(cli("blueprint", "list", flags=["--config", str(cfg)]), "configuration_error")
    assert "revision" not in body


def test_unregistered_plugin_without_plugins_dir(cli):
    cfg = config(cli, "enabled_plugins:\n  - scanner_alpha\n")
    body = err(cli("blueprint", "list", flags=["--config", str(cfg)]), "configuration_error")
    assert "revision" not in body


def test_plugin_file_not_directory_is_unregistered(cli):
    write(cli.data_dir / "plugins" / "scanner_alpha", "x")
    cfg = config(cli, "enabled_plugins:\n  - scanner_alpha\n")
    err(cli("blueprint", "list", flags=["--config", str(cfg)]), "configuration_error")


def test_unregistered_plugin_before_revision_negotiation(cli):
    cfg = config(cli, "enabled_plugins:\n  - ghost\n")
    body = err(
        cli("blueprint", "list", flags=["--config", str(cfg), "--revision", "9.9"]),
        "configuration_error",
    )
    assert "revision" not in body


def test_unregistered_plugin_blocks_create(cli):
    cfg = config(cli, "enabled_plugins:\n  - ghost\n")
    err(create_bp(cli, flags=["--config", str(cfg)]), "configuration_error")
    assert bp_names(cli) == []


def test_unregistered_plugin_blocks_schema_and_readiness(cli):
    cfg = config(cli, "enabled_plugins:\n  - ghost\n")
    err(cli("schema", "init", flags=["--config", str(cfg)]), "configuration_error")
    err(cli("check", "readiness", flags=["--config", str(cfg)]), "configuration_error")
    err(cli("schema", "version"), "not_found")


def test_empty_plugin_list_ok(cli):
    cfg = config(cli, "enabled_plugins: []\n")
    ok(cli("blueprint", "list", flags=["--config", str(cfg)]))


@pytest.mark.parametrize(
    "value",
    ["scanner_alpha", "42", "{a: b}", "[scanner_alpha, 3]", "[[scanner_alpha]]", "true"],
)
def test_enabled_plugins_wrong_shape(cli, value):
    make_plugin(cli, "scanner_alpha")
    cfg = config(cli, f"enabled_plugins: {value}\n")
    body = err(cli("blueprint", "list", flags=["--config", str(cfg)]), "configuration_error")
    assert "revision" not in body
