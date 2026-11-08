"""Acceptance tests for checkpoint 4: file relocation rules (scope: "file")."""

import json

import pytest

from helpers import events, load_yaml, run_migrate, write_file, write_rules


@pytest.fixture
def ws(tmp_path):
    configs = tmp_path / "configs"
    configs.mkdir()
    return tmp_path, configs


def _inh(tmp, obj):
    p = tmp / "inheritance.json"
    p.write_text(json.dumps(obj), encoding="utf-8")
    return p


def _files(root):
    return sorted(
        p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()
    )


def _reloc(frm, to):
    return {"event": "file_relocated", "from": frm, "to": to}


def _ref_update(f):
    return {"event": "file_updated", "file": f, "rules_applied": [], "reason": "inheritance_reference_update"}


def _y(path):
    return load_yaml(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# path_rename
# ---------------------------------------------------------------------------


def test_example1_path_rename(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "flatten_service_configs": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "services/$name/config.yaml",
                "new_path": "configs/$name.yaml",
            }
        },
    )
    api = "port: 8080\nname: api\n"
    worker = "port: 8081\nname: worker\n"
    write_file(configs, "services/api/config.yaml", api)
    write_file(configs, "services/worker/config.yaml", worker)
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events(res.stdout) == [
        _reloc("services/api/config.yaml", "configs/api.yaml"),
        _reloc("services/worker/config.yaml", "configs/worker.yaml"),
    ]
    assert _files(configs) == ["configs/api.yaml", "configs/worker.yaml"]
    # content preserved byte-for-byte
    assert (configs / "configs/api.yaml").read_text() == api
    assert (configs / "configs/worker.yaml").read_text() == worker


def test_path_rename_braced_variable_and_json(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "r": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "apps/$app/$env/settings.json",
                "new_path": "out/${env}/${app}.json",
            }
        },
    )
    text = '{\n    "a": 1\n}\n'
    write_file(configs, "apps/web/prod/settings.json", text)
    write_file(configs, "apps/web/prod/other.json", '{"b": 2}')
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events(res.stdout) == [_reloc("apps/web/prod/settings.json", "out/prod/web.json")]
    assert (configs / "out/prod/web.json").read_text() == text
    assert not (configs / "apps/web/prod/settings.json").exists()
    assert (configs / "apps/web/prod/other.json").exists()


def test_path_rename_no_match_no_output(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "r": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "services/$name/config.yaml",
                "new_path": "configs/$name.yaml",
            }
        },
    )
    write_file(configs, "services/api/other.yaml", "a: 1\n")
    write_file(configs, "config.yaml", "a: 1\n")
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == ""
    assert _files(configs) == ["config.yaml", "services/api/other.yaml"]


def test_example4_combined_content_transform_and_relocation(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "set_production": {"type": "replace_value", "key": "environment", "value": "production"},
            "rename_configs": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "temp/*.yaml",
                "new_path": "configs/*.yaml",
            },
        },
    )
    write_file(configs, "temp/app.yaml", "app: myapp\nenvironment: development\n")
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events(res.stdout) == [
        {"event": "file_updated", "file": "temp/app.yaml", "rules_applied": ["set_production"]},
        _reloc("temp/app.yaml", "configs/app.yaml"),
    ]
    assert _files(configs) == ["configs/app.yaml"]
    assert _y(configs / "configs/app.yaml") == {"app": "myapp", "environment": "production"}


def test_file_rules_do_not_count_as_content_rules(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "a_set": {"type": "replace_value", "key": "k", "value": 2},
            "b_move": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "$n.json",
                "new_path": "moved/${n}.json",
            },
        },
    )
    write_file(configs, "x.json", '{"k": 1}')
    write_file(configs, "y.json", '{"other": 1}')
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events(res.stdout) == [
        {"event": "file_updated", "file": "x.json", "rules_applied": ["a_set"]},
        _reloc("x.json", "moved/x.json"),
        _reloc("y.json", "moved/y.json"),
    ]
    assert json.loads((configs / "moved/x.json").read_text()) == {"k": 2}
    assert json.loads((configs / "moved/y.json").read_text()) == {"other": 1}


# ---------------------------------------------------------------------------
# content_rename
# ---------------------------------------------------------------------------


def test_example2_content_rename(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "name_by_service": {
                "type": "content_rename",
                "scope": "file",
                "file_pattern": "services/*/config.yaml",
                "variables": {"svc": "service.name"},
                "new_path": "${svc}.yaml",
            }
        },
    )
    write_file(configs, "services/api/config.yaml", "service:\n  name: api-gateway\n  port: 8080\n")
    write_file(configs, "services/worker/config.yaml", "service:\n  name: background-worker\n  port: 8081\n")
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events(res.stdout) == [
        _reloc("services/api/config.yaml", "services/api/api-gateway.yaml"),
        _reloc("services/worker/config.yaml", "services/worker/background-worker.yaml"),
    ]
    assert _files(configs) == ["services/api/api-gateway.yaml", "services/worker/background-worker.yaml"]
    assert _y(configs / "services/api/api-gateway.yaml") == {"service": {"name": "api-gateway", "port": 8080}}


def test_example6_multi_variable_content_rename(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "descriptive_names": {
                "type": "content_rename",
                "scope": "file",
                "file_pattern": "*.yaml",
                "variables": {"svc": "service.name", "env": "environment"},
                "new_path": "${svc}.${env}.yaml",
            }
        },
    )
    write_file(configs, "config.yaml", "service:\n  name: api\nenvironment: staging\nport: 8080\n")
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events(res.stdout) == [_reloc("config.yaml", "api.staging.yaml")]
    assert _files(configs) == ["api.staging.yaml"]
    assert _y(configs / "api.staging.yaml") == {"service": {"name": "api"}, "environment": "staging", "port": 8080}


def test_content_rename_skips_file_missing_variable(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "r": {
                "type": "content_rename",
                "scope": "file",
                "file_pattern": "*.yaml",
                "variables": {"svc": "service.name", "env": "environment"},
                "new_path": "${svc}-${env}.yaml",
            }
        },
    )
    write_file(configs, "a.yaml", "service:\n  name: api\nenvironment: prod\n")
    write_file(configs, "b.yaml", "service:\n  name: worker\n")
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events(res.stdout) == [_reloc("a.yaml", "api-prod.yaml")]
    assert _files(configs) == ["api-prod.yaml", "b.yaml"]


def test_content_rename_file_pattern_single_component(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "r": {
                "type": "content_rename",
                "scope": "file",
                "file_pattern": "*.yaml",
                "variables": {"n": "name"},
                "new_path": "${n}.yaml",
            }
        },
    )
    write_file(configs, "top.yaml", "name: first\n")
    write_file(configs, "sub/nested.yaml", "name: second\n")
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events(res.stdout) == [_reloc("top.yaml", "first.yaml")]
    assert _files(configs) == ["first.yaml", "sub/nested.yaml"]


def test_content_rename_recursive_glob_json(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "r": {
                "type": "content_rename",
                "scope": "file",
                "file_pattern": "services/**/*.json",
                "variables": {"n": "service.name"},
                "new_path": "${n}.json",
            }
        },
    )
    write_file(configs, "services/a/b/c.json", '{"service": {"name": "deep"}}')
    write_file(configs, "services/x/y.json", '{"service": {"name": "mid"}}')
    write_file(configs, "other/z.json", '{"service": {"name": "nope"}}')
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events(res.stdout) == [
        _reloc("services/a/b/c.json", "services/a/b/deep.json"),
        _reloc("services/x/y.json", "services/x/mid.json"),
    ]
    assert _files(configs) == ["other/z.json", "services/a/b/deep.json", "services/x/mid.json"]
    assert json.loads((configs / "services/a/b/deep.json").read_text()) == {"service": {"name": "deep"}}


def test_example8_content_variables_in_subdirectory(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "organize_by_region": {
                "type": "content_rename",
                "scope": "file",
                "file_pattern": "services/*.yaml",
                "variables": {"region": "aws.region", "name": "service.name"},
                "new_path": "${region}/${name}.yaml",
            }
        },
    )
    write_file(configs, "services/app.yaml", "service:\n  name: api\naws:\n  region: us-west-2\n")
    write_file(configs, "services/worker.yaml", "service:\n  name: worker\naws:\n  region: eu-west-1\n")
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events(res.stdout) == [
        _reloc("services/app.yaml", "services/us-west-2/api.yaml"),
        _reloc("services/worker.yaml", "services/eu-west-1/worker.yaml"),
    ]
    assert _files(configs) == ["services/eu-west-1/worker.yaml", "services/us-west-2/api.yaml"]


def test_content_rename_uses_transformed_content(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "a_env": {"type": "replace_value", "key": "env", "value": "prod"},
            "b_rename": {
                "type": "content_rename",
                "scope": "file",
                "file_pattern": "*.json",
                "variables": {"e": "env"},
                "new_path": "app-${e}.json",
            },
        },
    )
    write_file(configs, "app.json", '{"env": "dev"}')
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events(res.stdout) == [
        {"event": "file_updated", "file": "app.json", "rules_applied": ["a_env"]},
        _reloc("app.json", "app-prod.json"),
    ]
    assert json.loads((configs / "app-prod.json").read_text()) == {"env": "prod"}


# ---------------------------------------------------------------------------
# relocate_files
# ---------------------------------------------------------------------------


def test_example3_bulk_relocation(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "consolidate_envs": {
                "type": "relocate_files",
                "scope": "file",
                "source_pattern": "environments/$env/*.yaml",
                "destination": "configs/${env}/",
            }
        },
    )
    for env in ("staging", "production"):
        write_file(configs, f"environments/{env}/app.yaml", f"name: app-{env}\n")
        write_file(configs, f"environments/{env}/db.yaml", f"name: db-{env}\n")
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events(res.stdout) == [
        _reloc("environments/production/app.yaml", "configs/production/app.yaml"),
        _reloc("environments/production/db.yaml", "configs/production/db.yaml"),
        _reloc("environments/staging/app.yaml", "configs/staging/app.yaml"),
        _reloc("environments/staging/db.yaml", "configs/staging/db.yaml"),
    ]
    assert _files(configs) == [
        "configs/production/app.yaml",
        "configs/production/db.yaml",
        "configs/staging/app.yaml",
        "configs/staging/db.yaml",
    ]
    assert (configs / "configs/staging/db.yaml").read_text() == "name: db-staging\n"


def test_relocate_literal_source_to_directory(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "m": {
                "type": "relocate_files",
                "scope": "file",
                "source_pattern": "base.yaml",
                "destination": "common/",
            }
        },
    )
    write_file(configs, "base.yaml", "timeout: 30\n")
    write_file(configs, "app.yaml", "app: myapp\n")
    res = run_migrate(rules, configs)
    assert res.returncode == 0, res.stderr
    assert events(res.stdout) == [_reloc("base.yaml", "common/base.yaml")]
    assert _files(configs) == ["app.yaml", "common/base.yaml"]
    assert (configs / "common/base.yaml").read_text() == "timeout: 30\n"


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


def test_example7_collision_between_moves_is_atomic(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "flatten_structure": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "services/*/deploy/$env.yaml",
                "new_path": "deployments/${env}.yaml",
            }
        },
    )
    paths = [
        "services/api/deploy/production.yaml",
        "services/api/deploy/staging.yaml",
        "services/worker/deploy/production.yaml",
        "services/worker/deploy/staging.yaml",
    ]
    for p in paths:
        write_file(configs, p, "a: 1\n")
    res = run_migrate(rules, configs)
    assert res.returncode != 0
    assert "Error: destination already exists: deployments/" in res.stderr
    assert res.stdout.strip() == ""
    assert _files(configs) == paths


def test_collision_with_existing_file(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "r": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "services/$name/config.yaml",
                "new_path": "configs/$name.yaml",
            }
        },
    )
    write_file(configs, "services/api/config.yaml", "a: 1\n")
    write_file(configs, "services/web/config.yaml", "a: 2\n")
    write_file(configs, "configs/web.yaml", "existing: true\n")
    res = run_migrate(rules, configs)
    assert res.returncode != 0
    assert "Error: destination already exists: configs/web.yaml" in res.stderr
    assert res.stdout.strip() == ""
    # nothing moved
    assert _files(configs) == ["configs/web.yaml", "services/api/config.yaml", "services/web/config.yaml"]
    assert (configs / "configs/web.yaml").read_text() == "existing: true\n"


def test_collision_relocate_files_existing_destination(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "m": {
                "type": "relocate_files",
                "scope": "file",
                "source_pattern": "base.yaml",
                "destination": "common/",
            }
        },
    )
    write_file(configs, "base.yaml", "a: 1\n")
    write_file(configs, "common/base.yaml", "b: 2\n")
    res = run_migrate(rules, configs)
    assert res.returncode != 0
    assert "Error: destination already exists: common/base.yaml" in res.stderr
    assert (configs / "base.yaml").read_text() == "a: 1\n"
    assert (configs / "common/base.yaml").read_text() == "b: 2\n"


def test_invalid_glob_pattern(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "rename_services": {
                "type": "content_rename",
                "scope": "file",
                "file_pattern": "*.{yaml",
                "variables": {"n": "name"},
                "new_path": "${n}.yaml",
            }
        },
    )
    write_file(configs, "a.yaml", "name: x\n")
    res = run_migrate(rules, configs)
    assert res.returncode != 0
    assert "Error: invalid file pattern in rule 'rename_services': *.{yaml" in res.stderr
    assert res.stdout.strip() == ""
    assert _files(configs) == ["a.yaml"]


# ---------------------------------------------------------------------------
# Inheritance reference updates
# ---------------------------------------------------------------------------


def test_example5_referenced_file_moves(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "move_base_configs": {
                "type": "relocate_files",
                "scope": "file",
                "source_pattern": "base.yaml",
                "destination": "common/",
            }
        },
    )
    inh = _inh(tmp, {"yaml": {"pattern": "extends"}})
    write_file(configs, "base.yaml", "timeout: 30\nregion: us-west-2\n")
    write_file(configs, "app.yaml", "extends: base.yaml\napp: myapp\n")
    res = run_migrate(rules, configs, "--inheritance", inh)
    assert res.returncode == 0, res.stderr
    evs = events(res.stdout)
    # Content-phase events (if any) come first; then relocation, then ref update.
    tail = [e for e in evs if e["event"] == "file_relocated" or "reason" in e]
    assert tail == [_reloc("base.yaml", "common/base.yaml"), _ref_update("app.yaml")]
    assert evs[-2:] == tail
    assert _files(configs) == ["app.yaml", "common/base.yaml"]
    app = _y(configs / "app.yaml")
    assert app["extends"] == "common/base.yaml"
    assert app["app"] == "myapp"


def test_referencing_file_moves_into_subdirectory(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "a_set_env": {"type": "replace_value", "key": "environment", "value": "production"},
            "move_to_deploy": {
                "type": "content_rename",
                "scope": "file",
                "file_pattern": "*.yaml",
                "variables": {"env": "environment"},
                "new_path": "deploy/${env}.yaml",
            },
        },
    )
    inh = _inh(tmp, {"yaml": {"pattern": "extends"}})
    write_file(configs, "base.yaml", "timeout: 30\n")
    write_file(configs, "app.yaml", "extends: base.yaml\napp: myapp\nenvironment: development\n")
    res = run_migrate(rules, configs, "--inheritance", inh)
    assert res.returncode == 0, res.stderr
    assert events(res.stdout) == [
        {"event": "file_updated", "file": "app.yaml", "rules_applied": ["a_set_env"]},
        _reloc("app.yaml", "deploy/production.yaml"),
        _ref_update("deploy/production.yaml"),
    ]
    assert _files(configs) == ["base.yaml", "deploy/production.yaml"]
    assert _y(configs / "deploy/production.yaml") == {
        "extends": "../base.yaml",
        "app": "myapp",
        "timeout": 30,
        "environment": "production",
    }
    assert _y(configs / "base.yaml") == {"timeout": 30}


def test_reference_unchanged_when_both_move_together(ws):
    tmp, configs = ws
    rules = write_rules(
        tmp / "rules.json",
        {
            "m": {
                "type": "relocate_files",
                "scope": "file",
                "source_pattern": "old/*.json",
                "destination": "new/",
            }
        },
    )
    inh = _inh(tmp, {"json": {"pattern": "extends"}})
    write_file(configs, "old/base.json", '{"t": 1}')
    write_file(configs, "old/app.json", '{"extends": "base.json", "a": 1}')
    res = run_migrate(rules, configs, "--inheritance", inh)
    assert res.returncode == 0, res.stderr
    evs = events(res.stdout)
    assert [e for e in evs if e["event"] == "file_relocated"] == [
        _reloc("old/app.json", "new/app.json"),
        _reloc("old/base.json", "new/base.json"),
    ]
    # relative relationship unchanged -> no reference update event
    assert not any(e.get("reason") == "inheritance_reference_update" for e in evs)
    assert _files(configs) == ["new/app.json", "new/base.json"]
