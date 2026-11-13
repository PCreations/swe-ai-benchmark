import json
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
MIGRATE = ROOT / "migrate.py"

INH_YAML = {"yaml": {"pattern": "extends"}}


def run(rules_path, target, inheritance=None, timeout=30):
    cmd = [sys.executable, str(MIGRATE), str(rules_path), str(target)]
    if inheritance is not None:
        cmd += ["--inheritance", str(inheritance)]
    return subprocess.run(
        cmd, capture_output=True, text=True, timeout=timeout, cwd=str(ROOT),
    )


def write(p, content):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return p


def setup(tmp_path, rules, files, inheritance=None):
    rules_path = write(tmp_path / "rules.json", json.dumps(rules))
    target = tmp_path / "configs_root"
    target.mkdir()
    for rel, content in files.items():
        write(target / rel, content)
    inh_path = None
    if inheritance is not None:
        inh_path = write(tmp_path / "inheritance.json", json.dumps(inheritance))
    return rules_path, target, inh_path


def events(stdout):
    return [json.loads(line) for line in stdout.splitlines() if line.strip()]


def tree(target):
    return sorted(
        p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()
    )


def snapshot(target):
    return {rel: (target / rel).read_text(encoding="utf-8") for rel in tree(target)}


def load_yaml(target, name):
    return yaml.safe_load((target / name).read_text(encoding="utf-8"))


def moved(src, dst):
    return {"event": "file_relocated", "from": src, "to": dst}


def ev(name, rules):
    return {"event": "file_updated", "file": name, "rules_applied": rules}


def ref_update(name):
    return {"event": "file_updated", "file": name, "rules_applied": [],
            "reason": "inheritance_reference_update"}


# --------------------------------------------------------------------------
# path_rename
# --------------------------------------------------------------------------

def test_example1_path_rename(tmp_path):
    rules = {"flatten_service_configs": {
        "type": "path_rename", "scope": "file",
        "path_pattern": "services/$name/config.yaml",
        "new_path": "configs/$name.yaml"}}
    api = "service: api\nport: 8080\n"
    worker = "service: worker\nport: 8081\n"
    rules_path, target, _ = setup(tmp_path, rules, {
        "services/api/config.yaml": api,
        "services/worker/config.yaml": worker,
    })
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [
        moved("services/api/config.yaml", "configs/api.yaml"),
        moved("services/worker/config.yaml", "configs/worker.yaml"),
    ]
    assert tree(target) == ["configs/api.yaml", "configs/worker.yaml"]
    assert (target / "configs/api.yaml").read_text() == api
    assert (target / "configs/worker.yaml").read_text() == worker


def test_path_rename_braced_variable_and_non_matching_untouched(tmp_path):
    rules = {"r": {
        "type": "path_rename", "scope": "file",
        "path_pattern": "services/$name/config.yaml",
        "new_path": "out/${name}/main.yaml"}}
    rules_path, target, _ = setup(tmp_path, rules, {
        "services/api/config.yaml": "a: 1\n",
        "services/api/other.yaml": "b: 2\n",
        "top.yaml": "c: 3\n",
    })
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [moved("services/api/config.yaml", "out/api/main.yaml")]
    assert tree(target) == ["out/api/main.yaml", "services/api/other.yaml", "top.yaml"]


def test_path_rename_preserves_json_content_exactly(tmp_path):
    rules = {"r": {
        "type": "path_rename", "scope": "file",
        "path_pattern": "old/$n.json", "new_path": "new/${n}.json"}}
    content = '{\n    "z": 1,\n    "a": [1, 2]\n}\n'
    rules_path, target, _ = setup(tmp_path, rules, {"old/app.json": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [moved("old/app.json", "new/app.json")]
    assert (target / "new/app.json").read_text() == content
    assert not (target / "old/app.json").exists()


def test_example7_wildcard_collision_is_atomic(tmp_path):
    rules = {"flatten_structure": {
        "type": "path_rename", "scope": "file",
        "path_pattern": "services/*/deploy/$env.yaml",
        "new_path": "deployments/${env}.yaml"}}
    files = {
        "services/api/deploy/staging.yaml": "a: 1\n",
        "services/api/deploy/production.yaml": "a: 2\n",
        "services/worker/deploy/staging.yaml": "a: 3\n",
        "services/worker/deploy/production.yaml": "a: 4\n",
    }
    rules_path, target, _ = setup(tmp_path, rules, files)
    r = run(rules_path, target)
    assert r.returncode == 1
    assert "Error: destination already exists: deployments/" in r.stderr
    assert r.stderr.strip() in (
        "Error: destination already exists: deployments/staging.yaml",
        "Error: destination already exists: deployments/production.yaml",
    )
    assert not any("file_relocated" in line for line in r.stdout.splitlines())
    assert snapshot(target) == files


def test_wildcard_path_no_collision(tmp_path):
    rules = {"r": {
        "type": "path_rename", "scope": "file",
        "path_pattern": "services/*/deploy/$env.yaml",
        "new_path": "deployments/${env}.yaml"}}
    rules_path, target, _ = setup(tmp_path, rules, {
        "services/api/deploy/staging.yaml": "a: 1\n",
        "services/worker/deploy/production.yaml": "a: 2\n",
    })
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [
        moved("services/api/deploy/staging.yaml", "deployments/staging.yaml"),
        moved("services/worker/deploy/production.yaml", "deployments/production.yaml"),
    ]
    assert tree(target) == ["deployments/production.yaml", "deployments/staging.yaml"]


def test_collision_with_existing_file(tmp_path):
    rules = {"r": {
        "type": "path_rename", "scope": "file",
        "path_pattern": "services/$name/config.yaml",
        "new_path": "configs/$name.yaml"}}
    files = {
        "services/api/config.yaml": "a: 1\n",
        "services/worker/config.yaml": "a: 2\n",
        "configs/api.yaml": "existing: true\n",
    }
    rules_path, target, _ = setup(tmp_path, rules, files)
    r = run(rules_path, target)
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: destination already exists: configs/api.yaml"
    assert not any("file_relocated" in line for line in r.stdout.splitlines())
    # atomic: worker was not moved either
    assert snapshot(target) == files


# --------------------------------------------------------------------------
# content_rename
# --------------------------------------------------------------------------

def test_example2_content_rename(tmp_path):
    rules = {"name_by_service": {
        "type": "content_rename", "scope": "file",
        "file_pattern": "services/*/config.yaml",
        "variables": {"svc": "service.name"},
        "new_path": "${svc}.yaml"}}
    api = "service:\n  name: api-gateway\n  port: 8080\n"
    worker = "service:\n  name: background-worker\n  port: 8081\n"
    rules_path, target, _ = setup(tmp_path, rules, {
        "services/api/config.yaml": api,
        "services/worker/config.yaml": worker,
    })
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [
        moved("services/api/config.yaml", "services/api/api-gateway.yaml"),
        moved("services/worker/config.yaml", "services/worker/background-worker.yaml"),
    ]
    assert tree(target) == ["services/api/api-gateway.yaml",
                            "services/worker/background-worker.yaml"]
    assert (target / "services/api/api-gateway.yaml").read_text() == api


def test_example6_multi_variable_content_rename(tmp_path):
    rules = {"descriptive_names": {
        "type": "content_rename", "scope": "file",
        "file_pattern": "*.yaml",
        "variables": {"svc": "service.name", "env": "environment"},
        "new_path": "${svc}.${env}.yaml"}}
    content = "service:\n  name: api\nenvironment: staging\nport: 8080\n"
    rules_path, target, _ = setup(tmp_path, rules, {"config.yaml": content})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [moved("config.yaml", "api.staging.yaml")]
    assert tree(target) == ["api.staging.yaml"]
    assert (target / "api.staging.yaml").read_text() == content


def test_content_rename_skips_file_missing_variable(tmp_path):
    rules = {"r": {
        "type": "content_rename", "scope": "file",
        "file_pattern": "*.yaml",
        "variables": {"svc": "service.name", "env": "environment"},
        "new_path": "${svc}-${env}.yaml"}}
    rules_path, target, _ = setup(tmp_path, rules, {
        "a.yaml": "service:\n  name: api\nenvironment: prod\n",
        "b.yaml": "service:\n  name: worker\n",
    })
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [moved("a.yaml", "api-prod.yaml")]
    assert tree(target) == ["api-prod.yaml", "b.yaml"]


def test_example8_content_rename_into_subdirectories(tmp_path):
    rules = {"organize_by_region": {
        "type": "content_rename", "scope": "file",
        "file_pattern": "services/*.yaml",
        "variables": {"region": "aws.region", "name": "service.name"},
        "new_path": "${region}/${name}.yaml"}}
    rules_path, target, _ = setup(tmp_path, rules, {
        "services/app.yaml": "service:\n  name: api\naws:\n  region: us-west-2\n",
        "services/worker.yaml": "service:\n  name: worker\naws:\n  region: eu-west-1\n",
    })
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [
        moved("services/app.yaml", "services/us-west-2/api.yaml"),
        moved("services/worker.yaml", "services/eu-west-1/worker.yaml"),
    ]
    assert tree(target) == ["services/eu-west-1/worker.yaml", "services/us-west-2/api.yaml"]


def test_content_rename_single_star_does_not_recurse(tmp_path):
    rules = {"r": {
        "type": "content_rename", "scope": "file",
        "file_pattern": "*.yaml",
        "variables": {"n": "name"},
        "new_path": "${n}.yaml"}}
    rules_path, target, _ = setup(tmp_path, rules, {
        "top.yaml": "name: renamed\n",
        "sub/inner.yaml": "name: other\n",
    })
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [moved("top.yaml", "renamed.yaml")]
    assert tree(target) == ["renamed.yaml", "sub/inner.yaml"]


def test_content_rename_double_star_recurses(tmp_path):
    rules = {"r": {
        "type": "content_rename", "scope": "file",
        "file_pattern": "services/**/*.json",
        "variables": {"n": "name"},
        "new_path": "${n}.json"}}
    rules_path, target, _ = setup(tmp_path, rules, {
        "services/a/b/x.json": '{"name": "deep"}\n',
        "services/c/y.json": '{"name": "shallow"}\n',
        "other/z.json": '{"name": "ignored"}\n',
    })
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [
        moved("services/a/b/x.json", "services/a/b/deep.json"),
        moved("services/c/y.json", "services/c/shallow.json"),
    ]
    assert tree(target) == ["other/z.json", "services/a/b/deep.json",
                            "services/c/shallow.json"]


def test_content_rename_collision_between_files(tmp_path):
    rules = {"r": {
        "type": "content_rename", "scope": "file",
        "file_pattern": "*.yaml",
        "variables": {"n": "name"},
        "new_path": "${n}.yaml"}}
    files = {"a.yaml": "name: same\n", "b.yaml": "name: same\n"}
    rules_path, target, _ = setup(tmp_path, rules, files)
    r = run(rules_path, target)
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: destination already exists: same.yaml"
    assert snapshot(target) == files


def test_invalid_glob_pattern(tmp_path):
    rules = {"rename_services": {
        "type": "content_rename", "scope": "file",
        "file_pattern": "*.{yaml",
        "variables": {"n": "name"},
        "new_path": "${n}.yaml"}}
    files = {"a.yaml": "name: x\n"}
    rules_path, target, _ = setup(tmp_path, rules, files)
    r = run(rules_path, target)
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: invalid file pattern in rule 'rename_services': *.{yaml"
    assert r.stdout.strip() == ""
    assert snapshot(target) == files


# --------------------------------------------------------------------------
# relocate_files
# --------------------------------------------------------------------------

def test_example3_bulk_relocation(tmp_path):
    rules = {"consolidate_envs": {
        "type": "relocate_files", "scope": "file",
        "source_pattern": "environments/$env/*.yaml",
        "destination": "configs/${env}/"}}
    files = {
        "environments/staging/app.yaml": "a: s\n",
        "environments/staging/db.yaml": "d: s\n",
        "environments/production/app.yaml": "a: p\n",
        "environments/production/db.yaml": "d: p\n",
    }
    rules_path, target, _ = setup(tmp_path, rules, files)
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [
        moved("environments/production/app.yaml", "configs/production/app.yaml"),
        moved("environments/production/db.yaml", "configs/production/db.yaml"),
        moved("environments/staging/app.yaml", "configs/staging/app.yaml"),
        moved("environments/staging/db.yaml", "configs/staging/db.yaml"),
    ]
    assert tree(target) == ["configs/production/app.yaml", "configs/production/db.yaml",
                            "configs/staging/app.yaml", "configs/staging/db.yaml"]
    assert (target / "configs/staging/db.yaml").read_text() == "d: s\n"


def test_relocate_collision_with_existing(tmp_path):
    rules = {"r": {
        "type": "relocate_files", "scope": "file",
        "source_pattern": "src/*.yaml", "destination": "dst/"}}
    files = {"src/a.yaml": "a: 1\n", "src/b.yaml": "b: 1\n", "dst/b.yaml": "old: 1\n"}
    rules_path, target, _ = setup(tmp_path, rules, files)
    r = run(rules_path, target)
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: destination already exists: dst/b.yaml"
    assert snapshot(target) == files


# --------------------------------------------------------------------------
# Phases and ordering
# --------------------------------------------------------------------------

def test_example4_content_transform_then_relocation(tmp_path):
    rules = {
        "set_production": {"type": "replace_value", "key": "environment",
                           "value": "production"},
        "rename_configs": {"type": "path_rename", "scope": "file",
                           "path_pattern": "temp/*.yaml", "new_path": "configs/*.yaml"},
    }
    rules_path, target, _ = setup(tmp_path, rules, {
        "temp/app.yaml": "app: myapp\nenvironment: development\n"})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [
        ev("temp/app.yaml", ["set_production"]),
        moved("temp/app.yaml", "configs/app.yaml"),
    ]
    assert tree(target) == ["configs/app.yaml"]
    assert load_yaml(target, "configs/app.yaml") == {"app": "myapp",
                                                     "environment": "production"}


def test_content_rename_uses_transformed_content(tmp_path):
    # file-scope rule name sorts before the content rule; content phase still runs first
    rules = {
        "a_move": {"type": "content_rename", "scope": "file", "file_pattern": "*.yaml",
                   "variables": {"env": "environment"}, "new_path": "${env}.yaml"},
        "z_set": {"type": "replace_value", "key": "environment", "value": "prod"},
    }
    rules_path, target, _ = setup(tmp_path, rules, {"app.yaml": "environment: dev\n"})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [ev("app.yaml", ["z_set"]), moved("app.yaml", "prod.yaml")]
    assert tree(target) == ["prod.yaml"]
    assert load_yaml(target, "prod.yaml") == {"environment": "prod"}


def test_file_scope_rules_not_listed_in_rules_applied(tmp_path):
    rules = {
        "mv": {"type": "relocate_files", "scope": "file",
               "source_pattern": "a.json", "destination": "out/"},
        "set": {"type": "replace_value", "key": "x", "value": 2},
    }
    rules_path, target, _ = setup(tmp_path, rules, {"a.json": '{\n  "x": 1\n}\n'})
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [ev("a.json", ["set"]), moved("a.json", "out/a.json")]
    assert json.loads((target / "out/a.json").read_text()) == {"x": 2}


def test_no_relocation_events_when_nothing_matches(tmp_path):
    rules = {"r": {"type": "path_rename", "scope": "file",
                   "path_pattern": "nothing/$x.yaml", "new_path": "else/${x}.yaml"}}
    files = {"a.yaml": "a: 1\n"}
    rules_path, target, _ = setup(tmp_path, rules, files)
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert snapshot(target) == files


# --------------------------------------------------------------------------
# Inheritance reference updates
# --------------------------------------------------------------------------

def test_example5_referenced_file_moves(tmp_path):
    rules = {"move_base_configs": {
        "type": "relocate_files", "scope": "file",
        "source_pattern": "base.yaml", "destination": "common/"}}
    rules_path, target, inh = setup(tmp_path, rules, {
        "base.yaml": "timeout: 30\nregion: us-west-2\n",
        "app.yaml": "extends: base.yaml\napp: myapp\n",
    }, inheritance=INH_YAML)
    r = run(rules_path, target, inh)
    assert r.returncode == 0, r.stderr
    evs = events(r.stdout)
    assert evs[-2:] == [moved("base.yaml", "common/base.yaml"), ref_update("app.yaml")]
    assert tree(target) == ["app.yaml", "common/base.yaml"]
    app = load_yaml(target, "app.yaml")
    assert app["extends"] == "common/base.yaml"
    assert app["app"] == "myapp"
    assert load_yaml(target, "common/base.yaml") == {"timeout": 30, "region": "us-west-2"}


def test_example9_referencing_file_moves(tmp_path):
    rules = {
        "add_environment": {"type": "merge_data", "glob": "app.yaml",
                            "data": {"environment": "production"}},
        "move_to_deploy": {"type": "content_rename", "scope": "file",
                           "file_pattern": "*.yaml", "variables": {"env": "environment"},
                           "new_path": "deploy/${env}.yaml"},
    }
    rules_path, target, inh = setup(tmp_path, rules, {
        "base.yaml": "timeout: 30\n",
        "app.yaml": "extends: base.yaml\napp: myapp\n",
    }, inheritance=INH_YAML)
    r = run(rules_path, target, inh)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [
        ev("app.yaml", ["add_environment"]),
        moved("app.yaml", "deploy/production.yaml"),
        ref_update("deploy/production.yaml"),
    ]
    assert tree(target) == ["base.yaml", "deploy/production.yaml"]
    assert load_yaml(target, "deploy/production.yaml") == {
        "extends": "../base.yaml", "app": "myapp", "timeout": 30,
        "environment": "production"}
    assert load_yaml(target, "base.yaml") == {"timeout": 30}


def test_both_referencing_and_referenced_move_same_dir(tmp_path):
    rules = {"mv": {"type": "relocate_files", "scope": "file",
                    "source_pattern": "*.yaml", "destination": "all/"}}
    rules_path, target, inh = setup(tmp_path, rules, {
        "app.yaml": "extends: base.yaml\napp: x\n",
        "base.yaml": "timeout: 1\n",
    }, inheritance=INH_YAML)
    r = run(rules_path, target, inh)
    assert r.returncode == 0, r.stderr
    evs = events(r.stdout)
    relocs = [e for e in evs if e["event"] == "file_relocated"]
    assert relocs == [moved("app.yaml", "all/app.yaml"), moved("base.yaml", "all/base.yaml")]
    assert tree(target) == ["all/app.yaml", "all/base.yaml"]
    # relative relationship unchanged, so the reference stays the same
    assert load_yaml(target, "all/app.yaml")["extends"] == "base.yaml"
    assert ref_update("all/app.yaml") not in evs


def test_both_move_to_different_dirs(tmp_path):
    rules = {
        "a_app": {"type": "path_rename", "scope": "file",
                  "path_pattern": "app.yaml", "new_path": "x/y/app.yaml"},
        "b_base": {"type": "path_rename", "scope": "file",
                   "path_pattern": "base.yaml", "new_path": "common/base.yaml"},
    }
    rules_path, target, inh = setup(tmp_path, rules, {
        "app.yaml": "extends: base.yaml\napp: x\n",
        "base.yaml": "timeout: 1\n",
    }, inheritance=INH_YAML)
    r = run(rules_path, target, inh)
    assert r.returncode == 0, r.stderr
    evs = events(r.stdout)
    relocs = [e for e in evs if e["event"] == "file_relocated"]
    assert relocs == [moved("app.yaml", "x/y/app.yaml"),
                      moved("base.yaml", "common/base.yaml")]
    assert evs[-1] == ref_update("x/y/app.yaml")
    assert load_yaml(target, "x/y/app.yaml")["extends"] == "../../common/base.yaml"


def test_reference_update_from_subdirectory(tmp_path):
    rules = {"mv": {"type": "path_rename", "scope": "file",
                    "path_pattern": "shared/base.yaml", "new_path": "base.yaml"}}
    rules_path, target, inh = setup(tmp_path, rules, {
        "shared/base.yaml": "timeout: 1\n",
        "apps/web/app.yaml": "extends: ../../shared/base.yaml\nname: web\n",
    }, inheritance=INH_YAML)
    r = run(rules_path, target, inh)
    assert r.returncode == 0, r.stderr
    evs = events(r.stdout)
    assert evs[-2:] == [moved("shared/base.yaml", "base.yaml"),
                        ref_update("apps/web/app.yaml")]
    assert load_yaml(target, "apps/web/app.yaml")["extends"] == "../../base.yaml"


def test_no_reference_update_without_inheritance_flag(tmp_path):
    rules = {"mv": {"type": "relocate_files", "scope": "file",
                    "source_pattern": "base.yaml", "destination": "common/"}}
    rules_path, target, _ = setup(tmp_path, rules, {
        "base.yaml": "timeout: 30\n",
        "app.yaml": "extends: base.yaml\napp: myapp\n",
    })
    r = run(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert events(r.stdout) == [moved("base.yaml", "common/base.yaml")]
    assert (target / "app.yaml").read_text() == "extends: base.yaml\napp: myapp\n"
