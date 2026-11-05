"""Acceptance tests for checkpoint 4: file relocation rules (scope: "file")."""
import json

import pytest


def load_yaml(text):
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load(text)


def ev(file, rules):
    return {"event": "file_updated", "file": file, "rules_applied": rules}


def moved(src, dst):
    return {"event": "file_relocated", "from": src, "to": dst}


def ref_update(file):
    return {
        "event": "file_updated",
        "file": file,
        "rules_applied": [],
        "reason": "inheritance_reference_update",
    }


def write_inh(workspace, cfg=None):
    p = workspace.root / "inheritance.json"
    p.write_text(json.dumps(cfg or {"yaml": {"pattern": "extends"}}), encoding="utf-8")
    return p


def output(r):
    return r.stdout + r.stderr


def files(workspace):
    return sorted(
        p.relative_to(workspace.configs).as_posix()
        for p in workspace.configs.rglob("*")
        if p.is_file()
    )


# ============================================================ spec examples


def test_cp4_example1_path_rename(run, workspace):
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
    workspace.write_file("services/api/config.yaml", "port: 8080\n")
    workspace.write_file("services/worker/config.yaml", "port: 8081\n")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        moved("services/api/config.yaml", "configs/api.yaml"),
        moved("services/worker/config.yaml", "configs/worker.yaml"),
    ]
    assert files(workspace) == ["configs/api.yaml", "configs/worker.yaml"]
    assert load_yaml((workspace.configs / "configs/api.yaml").read_text()) == {"port": 8080}
    assert load_yaml((workspace.configs / "configs/worker.yaml").read_text()) == {"port": 8081}


def test_cp4_path_rename_braced_variable(run, workspace):
    workspace.write_rules(
        {
            "r": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "services/$name/config.yaml",
                "new_path": "out/${name}-cfg.yaml",
            }
        }
    )
    workspace.write_file("services/api/config.yaml", "port: 1\n")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [moved("services/api/config.yaml", "out/api-cfg.yaml")]
    assert files(workspace) == ["out/api-cfg.yaml"]


def test_cp4_example2_content_rename(run, workspace):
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
    workspace.write_file("services/api/config.yaml", "service:\n  name: api-gateway\n  port: 8080\n")
    workspace.write_file("services/worker/config.yaml", "service:\n  name: background-worker\n  port: 8081\n")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        moved("services/api/config.yaml", "services/api/api-gateway.yaml"),
        moved("services/worker/config.yaml", "services/worker/background-worker.yaml"),
    ]
    assert files(workspace) == [
        "services/api/api-gateway.yaml",
        "services/worker/background-worker.yaml",
    ]
    assert load_yaml((workspace.configs / "services/api/api-gateway.yaml").read_text()) == {
        "service": {"name": "api-gateway", "port": 8080}
    }


def test_cp4_example3_bulk_relocation(run, workspace):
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
        workspace.write_file(f"environments/{env}/app.yaml", f"app: {env}\n")
        workspace.write_file(f"environments/{env}/db.yaml", f"db: {env}\n")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        moved("environments/production/app.yaml", "configs/production/app.yaml"),
        moved("environments/production/db.yaml", "configs/production/db.yaml"),
        moved("environments/staging/app.yaml", "configs/staging/app.yaml"),
        moved("environments/staging/db.yaml", "configs/staging/db.yaml"),
    ]
    assert files(workspace) == [
        "configs/production/app.yaml",
        "configs/production/db.yaml",
        "configs/staging/app.yaml",
        "configs/staging/db.yaml",
    ]
    assert load_yaml((workspace.configs / "configs/staging/db.yaml").read_text()) == {"db": "staging"}


def test_cp4_example4_content_transform_then_relocation(run, workspace):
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
    workspace.write_file("temp/app.yaml", "app: myapp\nenvironment: development\n")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        ev("temp/app.yaml", ["set_production"]),
        moved("temp/app.yaml", "configs/app.yaml"),
    ]
    assert files(workspace) == ["configs/app.yaml"]
    assert load_yaml((workspace.configs / "configs/app.yaml").read_text()) == {
        "app": "myapp",
        "environment": "production",
    }


def test_cp4_example5_referenced_file_moves(run, workspace):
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
    inh = write_inh(workspace)
    workspace.write_file("base.yaml", "timeout: 30\nregion: us-west-2\n")
    app = workspace.write_file("app.yaml", "extends: base.yaml\napp: myapp\n")
    r = run(workspace.rules, workspace.configs, "--inheritance", inh)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        moved("base.yaml", "common/base.yaml"),
        ref_update("app.yaml"),
    ]
    assert files(workspace) == ["app.yaml", "common/base.yaml"]
    data = load_yaml(app.read_text())
    assert data["extends"] == "common/base.yaml"
    assert data["app"] == "myapp"
    assert load_yaml((workspace.configs / "common/base.yaml").read_text()) == {
        "timeout": 30,
        "region": "us-west-2",
    }


def test_cp4_example6_multi_variable_content_rename(run, workspace):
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
    workspace.write_file("config.yaml", "service:\n  name: api\nenvironment: staging\nport: 8080\n")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [moved("config.yaml", "api.staging.yaml")]
    assert files(workspace) == ["api.staging.yaml"]
    assert load_yaml((workspace.configs / "api.staging.yaml").read_text()) == {
        "service": {"name": "api"},
        "environment": "staging",
        "port": 8080,
    }


def test_cp4_example7_collision_between_sources_is_atomic(run, workspace):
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
            workspace.write_file(f"services/{svc}/deploy/{env}.yaml", f"svc: {svc}\n")
    before = files(workspace)
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert "Error: destination already exists: deployments/" in output(r)
    assert r.stdout.count("file_relocated") == 0
    # nothing was moved
    assert files(workspace) == before


def test_cp4_example8_content_variables_in_subdirectory(run, workspace):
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
    workspace.write_file("services/app.yaml", "service:\n  name: api\naws:\n  region: us-west-2\n")
    workspace.write_file("services/worker.yaml", "service:\n  name: worker\naws:\n  region: eu-west-1\n")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        moved("services/app.yaml", "services/us-west-2/api.yaml"),
        moved("services/worker.yaml", "services/eu-west-1/worker.yaml"),
    ]
    assert files(workspace) == ["services/eu-west-1/worker.yaml", "services/us-west-2/api.yaml"]


def test_cp4_example9_complex_multi_phase(run, workspace):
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
    inh = write_inh(workspace)
    workspace.write_file("base.yaml", "timeout: 30\n")
    workspace.write_file("app.yaml", "extends: base.yaml\napp: myapp\n")
    r = run(workspace.rules, workspace.configs, "--inheritance", inh)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        ev("app.yaml", ["add_environment"]),
        moved("app.yaml", "deploy/production.yaml"),
        ref_update("deploy/production.yaml"),
    ]
    assert files(workspace) == ["base.yaml", "deploy/production.yaml"]
    assert load_yaml((workspace.configs / "deploy/production.yaml").read_text()) == {
        "extends": "../base.yaml",
        "app": "myapp",
        "timeout": 30,
        "environment": "production",
    }


# ============================================================ errors


def test_destination_already_exists_on_disk(run, workspace):
    workspace.write_rules(
        {
            "r": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "services/$name/config.yaml",
                "new_path": "configs/$name.yaml",
            }
        }
    )
    workspace.write_file("services/api/config.yaml", "a: 1\n")
    workspace.write_file("services/worker/config.yaml", "a: 2\n")
    workspace.write_file("configs/api.yaml", "existing: true\n")
    before = files(workspace)
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert "Error: destination already exists: configs/api.yaml" in output(r)
    assert files(workspace) == before
    assert load_yaml((workspace.configs / "configs/api.yaml").read_text()) == {"existing": True}


def test_relocate_files_destination_exists(run, workspace):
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
    workspace.write_file("old/a.json", '{"a": 1}')
    workspace.write_file("old/b.json", '{"b": 1}')
    workspace.write_file("new/b.json", '{"keep": 1}')
    before = files(workspace)
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert "Error: destination already exists: new/b.json" in output(r)
    assert files(workspace) == before


def test_content_rename_destination_collision(run, workspace):
    workspace.write_rules(
        {
            "r": {
                "type": "content_rename",
                "scope": "file",
                "file_pattern": "*.json",
                "variables": {"n": "name"},
                "new_path": "${n}.json",
            }
        }
    )
    workspace.write_file("a.json", '{"name": "same"}')
    workspace.write_file("b.json", '{"name": "same"}')
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert "Error: destination already exists: same.json" in output(r)
    assert files(workspace) == ["a.json", "b.json"]


def test_invalid_glob_pattern(run, workspace):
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
    workspace.write_file("config.yaml", "service:\n  name: api\n")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 1
    assert "Error: invalid file pattern in rule 'rename_services': *.{yaml" in output(r)
    assert files(workspace) == ["config.yaml"]


# ============================================================ behaviors


def test_content_rename_skips_file_missing_variable(run, workspace):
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
    workspace.write_file("a.yaml", "service:\n  name: api\nenvironment: prod\n")
    workspace.write_file("b.yaml", "service:\n  name: worker\n")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [moved("a.yaml", "api-prod.yaml")]
    assert files(workspace) == ["api-prod.yaml", "b.yaml"]


def test_content_rename_single_star_does_not_recurse(run, workspace):
    workspace.write_rules(
        {
            "r": {
                "type": "content_rename",
                "scope": "file",
                "file_pattern": "*.json",
                "variables": {"n": "name"},
                "new_path": "${n}.json",
            }
        }
    )
    workspace.write_file("top.json", '{"name": "x"}')
    workspace.write_file("sub/inner.json", '{"name": "y"}')
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [moved("top.json", "x.json")]
    assert files(workspace) == ["sub/inner.json", "x.json"]


def test_content_rename_double_star_recursive(run, workspace):
    workspace.write_rules(
        {
            "r": {
                "type": "content_rename",
                "scope": "file",
                "file_pattern": "services/**/*.json",
                "variables": {"n": "name"},
                "new_path": "${n}.json",
            }
        }
    )
    workspace.write_file("services/a/one.json", '{"name": "alpha"}')
    workspace.write_file("services/a/b/c/two.json", '{"name": "beta"}')
    workspace.write_file("other/three.json", '{"name": "gamma"}')
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert sorted(r.events, key=lambda e: e["from"]) == [
        moved("services/a/b/c/two.json", "services/a/b/c/beta.json"),
        moved("services/a/one.json", "services/a/alpha.json"),
    ]
    assert files(workspace) == [
        "other/three.json",
        "services/a/alpha.json",
        "services/a/b/c/beta.json",
    ]


def test_content_rename_non_string_and_nested_values(run, workspace):
    workspace.write_rules(
        {
            "r": {
                "type": "content_rename",
                "scope": "file",
                "file_pattern": "*.json",
                "variables": {"svc": "service.name", "port": "service.port"},
                "new_path": "${svc}-${port}.json",
            }
        }
    )
    workspace.write_file("c.json", json.dumps({"service": {"name": "api", "port": 8080}}))
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [moved("c.json", "api-8080.json")]
    assert json.loads((workspace.configs / "api-8080.json").read_text()) == {
        "service": {"name": "api", "port": 8080}
    }


def test_path_rename_preserves_content_exactly(run, workspace):
    workspace.write_rules(
        {
            "r": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "a/$f.json",
                "new_path": "b/c/${f}.json",
            }
        }
    )
    text = '{\n    "z": 1,\n  "a": [1,2,3]\n}\n'
    workspace.write_file("a/x.json", text)
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [moved("a/x.json", "b/c/x.json")]
    assert (workspace.configs / "b/c/x.json").read_text() == text
    assert not (workspace.configs / "a/x.json").exists()


def test_path_rename_non_matching_files_untouched(run, workspace):
    workspace.write_rules(
        {
            "r": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "services/$name/config.yaml",
                "new_path": "configs/$name.yaml",
            }
        }
    )
    workspace.write_file("services/api/config.yaml", "a: 1\n")
    workspace.write_file("services/api/other.yaml", "a: 2\n")
    workspace.write_file("services/api/deep/config.yaml", "a: 3\n")
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [moved("services/api/config.yaml", "configs/api.yaml")]
    assert files(workspace) == [
        "configs/api.yaml",
        "services/api/deep/config.yaml",
        "services/api/other.yaml",
    ]


def test_relocate_files_preserves_filenames_and_formats(run, workspace):
    workspace.write_rules(
        {
            "r": {
                "type": "relocate_files",
                "scope": "file",
                "source_pattern": "legacy/*",
                "destination": "modern/",
            }
        }
    )
    workspace.write_file("legacy/a.json", '{"a": 1}')
    workspace.write_file("legacy/b.toml", 'b = 2\n')
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        moved("legacy/a.json", "modern/a.json"),
        moved("legacy/b.toml", "modern/b.toml"),
    ]
    assert (workspace.configs / "modern/a.json").read_text() == '{"a": 1}'
    assert (workspace.configs / "modern/b.toml").read_text() == "b = 2\n"


def test_relocation_only_no_content_events(run, workspace):
    workspace.write_rules(
        {
            "r": {
                "type": "relocate_files",
                "scope": "file",
                "source_pattern": "x.json",
                "destination": "d/",
            }
        }
    )
    workspace.write_file("x.json", '{"a": 1}')
    workspace.write_file("y.json", '{"a": 2}')
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [moved("x.json", "d/x.json")]


def test_file_rules_applied_in_lexicographic_order(run, workspace):
    workspace.write_rules(
        {
            "b_second": {
                "type": "relocate_files",
                "scope": "file",
                "source_pattern": "stage/*.json",
                "destination": "final/",
            },
            "a_first": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "$f.json",
                "new_path": "stage/${f}.json",
            },
        }
    )
    workspace.write_file("x.json", '{"a": 1}')
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        moved("x.json", "stage/x.json"),
        moved("stage/x.json", "final/x.json"),
    ]
    assert files(workspace) == ["final/x.json"]


def test_content_events_before_relocation_events_multiple_files(run, workspace):
    workspace.write_rules(
        {
            "z_set": {"type": "replace_value", "key": "env", "value": "prod"},
            "a_move": {
                "type": "relocate_files",
                "scope": "file",
                "source_pattern": "*.json",
                "destination": "out/",
            },
        }
    )
    workspace.write_file("a.json", '{"env": "dev"}')
    workspace.write_file("b.json", '{"env": "dev"}')
    r = run(workspace.rules, workspace.configs)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        ev("a.json", ["z_set"]),
        ev("b.json", ["z_set"]),
        moved("a.json", "out/a.json"),
        moved("b.json", "out/b.json"),
    ]
    assert json.loads((workspace.configs / "out/a.json").read_text()) == {"env": "prod"}


def test_referencing_file_moves_updates_relative_path(run, workspace):
    workspace.write_rules(
        {
            "r": {
                "type": "relocate_files",
                "scope": "file",
                "source_pattern": "app.yaml",
                "destination": "deploy/",
            }
        }
    )
    inh = write_inh(workspace)
    workspace.write_file("base.yaml", "timeout: 30\n")
    workspace.write_file("app.yaml", "extends: base.yaml\napp: myapp\n")
    r = run(workspace.rules, workspace.configs, "--inheritance", inh)
    assert r.returncode == 0, r.stderr
    assert moved("app.yaml", "deploy/app.yaml") in r.events
    assert r.events[-1] == ref_update("deploy/app.yaml")
    data = load_yaml((workspace.configs / "deploy/app.yaml").read_text())
    assert data["extends"] == "../base.yaml"
    assert data["app"] == "myapp"


def test_both_referencing_and_referenced_move(run, workspace):
    workspace.write_rules(
        {
            "a_base": {
                "type": "relocate_files",
                "scope": "file",
                "source_pattern": "base.yaml",
                "destination": "common/",
            },
            "b_app": {
                "type": "relocate_files",
                "scope": "file",
                "source_pattern": "app.yaml",
                "destination": "deploy/",
            },
        }
    )
    inh = write_inh(workspace)
    workspace.write_file("base.yaml", "timeout: 30\n")
    workspace.write_file("app.yaml", "extends: base.yaml\napp: myapp\n")
    r = run(workspace.rules, workspace.configs, "--inheritance", inh)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        moved("base.yaml", "common/base.yaml"),
        moved("app.yaml", "deploy/app.yaml"),
        ref_update("deploy/app.yaml"),
    ]
    data = load_yaml((workspace.configs / "deploy/app.yaml").read_text())
    assert data["extends"] == "../common/base.yaml"


def test_move_within_same_directory_needs_no_reference_update(run, workspace):
    workspace.write_rules(
        {
            "r": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "app.yaml",
                "new_path": "application.yaml",
            }
        }
    )
    inh = write_inh(workspace)
    workspace.write_file("base.yaml", "timeout: 30\n")
    workspace.write_file("app.yaml", "extends: base.yaml\napp: myapp\n")
    r = run(workspace.rules, workspace.configs, "--inheritance", inh)
    assert r.returncode == 0, r.stderr
    assert moved("app.yaml", "application.yaml") in r.events
    assert not any(e.get("reason") == "inheritance_reference_update" for e in r.events)
    data = load_yaml((workspace.configs / "application.yaml").read_text())
    assert data.get("extends", "base.yaml") == "base.yaml"
