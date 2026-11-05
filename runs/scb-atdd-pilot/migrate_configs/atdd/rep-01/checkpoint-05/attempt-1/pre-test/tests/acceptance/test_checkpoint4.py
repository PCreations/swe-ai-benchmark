"""Acceptance tests for checkpoint 4: file relocation rules (scope: "file")."""

import json

from conftest import _run, load_toml, load_yaml


def _updated(file, rules):
    return {"event": "file_updated", "file": file, "rules_applied": rules}


def _moved(src, dst):
    return {"event": "file_relocated", "from": src, "to": dst}


def _ref_update(file):
    return {
        "event": "file_updated",
        "file": file,
        "rules_applied": [],
        "reason": "inheritance_reference_update",
    }


def _migrate_inh(workspace, inheritance):
    inh = workspace.root / "inheritance.json"
    inh.write_text(json.dumps(inheritance), encoding="utf-8")
    return _run([workspace.rules, workspace.configs, "--inheritance", inh])


def _exists(workspace, rel):
    return (workspace.configs / rel).is_file()


def _output(r):
    return r.stdout + r.stderr


def _relocation_tail(events):
    """Events from the first file_relocated onward."""
    for i, e in enumerate(events):
        if e.get("event") == "file_relocated":
            return events[i:]
    return []


# ---------------------------------------------------------------------------
# Spec examples
# ---------------------------------------------------------------------------


def test_example1_path_rename(workspace):
    workspace.write_rules(
        {
            "flatten_service_configs": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "services/$name/config.yaml",
                "new_path": "configs/$name.yaml",
            }
        }
    )
    workspace.write("services/api/config.yaml", "port: 8080\n")
    workspace.write("services/worker/config.yaml", "port: 8081\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [
        _moved("services/api/config.yaml", "configs/api.yaml"),
        _moved("services/worker/config.yaml", "configs/worker.yaml"),
    ]
    assert not _exists(workspace, "services/api/config.yaml")
    assert not _exists(workspace, "services/worker/config.yaml")
    assert load_yaml(workspace.read("configs/api.yaml")) == {"port": 8080}
    assert load_yaml(workspace.read("configs/worker.yaml")) == {"port": 8081}


def test_example2_content_rename(workspace):
    workspace.write_rules(
        {
            "name_by_service": {
                "type": "content_rename",
                "scope": "file",
                "file_pattern": "services/*/config.yaml",
                "variables": {"svc": "service.name"},
                "new_path": "${svc}.yaml",
            }
        }
    )
    workspace.write("services/api/config.yaml", "service:\n  name: api-gateway\n  port: 8080\n")
    workspace.write("services/worker/config.yaml", "service:\n  name: background-worker\n  port: 8081\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [
        _moved("services/api/config.yaml", "services/api/api-gateway.yaml"),
        _moved("services/worker/config.yaml", "services/worker/background-worker.yaml"),
    ]
    assert not _exists(workspace, "services/api/config.yaml")
    assert load_yaml(workspace.read("services/api/api-gateway.yaml")) == {
        "service": {"name": "api-gateway", "port": 8080}
    }
    assert load_yaml(workspace.read("services/worker/background-worker.yaml")) == {
        "service": {"name": "background-worker", "port": 8081}
    }


def test_example3_bulk_relocation(workspace):
    workspace.write_rules(
        {
            "consolidate_envs": {
                "type": "relocate_files",
                "scope": "file",
                "source_pattern": "environments/$env/*.yaml",
                "destination": "configs/${env}/",
            }
        }
    )
    for env in ("staging", "production"):
        workspace.write(f"environments/{env}/app.yaml", f"name: app-{env}\n")
        workspace.write(f"environments/{env}/db.yaml", f"name: db-{env}\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [
        _moved("environments/production/app.yaml", "configs/production/app.yaml"),
        _moved("environments/production/db.yaml", "configs/production/db.yaml"),
        _moved("environments/staging/app.yaml", "configs/staging/app.yaml"),
        _moved("environments/staging/db.yaml", "configs/staging/db.yaml"),
    ]
    for env in ("staging", "production"):
        assert not _exists(workspace, f"environments/{env}/app.yaml")
        assert load_yaml(workspace.read(f"configs/{env}/app.yaml")) == {"name": f"app-{env}"}
        assert load_yaml(workspace.read(f"configs/{env}/db.yaml")) == {"name": f"db-{env}"}


def test_example4_content_transform_then_relocation(workspace):
    workspace.write_rules(
        {
            "set_production": {"type": "replace_value", "key": "environment", "value": "production"},
            "rename_configs": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "temp/*.yaml",
                "new_path": "configs/*.yaml",
            },
        }
    )
    workspace.write("temp/app.yaml", "app: myapp\nenvironment: development\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [
        _updated("temp/app.yaml", ["set_production"]),
        _moved("temp/app.yaml", "configs/app.yaml"),
    ]
    assert not _exists(workspace, "temp/app.yaml")
    assert load_yaml(workspace.read("configs/app.yaml")) == {"app": "myapp", "environment": "production"}


def test_example5_inheritance_reference_update_referenced_moves(workspace):
    workspace.write_rules(
        {
            "move_base_configs": {
                "type": "relocate_files",
                "scope": "file",
                "source_pattern": "base.yaml",
                "destination": "common/",
            }
        }
    )
    workspace.write("base.yaml", "timeout: 30\nregion: us-west-2\n")
    workspace.write("app.yaml", "extends: base.yaml\napp: myapp\n")
    r = _migrate_inh(workspace, {"yaml": {"pattern": "extends"}})
    assert r.returncode == 0, r.stderr
    assert _relocation_tail(r.events) == [
        _moved("base.yaml", "common/base.yaml"),
        _ref_update("app.yaml"),
    ]
    assert not _exists(workspace, "base.yaml")
    assert load_yaml(workspace.read("common/base.yaml")) == {"timeout": 30, "region": "us-west-2"}
    app = load_yaml(workspace.read("app.yaml"))
    assert app["extends"] == "common/base.yaml"
    assert app["app"] == "myapp"


def test_example6_multi_variable_content_rename(workspace):
    workspace.write_rules(
        {
            "descriptive_names": {
                "type": "content_rename",
                "scope": "file",
                "file_pattern": "*.yaml",
                "variables": {"svc": "service.name", "env": "environment"},
                "new_path": "${svc}.${env}.yaml",
            }
        }
    )
    workspace.write("config.yaml", "service:\n  name: api\nenvironment: staging\nport: 8080\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_moved("config.yaml", "api.staging.yaml")]
    assert not _exists(workspace, "config.yaml")
    assert load_yaml(workspace.read("api.staging.yaml")) == {
        "service": {"name": "api"},
        "environment": "staging",
        "port": 8080,
    }


def test_example7_wildcard_collision_is_atomic(workspace):
    workspace.write_rules(
        {
            "flatten_structure": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "services/*/deploy/$env.yaml",
                "new_path": "deployments/${env}.yaml",
            }
        }
    )
    for svc in ("api", "worker"):
        for env in ("staging", "production"):
            workspace.write(f"services/{svc}/deploy/{env}.yaml", f"svc: {svc}\nenv: {env}\n")
    r = workspace.migrate()
    assert r.returncode == 1
    out = _output(r)
    assert "Error: destination already exists: deployments/" in out
    # Nothing moved
    for svc in ("api", "worker"):
        for env in ("staging", "production"):
            assert _exists(workspace, f"services/{svc}/deploy/{env}.yaml")
    assert not (workspace.configs / "deployments").exists() or not any(
        (workspace.configs / "deployments").iterdir()
    )
    assert "file_relocated" not in r.stdout


def test_example8_content_variables_in_subdirectory(workspace):
    workspace.write_rules(
        {
            "organize_by_region": {
                "type": "content_rename",
                "scope": "file",
                "file_pattern": "services/*.yaml",
                "variables": {"region": "aws.region", "name": "service.name"},
                "new_path": "${region}/${name}.yaml",
            }
        }
    )
    workspace.write("services/app.yaml", "service:\n  name: api\naws:\n  region: us-west-2\n")
    workspace.write("services/worker.yaml", "service:\n  name: worker\naws:\n  region: eu-west-1\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [
        _moved("services/app.yaml", "services/us-west-2/api.yaml"),
        _moved("services/worker.yaml", "services/eu-west-1/worker.yaml"),
    ]
    assert not _exists(workspace, "services/app.yaml")
    assert not _exists(workspace, "services/worker.yaml")
    assert load_yaml(workspace.read("services/us-west-2/api.yaml"))["service"]["name"] == "api"
    assert load_yaml(workspace.read("services/eu-west-1/worker.yaml"))["service"]["name"] == "worker"


def test_example9_complex_multi_phase(workspace):
    workspace.write_rules(
        {
            "add_environment": {"type": "merge_data", "data": {"environment": "production"}},
            "move_to_deploy": {
                "type": "content_rename",
                "scope": "file",
                "file_pattern": "*.yaml",
                "variables": {"env": "environment"},
                "new_path": "deploy/${env}.yaml",
            },
        }
    )
    workspace.write("base.yaml", "timeout: 30\n")
    workspace.write("app.yaml", "extends: base.yaml\napp: myapp\n")
    r = _migrate_inh(workspace, {"yaml": {"pattern": "extends"}})
    assert r.returncode == 0, r.stderr
    assert r.events == [
        _updated("app.yaml", ["add_environment"]),
        _moved("app.yaml", "deploy/production.yaml"),
        _ref_update("deploy/production.yaml"),
    ]
    assert not _exists(workspace, "app.yaml")
    assert load_yaml(workspace.read("base.yaml")) == {"timeout": 30}
    assert load_yaml(workspace.read("deploy/production.yaml")) == {
        "extends": "../base.yaml",
        "app": "myapp",
        "timeout": 30,
        "environment": "production",
    }


# ---------------------------------------------------------------------------
# Additional behavior
# ---------------------------------------------------------------------------


def test_destination_exists_on_disk_error(workspace):
    workspace.write_rules(
        {
            "r": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "services/$name/config.yaml",
                "new_path": "configs/${name}.yaml",
            }
        }
    )
    workspace.write("services/api/config.yaml", "a: 1\n")
    workspace.write("services/worker/config.yaml", "a: 2\n")
    workspace.write("configs/worker.yaml", "existing: true\n")
    r = workspace.migrate()
    assert r.returncode == 1
    assert "Error: destination already exists: configs/worker.yaml" in _output(r)
    # Atomic: no file moved, even the non-colliding one
    assert _exists(workspace, "services/api/config.yaml")
    assert _exists(workspace, "services/worker/config.yaml")
    assert not _exists(workspace, "configs/api.yaml")
    assert load_yaml(workspace.read("configs/worker.yaml")) == {"existing": True}


def test_content_rename_collision_error(workspace):
    workspace.write_rules(
        {
            "r": {
                "type": "content_rename",
                "scope": "file",
                "file_pattern": "*.yaml",
                "variables": {"svc": "service.name"},
                "new_path": "${svc}.yaml",
            }
        }
    )
    workspace.write("a.yaml", "service:\n  name: same\n")
    workspace.write("b.yaml", "service:\n  name: same\n")
    r = workspace.migrate()
    assert r.returncode == 1
    assert "Error: destination already exists: same.yaml" in _output(r)
    assert _exists(workspace, "a.yaml")
    assert _exists(workspace, "b.yaml")
    assert not _exists(workspace, "same.yaml")


def test_relocate_files_collision_with_existing(workspace):
    workspace.write_rules(
        {
            "r": {
                "type": "relocate_files",
                "scope": "file",
                "source_pattern": "old/*.json",
                "destination": "new/",
            }
        }
    )
    workspace.write("old/a.json", '{"a": 1}\n')
    workspace.write("new/a.json", '{"keep": 1}\n')
    r = workspace.migrate()
    assert r.returncode == 1
    assert "Error: destination already exists: new/a.json" in _output(r)
    assert _exists(workspace, "old/a.json")
    assert json.loads(workspace.read("new/a.json")) == {"keep": 1}


def test_invalid_glob_pattern_error(workspace):
    workspace.write_rules(
        {
            "rename_services": {
                "type": "content_rename",
                "scope": "file",
                "file_pattern": "*.{yaml",
                "variables": {"svc": "service.name"},
                "new_path": "${svc}.yaml",
            }
        }
    )
    workspace.write("config.yaml", "service:\n  name: api\n")
    r = workspace.migrate()
    assert r.returncode == 1
    assert "Error: invalid file pattern in rule 'rename_services': *.{yaml" in _output(r)
    assert _exists(workspace, "config.yaml")
    assert not _exists(workspace, "api.yaml")


def test_content_rename_skips_file_missing_variable(workspace):
    workspace.write_rules(
        {
            "r": {
                "type": "content_rename",
                "scope": "file",
                "file_pattern": "*.yaml",
                "variables": {"svc": "service.name", "env": "environment"},
                "new_path": "${svc}-${env}.yaml",
            }
        }
    )
    workspace.write("full.yaml", "service:\n  name: api\nenvironment: prod\n")
    workspace.write("partial.yaml", "service:\n  name: worker\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_moved("full.yaml", "api-prod.yaml")]
    assert _exists(workspace, "partial.yaml")
    assert _exists(workspace, "api-prod.yaml")
    assert not _exists(workspace, "full.yaml")


def test_content_rename_single_star_does_not_recurse(workspace):
    workspace.write_rules(
        {
            "r": {
                "type": "content_rename",
                "scope": "file",
                "file_pattern": "*.yaml",
                "variables": {"svc": "service.name"},
                "new_path": "${svc}.yaml",
            }
        }
    )
    workspace.write("top.yaml", "service:\n  name: alpha\n")
    workspace.write("sub/nested.yaml", "service:\n  name: beta\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_moved("top.yaml", "alpha.yaml")]
    assert _exists(workspace, "sub/nested.yaml")
    assert _exists(workspace, "alpha.yaml")


def test_content_rename_double_star_recursive_json(workspace):
    workspace.write_rules(
        {
            "r": {
                "type": "content_rename",
                "scope": "file",
                "file_pattern": "services/**/*.json",
                "variables": {"svc": "service.name"},
                "new_path": "${svc}.json",
            }
        }
    )
    workspace.write("services/a/x.json", json.dumps({"service": {"name": "one"}}))
    workspace.write("services/b/c/y.json", json.dumps({"service": {"name": "two"}}))
    workspace.write("other/z.json", json.dumps({"service": {"name": "three"}}))
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [
        _moved("services/a/x.json", "services/a/one.json"),
        _moved("services/b/c/y.json", "services/b/c/two.json"),
    ]
    assert json.loads(workspace.read("services/a/one.json")) == {"service": {"name": "one"}}
    assert json.loads(workspace.read("services/b/c/two.json")) == {"service": {"name": "two"}}
    assert _exists(workspace, "other/z.json")


def test_relocation_preserves_content_bytes_toml_and_json(workspace):
    workspace.write_rules(
        {
            "r": {
                "type": "relocate_files",
                "scope": "file",
                "source_pattern": "src/*",
                "destination": "dst/",
            }
        }
    )
    toml_text = '# a comment\ntitle = "x"\n\n[server]\nport = 80\n'
    json_text = '{\n    "b": 2,\n    "a": 1\n}\n'
    workspace.write("src/app.toml", toml_text)
    workspace.write("src/app.json", json_text)
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [
        _moved("src/app.json", "dst/app.json"),
        _moved("src/app.toml", "dst/app.toml"),
    ]
    assert workspace.read("dst/app.toml") == toml_text
    assert workspace.read("dst/app.json") == json_text
    assert load_toml(workspace.read("dst/app.toml"))["server"]["port"] == 80


def test_path_rename_non_matching_files_untouched(workspace):
    workspace.write_rules(
        {
            "r": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "services/$name/config.yaml",
                "new_path": "out/${name}.yaml",
            }
        }
    )
    workspace.write("services/api/config.yaml", "a: 1\n")
    workspace.write("services/api/other.yaml", "b: 1\n")
    workspace.write("services/api/deep/config.yaml", "c: 1\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_moved("services/api/config.yaml", "out/api.yaml")]
    assert _exists(workspace, "services/api/other.yaml")
    assert _exists(workspace, "services/api/deep/config.yaml")


def test_no_scope_rule_is_content_rule(workspace):
    workspace.write_rules({"r": {"type": "replace_value", "key": "a", "value": 2}})
    workspace.write("x.yaml", "a: 1\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_updated("x.yaml", ["r"])]
    assert load_yaml(workspace.read("x.yaml")) == {"a": 2}


def test_relocation_rules_ordered_by_name(workspace):
    workspace.write_rules(
        {
            "b_rule": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "a/x.yaml",
                "new_path": "moved/x.yaml",
            },
            "a_rule": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "z/y.yaml",
                "new_path": "moved/y.yaml",
            },
        }
    )
    workspace.write("a/x.yaml", "k: 1\n")
    workspace.write("z/y.yaml", "k: 2\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [
        _moved("z/y.yaml", "moved/y.yaml"),
        _moved("a/x.yaml", "moved/x.yaml"),
    ]


def test_content_events_before_relocation_events(workspace):
    workspace.write_rules(
        {
            "a_move": {
                "type": "relocate_files",
                "scope": "file",
                "source_pattern": "*.yaml",
                "destination": "out/",
            },
            "z_set": {"type": "replace_value", "key": "v", "value": 9},
        }
    )
    workspace.write("one.yaml", "v: 1\n")
    workspace.write("two.yaml", "v: 2\n")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [
        _updated("one.yaml", ["z_set"]),
        _updated("two.yaml", ["z_set"]),
        _moved("one.yaml", "out/one.yaml"),
        _moved("two.yaml", "out/two.yaml"),
    ]
    assert load_yaml(workspace.read("out/one.yaml")) == {"v": 9}
    assert load_yaml(workspace.read("out/two.yaml")) == {"v": 9}


def test_referencing_file_moves_to_subdirectory(workspace):
    workspace.write_rules(
        {
            "r": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "app.yaml",
                "new_path": "deploy/app.yaml",
            }
        }
    )
    workspace.write("base.yaml", "timeout: 30\n")
    workspace.write("app.yaml", "extends: base.yaml\napp: myapp\n")
    r = _migrate_inh(workspace, {"yaml": {"pattern": "extends"}})
    assert r.returncode == 0, r.stderr
    assert _relocation_tail(r.events) == [
        _moved("app.yaml", "deploy/app.yaml"),
        _ref_update("deploy/app.yaml"),
    ]
    app = load_yaml(workspace.read("deploy/app.yaml"))
    assert app["extends"] == "../base.yaml"
    assert app["app"] == "myapp"


def test_referenced_file_moves_reference_from_subdirectory(workspace):
    workspace.write_rules(
        {
            "r": {
                "type": "relocate_files",
                "scope": "file",
                "source_pattern": "base.json",
                "destination": "common/",
            }
        }
    )
    workspace.write("base.json", json.dumps({"timeout": 30}))
    workspace.write("svc/app.json", json.dumps({"extends": "../base.json", "name": "x"}))
    r = _migrate_inh(workspace, {"json": {"pattern": "extends"}})
    assert r.returncode == 0, r.stderr
    assert _relocation_tail(r.events) == [
        _moved("base.json", "common/base.json"),
        _ref_update("svc/app.json"),
    ]
    app = json.loads(workspace.read("svc/app.json"))
    assert app["extends"] == "../common/base.json"
    assert app["name"] == "x"


def test_no_reference_update_when_unaffected(workspace):
    workspace.write_rules(
        {
            "r": {
                "type": "relocate_files",
                "scope": "file",
                "source_pattern": "other.yaml",
                "destination": "misc/",
            }
        }
    )
    workspace.write("base.yaml", "timeout: 30\n")
    workspace.write("app.yaml", "extends: base.yaml\napp: myapp\n")
    workspace.write("other.yaml", "z: 1\n")
    r = _migrate_inh(workspace, {"yaml": {"pattern": "extends"}})
    assert r.returncode == 0, r.stderr
    assert _relocation_tail(r.events) == [_moved("other.yaml", "misc/other.yaml")]
    assert not any(e.get("reason") == "inheritance_reference_update" for e in r.events)
