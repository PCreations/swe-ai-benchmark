"""Acceptance tests for checkpoint 4: file relocation rules (scope: "file")."""
import json
import subprocess
import sys

import pytest

from conftest import MIGRATE, ROOT, Result, load_yaml


def read(p):
    return p.read_text(encoding="utf-8")


def jdump(obj):
    return json.dumps(obj, indent=2) + "\n"


def run_mig(rules, target, inheritance=None):
    args = [sys.executable, str(MIGRATE), str(rules), str(target)]
    if inheritance is not None:
        args += ["--inheritance", str(inheritance)]
    proc = subprocess.run(args, capture_output=True, text=True, cwd=ROOT, timeout=60)
    return Result(proc)


@pytest.fixture
def env(tmp_path):
    def _env(rules, configs, inheritance=None):
        rules_path = tmp_path / "rules.json"
        rules_path.write_text(json.dumps(rules), encoding="utf-8")
        cdir = tmp_path / "configs"
        cdir.mkdir()
        for rel, content in configs.items():
            p = cdir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
        inh = None
        if inheritance is not None:
            inh = tmp_path / "inheritance.json"
            inh.write_text(json.dumps(inheritance), encoding="utf-8")
        return rules_path, cdir, inh

    return _env


def all_files(root):
    return sorted(
        p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()
    )


def reloc(src, dst):
    return {"event": "file_relocated", "from": src, "to": dst}


INH_UPDATE = {"rules_applied": [], "reason": "inheritance_reference_update"}


def inh_event(f):
    return {"event": "file_updated", "file": f, **INH_UPDATE}


YAML_INH = {"yaml": {"pattern": "extends"}}


# ============================================================ path_rename


def test_example1_path_rename(env):
    rules = {
        "flatten_service_configs": {
            "type": "path_rename",
            "scope": "file",
            "path_pattern": "services/$name/config.yaml",
            "new_path": "configs/$name.yaml",
        }
    }
    api = "service:\n  name: api\n  port: 8080\n"
    worker = "service:\n  name: worker\n  port: 8081\n"
    r, c, _ = env(rules, {"services/api/config.yaml": api, "services/worker/config.yaml": worker})
    res = run_mig(r, c)
    assert res.returncode == 0, res.stderr
    assert res.events == [
        reloc("services/api/config.yaml", "configs/api.yaml"),
        reloc("services/worker/config.yaml", "configs/worker.yaml"),
    ]
    assert all_files(c) == ["configs/api.yaml", "configs/worker.yaml"]
    # content preserved
    assert read(c / "configs/api.yaml") == api
    assert read(c / "configs/worker.yaml") == worker


def test_path_rename_braced_variable(env):
    rules = {
        "mv": {
            "type": "path_rename",
            "scope": "file",
            "path_pattern": "services/$name/config.json",
            "new_path": "out/${name}/settings.json",
        }
    }
    data = jdump({"a": 1})
    r, c, _ = env(rules, {"services/api/config.json": data, "other.json": jdump({"b": 2})})
    res = run_mig(r, c)
    assert res.returncode == 0, res.stderr
    assert res.events == [reloc("services/api/config.json", "out/api/settings.json")]
    assert all_files(c) == ["other.json", "out/api/settings.json"]
    assert json.loads(read(c / "out/api/settings.json")) == {"a": 1}


def test_path_rename_no_match_no_output(env):
    rules = {
        "mv": {
            "type": "path_rename",
            "scope": "file",
            "path_pattern": "services/$name/config.yaml",
            "new_path": "configs/${name}.yaml",
        }
    }
    r, c, _ = env(rules, {"services/api/other.yaml": "a: 1\n", "config.yaml": "a: 2\n"})
    res = run_mig(r, c)
    assert res.returncode == 0, res.stderr
    assert res.events == []
    assert all_files(c) == ["config.yaml", "services/api/other.yaml"]


def test_example7_wildcard_collision_is_atomic(env):
    rules = {
        "flatten_structure": {
            "type": "path_rename",
            "scope": "file",
            "path_pattern": "services/*/deploy/$env.yaml",
            "new_path": "deployments/${env}.yaml",
        }
    }
    files = {
        "services/api/deploy/staging.yaml": "a: 1\n",
        "services/api/deploy/production.yaml": "a: 2\n",
        "services/worker/deploy/staging.yaml": "a: 3\n",
        "services/worker/deploy/production.yaml": "a: 4\n",
    }
    r, c, _ = env(rules, files)
    res = run_mig(r, c)
    assert res.returncode == 1
    assert "Error: destination already exists: deployments/" in res.stderr
    assert res.stdout.strip() == ""
    # nothing moved
    assert all_files(c) == sorted(files)
    for rel, content in files.items():
        assert read(c / rel) == content


def test_wildcard_path_rename_without_collision(env):
    rules = {
        "flatten": {
            "type": "path_rename",
            "scope": "file",
            "path_pattern": "services/*/deploy/$env.yaml",
            "new_path": "deployments/${env}.yaml",
        }
    }
    r, c, _ = env(rules, {"services/api/deploy/staging.yaml": "a: 1\n"})
    res = run_mig(r, c)
    assert res.returncode == 0, res.stderr
    assert res.events == [reloc("services/api/deploy/staging.yaml", "deployments/staging.yaml")]
    assert all_files(c) == ["deployments/staging.yaml"]


def test_destination_exists_on_disk(env):
    rules = {
        "mv": {
            "type": "path_rename",
            "scope": "file",
            "path_pattern": "services/$name/config.yaml",
            "new_path": "configs/${name}.yaml",
        }
    }
    files = {
        "services/api/config.yaml": "a: 1\n",
        "services/worker/config.yaml": "a: 2\n",
        "configs/api.yaml": "existing: true\n",
    }
    r, c, _ = env(rules, files)
    res = run_mig(r, c)
    assert res.returncode == 1
    assert "Error: destination already exists: configs/api.yaml" in res.stderr
    assert res.stdout.strip() == ""
    assert all_files(c) == sorted(files)
    assert read(c / "configs/api.yaml") == "existing: true\n"


def test_example4_content_transform_then_relocation(env):
    rules = {
        "set_production": {"type": "replace_value", "key": "environment", "value": "production"},
        "rename_configs": {
            "type": "path_rename",
            "scope": "file",
            "path_pattern": "temp/*.yaml",
            "new_path": "configs/*.yaml",
        },
    }
    r, c, _ = env(rules, {"temp/app.yaml": "app: myapp\nenvironment: development\n"})
    res = run_mig(r, c)
    assert res.returncode == 0, res.stderr
    assert res.events == [
        {"event": "file_updated", "file": "temp/app.yaml", "rules_applied": ["set_production"]},
        reloc("temp/app.yaml", "configs/app.yaml"),
    ]
    assert all_files(c) == ["configs/app.yaml"]
    assert load_yaml(read(c / "configs/app.yaml")) == {"app": "myapp", "environment": "production"}


def test_file_scope_rule_does_not_appear_in_rules_applied(env):
    rules = {
        "a_move": {
            "type": "path_rename",
            "scope": "file",
            "path_pattern": "$name.json",
            "new_path": "moved/${name}.json",
        },
        "b_set": {"type": "replace_value", "key": "x", "value": 2},
    }
    r, c, _ = env(rules, {"one.json": jdump({"x": 1})})
    res = run_mig(r, c)
    assert res.returncode == 0, res.stderr
    assert res.events == [
        {"event": "file_updated", "file": "one.json", "rules_applied": ["b_set"]},
        reloc("one.json", "moved/one.json"),
    ]
    assert json.loads(read(c / "moved/one.json")) == {"x": 2}


# ============================================================ content_rename


def test_example2_content_rename(env):
    rules = {
        "name_by_service": {
            "type": "content_rename",
            "scope": "file",
            "file_pattern": "services/*/config.yaml",
            "variables": {"svc": "service.name"},
            "new_path": "${svc}.yaml",
        }
    }
    api = "service:\n  name: api-gateway\n  port: 8080\n"
    worker = "service:\n  name: background-worker\n  port: 8081\n"
    r, c, _ = env(rules, {"services/api/config.yaml": api, "services/worker/config.yaml": worker})
    res = run_mig(r, c)
    assert res.returncode == 0, res.stderr
    assert res.events == [
        reloc("services/api/config.yaml", "services/api/api-gateway.yaml"),
        reloc("services/worker/config.yaml", "services/worker/background-worker.yaml"),
    ]
    assert all_files(c) == [
        "services/api/api-gateway.yaml",
        "services/worker/background-worker.yaml",
    ]
    assert read(c / "services/api/api-gateway.yaml") == api


def test_example6_multi_variable_content_rename(env):
    rules = {
        "descriptive_names": {
            "type": "content_rename",
            "scope": "file",
            "file_pattern": "*.yaml",
            "variables": {"svc": "service.name", "env": "environment"},
            "new_path": "${svc}.${env}.yaml",
        }
    }
    text = "service:\n  name: api\nenvironment: staging\nport: 8080\n"
    r, c, _ = env(rules, {"config.yaml": text})
    res = run_mig(r, c)
    assert res.returncode == 0, res.stderr
    assert res.events == [reloc("config.yaml", "api.staging.yaml")]
    assert all_files(c) == ["api.staging.yaml"]
    assert read(c / "api.staging.yaml") == text


def test_content_rename_skips_when_variable_missing(env):
    rules = {
        "descriptive_names": {
            "type": "content_rename",
            "scope": "file",
            "file_pattern": "*.yaml",
            "variables": {"svc": "service.name", "env": "environment"},
            "new_path": "${svc}-${env}.yaml",
        }
    }
    r, c, _ = env(
        rules,
        {
            "a.yaml": "service:\n  name: api\nenvironment: prod\n",
            "b.yaml": "service:\n  name: worker\n",
        },
    )
    res = run_mig(r, c)
    assert res.returncode == 0, res.stderr
    assert res.events == [reloc("a.yaml", "api-prod.yaml")]
    assert all_files(c) == ["api-prod.yaml", "b.yaml"]


def test_example8_content_rename_into_subdirectories(env):
    rules = {
        "organize_by_region": {
            "type": "content_rename",
            "scope": "file",
            "file_pattern": "services/*.yaml",
            "variables": {"region": "aws.region", "name": "service.name"},
            "new_path": "${region}/${name}.yaml",
        }
    }
    r, c, _ = env(
        rules,
        {
            "services/app.yaml": "service:\n  name: api\naws:\n  region: us-west-2\n",
            "services/worker.yaml": "service:\n  name: worker\naws:\n  region: eu-west-1\n",
        },
    )
    res = run_mig(r, c)
    assert res.returncode == 0, res.stderr
    assert res.events == [
        reloc("services/app.yaml", "services/us-west-2/api.yaml"),
        reloc("services/worker.yaml", "services/eu-west-1/worker.yaml"),
    ]
    assert all_files(c) == ["services/eu-west-1/worker.yaml", "services/us-west-2/api.yaml"]


def test_content_rename_star_glob_is_single_component(env):
    rules = {
        "r": {
            "type": "content_rename",
            "scope": "file",
            "file_pattern": "*.json",
            "variables": {"n": "name"},
            "new_path": "${n}.json",
        }
    }
    r, c, _ = env(rules, {"top.json": jdump({"name": "alpha"}), "sub/deep.json": jdump({"name": "beta"})})
    res = run_mig(r, c)
    assert res.returncode == 0, res.stderr
    assert res.events == [reloc("top.json", "alpha.json")]
    assert all_files(c) == ["alpha.json", "sub/deep.json"]


def test_content_rename_double_star_glob_is_recursive(env):
    rules = {
        "r": {
            "type": "content_rename",
            "scope": "file",
            "file_pattern": "services/**/*.json",
            "variables": {"n": "name"},
            "new_path": "${n}.json",
        }
    }
    r, c, _ = env(
        rules,
        {
            "services/a/b/x.json": jdump({"name": "deep"}),
            "services/c/y.json": jdump({"name": "mid"}),
            "z.json": jdump({"name": "outside"}),
        },
    )
    res = run_mig(r, c)
    assert res.returncode == 0, res.stderr
    assert sorted(res.events, key=lambda e: e["from"]) == [
        reloc("services/a/b/x.json", "services/a/b/deep.json"),
        reloc("services/c/y.json", "services/c/mid.json"),
    ]
    assert all_files(c) == ["services/a/b/deep.json", "services/c/mid.json", "z.json"]


def test_content_rename_uses_transformed_content(env):
    rules = {
        "a_set": {"type": "replace_value", "key": "environment", "value": "prod"},
        "b_rename": {
            "type": "content_rename",
            "scope": "file",
            "file_pattern": "*.yaml",
            "variables": {"env": "environment"},
            "new_path": "${env}.yaml",
        },
    }
    r, c, _ = env(rules, {"app.yaml": "environment: dev\n"})
    res = run_mig(r, c)
    assert res.returncode == 0, res.stderr
    assert res.events == [
        {"event": "file_updated", "file": "app.yaml", "rules_applied": ["a_set"]},
        reloc("app.yaml", "prod.yaml"),
    ]
    assert all_files(c) == ["prod.yaml"]


def test_content_rename_collision_between_files(env):
    rules = {
        "r": {
            "type": "content_rename",
            "scope": "file",
            "file_pattern": "*.json",
            "variables": {"n": "name"},
            "new_path": "${n}.json",
        }
    }
    files = {"a.json": jdump({"name": "same"}), "b.json": jdump({"name": "same"})}
    r, c, _ = env(rules, files)
    res = run_mig(r, c)
    assert res.returncode == 1
    assert "Error: destination already exists: same.json" in res.stderr
    assert res.stdout.strip() == ""
    assert all_files(c) == ["a.json", "b.json"]


def test_invalid_glob_pattern(env):
    rules = {
        "rename_services": {
            "type": "content_rename",
            "scope": "file",
            "file_pattern": "*.{yaml",
            "variables": {"n": "name"},
            "new_path": "${n}.yaml",
        }
    }
    r, c, _ = env(rules, {"a.yaml": "name: x\n"})
    res = run_mig(r, c)
    assert res.returncode == 1
    assert "Error: invalid file pattern in rule 'rename_services': *.{yaml" in res.stderr
    assert all_files(c) == ["a.yaml"]
    assert read(c / "a.yaml") == "name: x\n"


# ============================================================ relocate_files


def test_example3_bulk_relocation(env):
    rules = {
        "consolidate_envs": {
            "type": "relocate_files",
            "scope": "file",
            "source_pattern": "environments/$env/*.yaml",
            "destination": "configs/${env}/",
        }
    }
    files = {
        "environments/staging/app.yaml": "a: 1\n",
        "environments/staging/db.yaml": "a: 2\n",
        "environments/production/app.yaml": "a: 3\n",
        "environments/production/db.yaml": "a: 4\n",
    }
    r, c, _ = env(rules, files)
    res = run_mig(r, c)
    assert res.returncode == 0, res.stderr
    assert res.events == [
        reloc("environments/production/app.yaml", "configs/production/app.yaml"),
        reloc("environments/production/db.yaml", "configs/production/db.yaml"),
        reloc("environments/staging/app.yaml", "configs/staging/app.yaml"),
        reloc("environments/staging/db.yaml", "configs/staging/db.yaml"),
    ]
    assert all_files(c) == [
        "configs/production/app.yaml",
        "configs/production/db.yaml",
        "configs/staging/app.yaml",
        "configs/staging/db.yaml",
    ]
    assert read(c / "configs/staging/db.yaml") == "a: 2\n"


def test_relocate_files_collision_atomic(env):
    rules = {
        "consolidate": {
            "type": "relocate_files",
            "scope": "file",
            "source_pattern": "environments/*/*.yaml",
            "destination": "all/",
        }
    }
    files = {
        "environments/staging/app.yaml": "a: 1\n",
        "environments/staging/db.yaml": "a: 2\n",
        "environments/production/app.yaml": "a: 3\n",
    }
    r, c, _ = env(rules, files)
    res = run_mig(r, c)
    assert res.returncode == 1
    assert "Error: destination already exists: all/app.yaml" in res.stderr
    assert res.stdout.strip() == ""
    assert all_files(c) == sorted(files)


# ============================================================ inheritance reference updates


def test_example5_referenced_file_moves(env):
    rules = {
        "move_base_configs": {
            "type": "relocate_files",
            "scope": "file",
            "source_pattern": "base.yaml",
            "destination": "common/",
        }
    }
    r, c, inh = env(
        rules,
        {"base.yaml": "timeout: 30\nregion: us-west-2\n", "app.yaml": "extends: base.yaml\napp: myapp\n"},
        inheritance=YAML_INH,
    )
    res = run_mig(r, c, inh)
    assert res.returncode == 0, res.stderr
    events = res.events
    assert events[0] == reloc("base.yaml", "common/base.yaml")
    assert events[-1] == inh_event("app.yaml")
    assert all_files(c) == ["app.yaml", "common/base.yaml"]
    app = load_yaml(read(c / "app.yaml"))
    assert app["extends"] == "common/base.yaml"
    assert app["app"] == "myapp"
    assert load_yaml(read(c / "common/base.yaml")) == {"timeout": 30, "region": "us-west-2"}


def test_example9_referencing_file_moves(env):
    rules = {
        "add_environment": {
            "type": "merge_data",
            "glob": "app.yaml",
            "data": {"environment": "production"},
        },
        "move_to_deploy": {
            "type": "content_rename",
            "scope": "file",
            "file_pattern": "*.yaml",
            "variables": {"env": "environment"},
            "new_path": "deploy/${env}.yaml",
        },
    }
    r, c, inh = env(
        rules,
        {"base.yaml": "timeout: 30\n", "app.yaml": "extends: base.yaml\napp: myapp\n"},
        inheritance=YAML_INH,
    )
    res = run_mig(r, c, inh)
    assert res.returncode == 0, res.stderr
    assert res.events == [
        {"event": "file_updated", "file": "app.yaml", "rules_applied": ["add_environment"]},
        reloc("app.yaml", "deploy/production.yaml"),
        inh_event("deploy/production.yaml"),
    ]
    assert all_files(c) == ["base.yaml", "deploy/production.yaml"]
    assert load_yaml(read(c / "deploy/production.yaml")) == {
        "extends": "../base.yaml",
        "app": "myapp",
        "timeout": 30,
        "environment": "production",
    }
    assert load_yaml(read(c / "base.yaml")) == {"timeout": 30}


def test_referencing_file_moves_without_content_rules(env):
    rules = {
        "mv": {
            "type": "path_rename",
            "scope": "file",
            "path_pattern": "app.yaml",
            "new_path": "deploy/app.yaml",
        }
    }
    r, c, inh = env(
        rules,
        {"base.yaml": "timeout: 30\n", "app.yaml": "extends: base.yaml\napp: myapp\ntimeout: 30\n"},
        inheritance=YAML_INH,
    )
    res = run_mig(r, c, inh)
    assert res.returncode == 0, res.stderr
    assert res.events == [
        reloc("app.yaml", "deploy/app.yaml"),
        inh_event("deploy/app.yaml"),
    ]
    assert load_yaml(read(c / "deploy/app.yaml"))["extends"] == "../base.yaml"


def test_both_files_move_same_relative_relationship_no_update(env):
    rules = {
        "mv": {
            "type": "relocate_files",
            "scope": "file",
            "source_pattern": "*.yaml",
            "destination": "nested/",
        }
    }
    r, c, inh = env(
        rules,
        {"base.yaml": "timeout: 30\n", "app.yaml": "extends: base.yaml\napp: myapp\ntimeout: 30\n"},
        inheritance=YAML_INH,
    )
    res = run_mig(r, c, inh)
    assert res.returncode == 0, res.stderr
    assert res.events == [
        reloc("app.yaml", "nested/app.yaml"),
        reloc("base.yaml", "nested/base.yaml"),
    ]
    assert load_yaml(read(c / "nested/app.yaml"))["extends"] == "base.yaml"


def test_event_ordering_across_phases(env):
    rules = {
        "a_set": {"type": "replace_value", "key": "app", "value": "renamed"},
        "b_move_base": {
            "type": "relocate_files",
            "scope": "file",
            "source_pattern": "base.yaml",
            "destination": "common/",
        },
    }
    r, c, inh = env(
        rules,
        {
            "base.yaml": "timeout: 30\n",
            "app.yaml": "extends: base.yaml\napp: myapp\ntimeout: 30\n",
        },
        inheritance=YAML_INH,
    )
    res = run_mig(r, c, inh)
    assert res.returncode == 0, res.stderr
    assert res.events == [
        {"event": "file_updated", "file": "app.yaml", "rules_applied": ["a_set"]},
        reloc("base.yaml", "common/base.yaml"),
        inh_event("app.yaml"),
    ]
    app = load_yaml(read(c / "app.yaml"))
    assert app == {"extends": "common/base.yaml", "app": "renamed", "timeout": 30}
