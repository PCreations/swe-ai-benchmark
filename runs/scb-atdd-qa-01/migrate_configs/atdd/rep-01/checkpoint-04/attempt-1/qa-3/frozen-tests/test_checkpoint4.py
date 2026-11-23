"""Acceptance tests for checkpoint 4: file relocation rules (scope: "file")."""
import json

from conftest import load_yaml, run_migrate, write_rules, write_tree


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_inheritance(path, cfg):
    path.write_text(json.dumps(cfg), encoding="utf-8")
    return path


def relocated(src, dst):
    return {"event": "file_relocated", "from": src, "to": dst}


def updated(file, rules):
    return {"event": "file_updated", "file": file, "rules_applied": rules}


def ref_update(file):
    return {"event": "file_updated", "file": file, "rules_applied": [],
            "reason": "inheritance_reference_update"}


def all_files(base):
    return sorted(p.relative_to(base).as_posix() for p in base.rglob("*") if p.is_file())


# ================================================================ path_rename


def test_example1_path_rename(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "flatten_service_configs": {
            "type": "path_rename", "scope": "file",
            "path_pattern": "services/$name/config.yaml",
            "new_path": "configs/$name.yaml",
        }
    })
    api = "service: api\nport: 8080\n"
    worker = "service: worker\nport: 8081\n"
    write_tree(configs, {"services/api/config.yaml": api,
                         "services/worker/config.yaml": worker})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.events == [
        relocated("services/api/config.yaml", "configs/api.yaml"),
        relocated("services/worker/config.yaml", "configs/worker.yaml"),
    ]
    assert all_files(configs) == ["configs/api.yaml", "configs/worker.yaml"]
    # content preserved verbatim
    assert (configs / "configs/api.yaml").read_text(encoding="utf-8") == api
    assert (configs / "configs/worker.yaml").read_text(encoding="utf-8") == worker


def test_path_rename_braced_variable_and_non_matching_untouched(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "move_json": {
            "type": "path_rename", "scope": "file",
            "path_pattern": "apps/$app/settings.json",
            "new_path": "out/${app}/main.json",
        }
    })
    body = json.dumps({"name": "x", "nested": {"a": 1}}, indent=4) + "\n"
    write_tree(configs, {
        "apps/web/settings.json": body,
        "apps/web/other.json": json.dumps({"k": 1}),
        "root.json": json.dumps({"k": 2}),
    })

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.events == [relocated("apps/web/settings.json", "out/web/main.json")]
    assert (configs / "out/web/main.json").read_text(encoding="utf-8") == body
    assert not (configs / "apps/web/settings.json").exists()
    assert read_json(configs / "apps/web/other.json") == {"k": 1}
    assert read_json(configs / "root.json") == {"k": 2}


def test_example7_wildcard_collision_is_atomic(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "flatten_structure": {
            "type": "path_rename", "scope": "file",
            "path_pattern": "services/*/deploy/$env.yaml",
            "new_path": "deployments/${env}.yaml",
        }
    })
    files = {
        "services/api/deploy/staging.yaml": "a: 1\n",
        "services/api/deploy/production.yaml": "a: 2\n",
        "services/worker/deploy/staging.yaml": "a: 3\n",
        "services/worker/deploy/production.yaml": "a: 4\n",
    }
    write_tree(configs, files)
    before = all_files(configs)

    r = run_migrate(rules, configs)

    assert r.returncode == 1
    out = r.stderr + r.stdout
    assert ("Error: destination already exists: deployments/staging.yaml" in out
            or "Error: destination already exists: deployments/production.yaml" in out)
    # nothing moved
    assert all_files(configs) == before
    assert not (configs / "deployments").exists()
    assert "file_relocated" not in r.stdout


def test_path_rename_collision_with_existing_file(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "flatten": {
            "type": "path_rename", "scope": "file",
            "path_pattern": "services/$name/config.yaml",
            "new_path": "configs/${name}.yaml",
        }
    })
    write_tree(configs, {
        "services/api/config.yaml": "a: 1\n",
        "services/web/config.yaml": "a: 2\n",
        "configs/web.yaml": "existing: true\n",
    })
    before = all_files(configs)

    r = run_migrate(rules, configs)

    assert r.returncode == 1
    assert "Error: destination already exists: configs/web.yaml" in r.stderr + r.stdout
    assert all_files(configs) == before
    assert load_yaml(configs / "configs/web.yaml") == {"existing": True}


# ================================================================ content_rename


def test_example2_content_rename(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "name_by_service": {
            "type": "content_rename", "scope": "file",
            "file_pattern": "services/*/config.yaml",
            "variables": {"svc": "service.name"},
            "new_path": "${svc}.yaml",
        }
    })
    write_tree(configs, {
        "services/api/config.yaml": "service:\n  name: api-gateway\n  port: 8080\n",
        "services/worker/config.yaml": "service:\n  name: background-worker\n  port: 8081\n",
    })

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.events == [
        relocated("services/api/config.yaml", "services/api/api-gateway.yaml"),
        relocated("services/worker/config.yaml", "services/worker/background-worker.yaml"),
    ]
    assert all_files(configs) == ["services/api/api-gateway.yaml",
                                  "services/worker/background-worker.yaml"]
    assert load_yaml(configs / "services/api/api-gateway.yaml") == {
        "service": {"name": "api-gateway", "port": 8080}}


def test_example6_multi_variable_content_rename(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "descriptive_names": {
            "type": "content_rename", "scope": "file",
            "file_pattern": "*.yaml",
            "variables": {"svc": "service.name", "env": "environment"},
            "new_path": "${svc}.${env}.yaml",
        }
    })
    write_tree(configs, {
        "config.yaml": "service:\n  name: api\nenvironment: staging\nport: 8080\n"})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.events == [relocated("config.yaml", "api.staging.yaml")]
    assert all_files(configs) == ["api.staging.yaml"]
    assert load_yaml(configs / "api.staging.yaml") == {
        "service": {"name": "api"}, "environment": "staging", "port": 8080}


def test_example8_content_rename_into_subdirectories(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "organize_by_region": {
            "type": "content_rename", "scope": "file",
            "file_pattern": "services/*.yaml",
            "variables": {"region": "aws.region", "name": "service.name"},
            "new_path": "${region}/${name}.yaml",
        }
    })
    write_tree(configs, {
        "services/app.yaml": "service:\n  name: api\naws:\n  region: us-west-2\n",
        "services/worker.yaml": "service:\n  name: worker\naws:\n  region: eu-west-1\n",
    })

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.events == [
        relocated("services/app.yaml", "services/us-west-2/api.yaml"),
        relocated("services/worker.yaml", "services/eu-west-1/worker.yaml"),
    ]
    assert all_files(configs) == ["services/eu-west-1/worker.yaml",
                                  "services/us-west-2/api.yaml"]


def test_content_rename_skips_file_with_missing_variable(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "by_name": {
            "type": "content_rename", "scope": "file",
            "file_pattern": "*.json",
            "variables": {"svc": "service.name"},
            "new_path": "${svc}.json",
        }
    })
    write_tree(configs, {
        "a.json": json.dumps({"service": {"name": "alpha"}}),
        "b.json": json.dumps({"service": {"port": 1}}),
    })

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.events == [relocated("a.json", "alpha.json")]
    assert all_files(configs) == ["alpha.json", "b.json"]
    assert read_json(configs / "b.json") == {"service": {"port": 1}}


def test_content_rename_single_star_does_not_recurse(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "by_name": {
            "type": "content_rename", "scope": "file",
            "file_pattern": "*.yaml",
            "variables": {"n": "name"},
            "new_path": "${n}.yaml",
        }
    })
    write_tree(configs, {
        "top.yaml": "name: first\n",
        "sub/deep.yaml": "name: second\n",
    })

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.events == [relocated("top.yaml", "first.yaml")]
    assert all_files(configs) == ["first.yaml", "sub/deep.yaml"]


def test_content_rename_double_star_recursive(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "by_name": {
            "type": "content_rename", "scope": "file",
            "file_pattern": "services/**/*.json",
            "variables": {"n": "name"},
            "new_path": "${n}.json",
        }
    })
    write_tree(configs, {
        "services/a/b/x.json": json.dumps({"name": "deep"}),
        "services/c/y.json": json.dumps({"name": "mid"}),
        "other/z.json": json.dumps({"name": "outside"}),
    })

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.events == [
        relocated("services/a/b/x.json", "services/a/b/deep.json"),
        relocated("services/c/y.json", "services/c/mid.json"),
    ]
    assert all_files(configs) == ["other/z.json", "services/a/b/deep.json",
                                  "services/c/mid.json"]


def test_content_rename_collision_with_existing_file(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "by_name": {
            "type": "content_rename", "scope": "file",
            "file_pattern": "*.json",
            "variables": {"n": "name"},
            "new_path": "${n}.json",
        }
    })
    write_tree(configs, {
        "a.json": json.dumps({"name": "taken"}),
        "taken.json": json.dumps({"other": 1}),
    })

    r = run_migrate(rules, configs)

    assert r.returncode == 1
    assert "Error: destination already exists: taken.json" in r.stderr + r.stdout
    assert read_json(configs / "a.json") == {"name": "taken"}
    assert read_json(configs / "taken.json") == {"other": 1}


def test_invalid_glob_pattern_error(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "rename_services": {
            "type": "content_rename", "scope": "file",
            "file_pattern": "*.{yaml",
            "variables": {"n": "name"},
            "new_path": "${n}.yaml",
        }
    })
    write_tree(configs, {"a.yaml": "name: x\n"})

    r = run_migrate(rules, configs)

    assert r.returncode == 1
    assert ("Error: invalid file pattern in rule 'rename_services': *.{yaml"
            in r.stderr + r.stdout)
    assert all_files(configs) == ["a.yaml"]


# ================================================================ relocate_files


def test_example3_bulk_relocation(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "consolidate_envs": {
            "type": "relocate_files", "scope": "file",
            "source_pattern": "environments/$env/*.yaml",
            "destination": "configs/${env}/",
        }
    })
    write_tree(configs, {
        "environments/staging/app.yaml": "app: s\n",
        "environments/staging/db.yaml": "db: s\n",
        "environments/production/app.yaml": "app: p\n",
        "environments/production/db.yaml": "db: p\n",
    })

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.events == [
        relocated("environments/production/app.yaml", "configs/production/app.yaml"),
        relocated("environments/production/db.yaml", "configs/production/db.yaml"),
        relocated("environments/staging/app.yaml", "configs/staging/app.yaml"),
        relocated("environments/staging/db.yaml", "configs/staging/db.yaml"),
    ]
    assert all_files(configs) == ["configs/production/app.yaml", "configs/production/db.yaml",
                                  "configs/staging/app.yaml", "configs/staging/db.yaml"]
    assert load_yaml(configs / "configs/staging/db.yaml") == {"db": "s"}


def test_relocate_files_collision_is_atomic(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "merge_envs": {
            "type": "relocate_files", "scope": "file",
            "source_pattern": "environments/*/*.yaml",
            "destination": "all/",
        }
    })
    write_tree(configs, {
        "environments/a/one.yaml": "x: 1\n",
        "environments/a/two.yaml": "x: 2\n",
        "environments/b/two.yaml": "x: 3\n",
    })
    before = all_files(configs)

    r = run_migrate(rules, configs)

    assert r.returncode == 1
    assert "Error: destination already exists: all/two.yaml" in r.stderr + r.stdout
    assert all_files(configs) == before


# ================================================================ ordering / phases


def test_example4_content_transform_then_relocation(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "set_production": {"type": "replace_value", "key": "environment",
                           "value": "production"},
        "rename_configs": {
            "type": "path_rename", "scope": "file",
            "path_pattern": "temp/*.yaml",
            "new_path": "configs/*.yaml",
        },
    })
    write_tree(configs, {"temp/app.yaml": "app: myapp\nenvironment: development\n"})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.events == [
        updated("temp/app.yaml", ["set_production"]),
        relocated("temp/app.yaml", "configs/app.yaml"),
    ]
    assert all_files(configs) == ["configs/app.yaml"]
    assert load_yaml(configs / "configs/app.yaml") == {"app": "myapp",
                                                       "environment": "production"}


def test_content_rename_uses_transformed_content(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "a_set_env": {"type": "replace_value", "key": "environment", "value": "prod"},
        "z_rename": {
            "type": "content_rename", "scope": "file",
            "file_pattern": "*.json",
            "variables": {"env": "environment"},
            "new_path": "${env}.json",
        },
    })
    write_tree(configs, {"app.json": json.dumps({"environment": "dev", "x": 1})})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.events == [updated("app.json", ["a_set_env"]), relocated("app.json", "prod.json")]
    assert all_files(configs) == ["prod.json"]
    assert read_json(configs / "prod.json") == {"environment": "prod", "x": 1}


def test_relocation_rules_not_listed_in_rules_applied(workspace):
    tmp, configs = workspace
    # a relocation rule named before the content rule must not affect content phase
    rules = write_rules(tmp / "rules.json", {
        "a_move": {
            "type": "relocate_files", "scope": "file",
            "source_pattern": "*.json",
            "destination": "moved/",
        },
        "b_set": {"type": "replace_value", "key": "k", "value": 2},
    })
    write_tree(configs, {"one.json": json.dumps({"k": 1}),
                         "two.json": json.dumps({"other": 1})})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.events == [
        updated("one.json", ["b_set"]),
        relocated("one.json", "moved/one.json"),
        relocated("two.json", "moved/two.json"),
    ]
    assert read_json(configs / "moved/one.json") == {"k": 2}
    assert read_json(configs / "moved/two.json") == {"other": 1}


def test_relocation_rules_applied_in_rule_name_order(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "b_second": {
            "type": "path_rename", "scope": "file",
            "path_pattern": "a.yaml", "new_path": "out/a.yaml",
        },
        "a_first": {
            "type": "path_rename", "scope": "file",
            "path_pattern": "z.yaml", "new_path": "out/z.yaml",
        },
    })
    write_tree(configs, {"a.yaml": "v: a\n", "z.yaml": "v: z\n"})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.events == [relocated("z.yaml", "out/z.yaml"), relocated("a.yaml", "out/a.yaml")]
    assert all_files(configs) == ["out/a.yaml", "out/z.yaml"]


# ================================================================ inheritance references


def test_example5_referenced_file_moves(workspace):
    tmp, configs = workspace
    inh = write_inheritance(tmp / "inheritance.json", {"yaml": {"pattern": "extends"}})
    rules = write_rules(tmp / "rules.json", {
        "move_base_configs": {
            "type": "relocate_files", "scope": "file",
            "source_pattern": "base.yaml",
            "destination": "common/",
        }
    })
    write_tree(configs, {
        "base.yaml": "timeout: 30\nregion: us-west-2\n",
        "app.yaml": "extends: base.yaml\napp: myapp\n",
    })

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert all_files(configs) == ["app.yaml", "common/base.yaml"]
    assert load_yaml(configs / "common/base.yaml") == {"timeout": 30, "region": "us-west-2"}
    app = load_yaml(configs / "app.yaml")
    assert app["app"] == "myapp"
    events = r.events
    assert relocated("base.yaml", "common/base.yaml") in events
    if "extends" in app:
        # the reference must follow the moved parent
        assert app["extends"] == "common/base.yaml"
        assert events[-2:] == [relocated("base.yaml", "common/base.yaml"),
                               ref_update("app.yaml")]


def test_example9_referencing_file_moves(workspace):
    tmp, configs = workspace
    inh = write_inheritance(tmp / "inheritance.json", {"yaml": {"pattern": "extends"}})
    rules = write_rules(tmp / "rules.json", {
        "move_to_deploy": {
            "type": "content_rename", "scope": "file",
            "file_pattern": "*.yaml",
            "variables": {"env": "environment"},
            "new_path": "deploy/${env}.yaml",
        }
    })
    write_tree(configs, {
        "base.yaml": "timeout: 30\n",
        "app.yaml": "extends: base.yaml\napp: myapp\nenvironment: production\n",
    })

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert all_files(configs) == ["base.yaml", "deploy/production.yaml"]
    moved = load_yaml(configs / "deploy/production.yaml")
    assert moved["app"] == "myapp"
    assert moved["environment"] == "production"
    # No content rule applies, so (as in Example 5) the file is not rewritten
    # with the merged parent data; only its reference is updated.
    assert "timeout" not in moved
    events = r.events
    assert relocated("app.yaml", "deploy/production.yaml") in events
    if "extends" in moved:
        assert moved["extends"] == "../base.yaml"
        assert events[-2:] == [relocated("app.yaml", "deploy/production.yaml"),
                               ref_update("deploy/production.yaml")]


def test_example9_full_multi_phase(workspace):
    tmp, configs = workspace
    inh = write_inheritance(tmp / "inheritance.json", {"yaml": {"pattern": "extends"}})
    rules = write_rules(tmp / "rules.json", {
        "add_environment": {"type": "merge_data", "data": {"environment": "production"}},
        "move_to_deploy": {
            "type": "content_rename", "scope": "file",
            "file_pattern": "*.yaml",
            "variables": {"env": "environment"},
            "new_path": "deploy/${env}.yaml",
        },
    })
    write_tree(configs, {
        "base.yaml": "timeout: 30\n",
        "app.yaml": "extends: base.yaml\napp: myapp\n",
    })

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert r.events == [
        updated("app.yaml", ["add_environment"]),
        relocated("app.yaml", "deploy/production.yaml"),
        ref_update("deploy/production.yaml"),
    ]
    assert all_files(configs) == ["base.yaml", "deploy/production.yaml"]
    assert load_yaml(configs / "deploy/production.yaml") == {
        "extends": "../base.yaml", "app": "myapp", "timeout": 30, "environment": "production"}
    assert load_yaml(configs / "base.yaml") == {"timeout": 30}


def test_example5_without_inheritance_flag_exact(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "move_base_configs": {
            "type": "relocate_files", "scope": "file",
            "source_pattern": "base.yaml",
            "destination": "common/",
        }
    })
    write_tree(configs, {
        "base.yaml": "timeout: 30\nregion: us-west-2\n",
        "app.yaml": "extends: base.yaml\napp: myapp\n",
    })

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.events == [relocated("base.yaml", "common/base.yaml"), ref_update("app.yaml")]
    assert load_yaml(configs / "app.yaml") == {"extends": "common/base.yaml", "app": "myapp"}
