"""Acceptance tests for checkpoint 4: file relocation rules (path_rename,
content_rename, relocate_files) and inheritance reference updates.
Uses only the public CLI (python migrate.py)."""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MIGRATE = ROOT / "migrate.py"
TIMEOUT = 30

YAML_INH = {"yaml": {"pattern": "extends"}}


def run(rules_path, target, inheritance=None):
    args = [sys.executable, str(MIGRATE), str(rules_path), str(target)]
    if inheritance is not None:
        args += ["--inheritance", str(inheritance)]
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
    )


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def setup(tmp_path, rules, files, inheritance=None):
    rules_path = tmp_path / "rules.json"
    write(rules_path, json.dumps(rules))
    target = tmp_path / "configs"
    target.mkdir()
    for rel, content in files.items():
        write(target / rel, content)
    inh_path = None
    if inheritance is not None:
        inh_path = tmp_path / "inheritance.json"
        write(inh_path, json.dumps(inheritance))
    return rules_path, target, inh_path


def go(tmp_path, rules, files, inheritance=None):
    rules_path, target, inh = setup(tmp_path, rules, files, inheritance)
    proc = run(rules_path, target, inh)
    return proc, target


def events(stdout):
    return [json.loads(line) for line in stdout.splitlines() if line.strip()]


def moved(src, dst):
    return {"event": "file_relocated", "from": src, "to": dst}


def ref_update(f):
    return {"event": "file_updated", "file": f, "rules_applied": [],
            "reason": "inheritance_reference_update"}


def load_yaml(text):
    from ruamel.yaml import YAML  # type: ignore

    return json.loads(json.dumps(YAML(typ="safe").load(text)))


def yaml_file(path):
    return load_yaml(path.read_text(encoding="utf-8"))


def assert_ok(proc):
    assert proc.returncode == 0, f"stdout={proc.stdout!r} stderr={proc.stderr!r}"


def assert_err(proc, msg):
    assert proc.returncode != 0, f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
    assert msg in proc.stderr, f"stderr={proc.stderr!r}"


def snapshot(target):
    return sorted(
        (p.relative_to(target).as_posix(), p.read_text(encoding="utf-8"))
        for p in target.rglob("*") if p.is_file()
    )


# --------------------------------------------------------------------------
# path_rename
# --------------------------------------------------------------------------

def test_example1_path_rename(tmp_path):
    api = "service:\n  name: api\n"
    worker = "service:\n  name: worker\n"
    proc, target = go(tmp_path, {
        "flatten_service_configs": {
            "type": "path_rename", "scope": "file",
            "path_pattern": "services/$name/config.yaml",
            "new_path": "configs/$name.yaml",
        }}, {"services/api/config.yaml": api, "services/worker/config.yaml": worker})
    assert_ok(proc)
    assert events(proc.stdout) == [
        moved("services/api/config.yaml", "configs/api.yaml"),
        moved("services/worker/config.yaml", "configs/worker.yaml"),
    ]
    assert (target / "configs/api.yaml").read_text(encoding="utf-8") == api
    assert (target / "configs/worker.yaml").read_text(encoding="utf-8") == worker
    assert not (target / "services/api/config.yaml").exists()
    assert not (target / "services/worker/config.yaml").exists()


def test_path_rename_braced_variable_and_non_matching_untouched(tmp_path):
    proc, target = go(tmp_path, {
        "r": {"type": "path_rename", "scope": "file",
              "path_pattern": "services/$name/config.yaml",
              "new_path": "out/${name}/main.yaml"}},
        {"services/api/config.yaml": "a: 1\n",
         "services/api/other.yaml": "b: 2\n",
         "top.yaml": "c: 3\n"})
    assert_ok(proc)
    assert events(proc.stdout) == [moved("services/api/config.yaml", "out/api/main.yaml")]
    assert yaml_file(target / "out/api/main.yaml") == {"a": 1}
    assert yaml_file(target / "services/api/other.yaml") == {"b": 2}
    assert yaml_file(target / "top.yaml") == {"c": 3}


def test_path_rename_preserves_json_content_exactly(tmp_path):
    text = '{\n    "z": 1,\n    "a": [1, 2]\n}\n'
    proc, target = go(tmp_path, {
        "r": {"type": "path_rename", "scope": "file",
              "path_pattern": "old/$n.json", "new_path": "new/${n}.json"}},
        {"old/svc.json": text})
    assert_ok(proc)
    assert events(proc.stdout) == [moved("old/svc.json", "new/svc.json")]
    assert (target / "new/svc.json").read_text(encoding="utf-8") == text


def test_example4_combined_transform_and_relocation(tmp_path):
    proc, target = go(tmp_path, {
        "set_production": {"type": "replace_value", "key": "environment",
                           "value": "production"},
        "rename_configs": {"type": "path_rename", "scope": "file",
                           "path_pattern": "temp/*.yaml",
                           "new_path": "configs/*.yaml"},
    }, {"temp/app.yaml": "app: myapp\nenvironment: development\n"})
    assert_ok(proc)
    assert events(proc.stdout) == [
        {"event": "file_updated", "file": "temp/app.yaml",
         "rules_applied": ["set_production"]},
        moved("temp/app.yaml", "configs/app.yaml"),
    ]
    assert yaml_file(target / "configs/app.yaml") == {"app": "myapp",
                                                      "environment": "production"}
    assert not (target / "temp/app.yaml").exists()


def test_content_updates_precede_relocations_even_for_later_files(tmp_path):
    # file relocation phase runs after all content transformations
    proc, target = go(tmp_path, {
        "a_move": {"type": "path_rename", "scope": "file",
                   "path_pattern": "a/$n.yaml", "new_path": "moved/${n}.yaml"},
        "b_set": {"type": "replace_value", "key": "x", "value": 2},
    }, {"a/one.yaml": "x: 1\n", "z/two.yaml": "x: 1\n"})
    assert_ok(proc)
    assert events(proc.stdout) == [
        {"event": "file_updated", "file": "a/one.yaml", "rules_applied": ["b_set"]},
        {"event": "file_updated", "file": "z/two.yaml", "rules_applied": ["b_set"]},
        moved("a/one.yaml", "moved/one.yaml"),
    ]
    assert yaml_file(target / "moved/one.yaml") == {"x": 2}
    assert yaml_file(target / "z/two.yaml") == {"x": 2}


def test_example7_collision_between_sources_is_atomic(tmp_path):
    files = {
        "services/api/deploy/staging.yaml": "a: 1\n",
        "services/api/deploy/production.yaml": "a: 2\n",
        "services/worker/deploy/staging.yaml": "w: 1\n",
        "services/worker/deploy/production.yaml": "w: 2\n",
    }
    rules_path, target, _ = setup(tmp_path, {
        "flatten_structure": {"type": "path_rename", "scope": "file",
                              "path_pattern": "services/*/deploy/$env.yaml",
                              "new_path": "deployments/${env}.yaml"}}, files)
    before = snapshot(target)
    proc = run(rules_path, target)
    assert_err(proc, "Error: destination already exists: deployments/")
    assert snapshot(target) == before
    assert not (target / "deployments").exists() or not any(
        (target / "deployments").iterdir())
    assert not any(e.get("event") == "file_relocated" for e in events(proc.stdout))


def test_collision_with_existing_file(tmp_path):
    rules_path, target, _ = setup(tmp_path, {
        "rename_services": {"type": "path_rename", "scope": "file",
                            "path_pattern": "services/$name/config.yaml",
                            "new_path": "configs/${name}.yaml"}},
        {"services/api/config.yaml": "a: 1\n",
         "services/web/config.yaml": "w: 1\n",
         "configs/api.yaml": "existing: true\n"})
    before = snapshot(target)
    proc = run(rules_path, target)
    assert_err(proc, "Error: destination already exists: configs/api.yaml")
    assert snapshot(target) == before


# --------------------------------------------------------------------------
# content_rename
# --------------------------------------------------------------------------

def test_example2_content_rename(tmp_path):
    proc, target = go(tmp_path, {
        "name_by_service": {"type": "content_rename", "scope": "file",
                            "file_pattern": "services/*/config.yaml",
                            "variables": {"svc": "service.name"},
                            "new_path": "${svc}.yaml"}},
        {"services/api/config.yaml": "service:\n  name: api-gateway\n  port: 8080\n",
         "services/worker/config.yaml":
             "service:\n  name: background-worker\n  port: 8081\n"})
    assert_ok(proc)
    assert events(proc.stdout) == [
        moved("services/api/config.yaml", "services/api/api-gateway.yaml"),
        moved("services/worker/config.yaml", "services/worker/background-worker.yaml"),
    ]
    assert yaml_file(target / "services/api/api-gateway.yaml") == {
        "service": {"name": "api-gateway", "port": 8080}}
    assert yaml_file(target / "services/worker/background-worker.yaml") == {
        "service": {"name": "background-worker", "port": 8081}}
    assert not (target / "services/api/config.yaml").exists()


def test_example6_multi_variable_content_rename(tmp_path):
    proc, target = go(tmp_path, {
        "descriptive_names": {"type": "content_rename", "scope": "file",
                              "file_pattern": "*.yaml",
                              "variables": {"svc": "service.name", "env": "environment"},
                              "new_path": "${svc}.${env}.yaml"}},
        {"config.yaml": "service:\n  name: api\nenvironment: staging\nport: 8080\n"})
    assert_ok(proc)
    assert events(proc.stdout) == [moved("config.yaml", "api.staging.yaml")]
    assert yaml_file(target / "api.staging.yaml") == {
        "service": {"name": "api"}, "environment": "staging", "port": 8080}
    assert not (target / "config.yaml").exists()


def test_content_rename_skips_file_with_missing_variable(tmp_path):
    proc, target = go(tmp_path, {
        "r": {"type": "content_rename", "scope": "file", "file_pattern": "*.yaml",
              "variables": {"svc": "service.name", "env": "environment"},
              "new_path": "${svc}-${env}.yaml"}},
        {"a.yaml": "service:\n  name: api\nenvironment: prod\n",
         "b.yaml": "service:\n  name: worker\n"})
    assert_ok(proc)
    assert events(proc.stdout) == [moved("a.yaml", "api-prod.yaml")]
    assert (target / "b.yaml").exists()
    assert (target / "api-prod.yaml").exists()


def test_example8_content_rename_into_subdirectories(tmp_path):
    proc, target = go(tmp_path, {
        "organize_by_region": {"type": "content_rename", "scope": "file",
                               "file_pattern": "services/*.yaml",
                               "variables": {"region": "aws.region",
                                             "name": "service.name"},
                               "new_path": "${region}/${name}.yaml"}},
        {"services/app.yaml": "service:\n  name: api\naws:\n  region: us-west-2\n",
         "services/worker.yaml": "service:\n  name: worker\naws:\n  region: eu-west-1\n"})
    assert_ok(proc)
    assert events(proc.stdout) == [
        moved("services/app.yaml", "services/us-west-2/api.yaml"),
        moved("services/worker.yaml", "services/eu-west-1/worker.yaml"),
    ]
    assert yaml_file(target / "services/us-west-2/api.yaml")["service"] == {"name": "api"}
    assert yaml_file(target / "services/eu-west-1/worker.yaml")["service"] == {
        "name": "worker"}


def test_content_rename_recursive_glob_json(tmp_path):
    proc, target = go(tmp_path, {
        "r": {"type": "content_rename", "scope": "file",
              "file_pattern": "services/**/*.json",
              "variables": {"n": "name"}, "new_path": "${n}.json"}},
        {"services/a/b/x.json": '{"name": "deep"}\n',
         "services/y.json": '{"name": "shallow"}\n',
         "other/z.json": '{"name": "outside"}\n'})
    assert_ok(proc)
    evs = events(proc.stdout)
    assert moved("services/a/b/x.json", "services/a/b/deep.json") in evs
    assert moved("other/z.json", "other/outside.json") not in evs
    assert (target / "services/a/b/deep.json").exists()
    assert (target / "other/z.json").exists()


def test_content_rename_uses_transformed_content(tmp_path):
    proc, target = go(tmp_path, {
        "a_set": {"type": "replace_value", "key": "environment", "value": "prod"},
        "b_rename": {"type": "content_rename", "scope": "file",
                     "file_pattern": "*.yaml", "variables": {"env": "environment"},
                     "new_path": "${env}.yaml"}},
        {"app.yaml": "environment: dev\n"})
    assert_ok(proc)
    assert events(proc.stdout) == [
        {"event": "file_updated", "file": "app.yaml", "rules_applied": ["a_set"]},
        moved("app.yaml", "prod.yaml"),
    ]
    assert yaml_file(target / "prod.yaml") == {"environment": "prod"}


def test_content_rename_collision_with_existing(tmp_path):
    rules_path, target, _ = setup(tmp_path, {
        "r": {"type": "content_rename", "scope": "file", "file_pattern": "*.yaml",
              "variables": {"n": "name"}, "new_path": "${n}.yaml"}},
        {"a.yaml": "name: taken\n", "taken.yaml": "other: 1\n"})
    before = snapshot(target)
    proc = run(rules_path, target)
    assert_err(proc, "Error: destination already exists: taken.yaml")
    assert snapshot(target) == before


def test_invalid_glob_pattern(tmp_path):
    rules_path, target, _ = setup(tmp_path, {
        "rename_services": {"type": "content_rename", "scope": "file",
                            "file_pattern": "*.{yaml",
                            "variables": {"n": "name"}, "new_path": "${n}.yaml"}},
        {"a.yaml": "name: x\n"})
    before = snapshot(target)
    proc = run(rules_path, target)
    assert_err(proc, "Error: invalid file pattern in rule 'rename_services': *.{yaml")
    assert snapshot(target) == before


# --------------------------------------------------------------------------
# relocate_files
# --------------------------------------------------------------------------

def test_example3_bulk_relocation(tmp_path):
    files = {
        "environments/staging/app.yaml": "s: app\n",
        "environments/staging/db.yaml": "s: db\n",
        "environments/production/app.yaml": "p: app\n",
        "environments/production/db.yaml": "p: db\n",
    }
    proc, target = go(tmp_path, {
        "consolidate_envs": {"type": "relocate_files", "scope": "file",
                             "source_pattern": "environments/$env/*.yaml",
                             "destination": "configs/${env}/"}}, files)
    assert_ok(proc)
    assert events(proc.stdout) == [
        moved("environments/production/app.yaml", "configs/production/app.yaml"),
        moved("environments/production/db.yaml", "configs/production/db.yaml"),
        moved("environments/staging/app.yaml", "configs/staging/app.yaml"),
        moved("environments/staging/db.yaml", "configs/staging/db.yaml"),
    ]
    for rel, content in files.items():
        new = rel.replace("environments/", "configs/", 1)
        assert (target / new).read_text(encoding="utf-8") == content
        assert not (target / rel).exists()


def test_relocate_collision_existing_destination_is_atomic(tmp_path):
    rules_path, target, _ = setup(tmp_path, {
        "consolidate_envs": {"type": "relocate_files", "scope": "file",
                             "source_pattern": "environments/$env/*.yaml",
                             "destination": "configs/${env}/"}},
        {"environments/a/app.yaml": "x: 1\n",
         "environments/b/app.yaml": "x: 2\n",
         "configs/b/app.yaml": "x: 3\n"})
    before = snapshot(target)
    proc = run(rules_path, target)
    assert_err(proc, "Error: destination already exists: configs/b/app.yaml")
    assert snapshot(target) == before


# --------------------------------------------------------------------------
# scope / defaults
# --------------------------------------------------------------------------

def test_rule_without_scope_is_content_rule(tmp_path):
    proc, target = go(tmp_path, {
        "r": {"type": "replace_value", "key": "a", "value": 2}},
        {"x.yaml": "a: 1\n"})
    assert_ok(proc)
    assert events(proc.stdout) == [
        {"event": "file_updated", "file": "x.yaml", "rules_applied": ["r"]}]


def test_file_rules_in_lexicographic_order(tmp_path):
    proc, target = go(tmp_path, {
        "b_second": {"type": "path_rename", "scope": "file",
                     "path_pattern": "mid/$n.yaml", "new_path": "final/${n}.yaml"},
        "a_first": {"type": "path_rename", "scope": "file",
                    "path_pattern": "start/$n.yaml", "new_path": "mid/${n}.yaml"},
    }, {"start/app.yaml": "k: v\n"})
    assert_ok(proc)
    assert events(proc.stdout) == [
        moved("start/app.yaml", "mid/app.yaml"),
        moved("mid/app.yaml", "final/app.yaml"),
    ]
    assert yaml_file(target / "final/app.yaml") == {"k": "v"}


# --------------------------------------------------------------------------
# inheritance reference updates
# --------------------------------------------------------------------------

def test_example5_referenced_file_moves(tmp_path):
    proc, target = go(tmp_path, {
        "move_base_configs": {"type": "relocate_files", "scope": "file",
                              "source_pattern": "base.yaml",
                              "destination": "common/"}},
        {"base.yaml": "timeout: 30\nregion: us-west-2\n",
         "app.yaml": "extends: base.yaml\napp: myapp\n"},
        inheritance=YAML_INH)
    assert_ok(proc)
    evs = events(proc.stdout)
    tail = [e for e in evs if e.get("event") == "file_relocated"
            or e.get("reason") == "inheritance_reference_update"]
    assert tail == [moved("base.yaml", "common/base.yaml"), ref_update("app.yaml")]
    # reference updates come after relocations
    assert evs[-2:] == tail
    assert yaml_file(target / "app.yaml")["extends"] == "common/base.yaml"
    assert yaml_file(target / "app.yaml")["app"] == "myapp"
    assert yaml_file(target / "common/base.yaml") == {"timeout": 30,
                                                      "region": "us-west-2"}
    assert not (target / "base.yaml").exists()


def test_example9_referencing_file_moves(tmp_path):
    proc, target = go(tmp_path, {
        "add_environment": {"type": "merge_data", "data": {"environment": "production"}},
        "move_to_deploy": {"type": "content_rename", "scope": "file",
                           "file_pattern": "*.yaml",
                           "variables": {"env": "environment"},
                           "new_path": "deploy/${env}.yaml"}},
        {"base.yaml": "timeout: 30\n",
         "app.yaml": "extends: base.yaml\napp: myapp\n"},
        inheritance=YAML_INH)
    assert_ok(proc)
    assert events(proc.stdout) == [
        {"event": "file_updated", "file": "app.yaml", "rules_applied": ["add_environment"]},
        moved("app.yaml", "deploy/production.yaml"),
        ref_update("deploy/production.yaml"),
    ]
    assert yaml_file(target / "deploy/production.yaml") == {
        "extends": "../base.yaml", "app": "myapp", "timeout": 30,
        "environment": "production"}
    assert yaml_file(target / "base.yaml") == {"timeout": 30}
    assert not (target / "app.yaml").exists()


def test_referencing_file_moves_without_content_rules(tmp_path):
    proc, target = go(tmp_path, {
        "mv": {"type": "path_rename", "scope": "file",
               "path_pattern": "apps/$n.yaml", "new_path": "deploy/prod/${n}.yaml"}},
        {"shared/base.yaml": "timeout: 30\n",
         "apps/web.yaml": "extends: ../shared/base.yaml\nname: web\n"},
        inheritance=YAML_INH)
    assert_ok(proc)
    evs = events(proc.stdout)
    assert moved("apps/web.yaml", "deploy/prod/web.yaml") in evs
    assert evs[-1] == ref_update("deploy/prod/web.yaml")
    assert evs.index(moved("apps/web.yaml", "deploy/prod/web.yaml")) < len(evs) - 1
    data = yaml_file(target / "deploy/prod/web.yaml")
    assert data["extends"] == "../../shared/base.yaml"
    assert data["name"] == "web"


def test_json_reference_update_when_parent_moves(tmp_path):
    proc, target = go(tmp_path, {
        "mv": {"type": "relocate_files", "scope": "file",
               "source_pattern": "base.json", "destination": "common/"}},
        {"base.json": '{"timeout": 30}\n',
         "sub/app.json": '{"extends": "../base.json", "app": "x"}\n'},
        inheritance={"json": {"pattern": "extends"}})
    assert_ok(proc)
    evs = events(proc.stdout)
    assert moved("base.json", "common/base.json") in evs
    assert evs[-1] == ref_update("sub/app.json")
    data = json.loads((target / "sub/app.json").read_text(encoding="utf-8"))
    assert data["extends"] == "../common/base.json"
    assert data["app"] == "x"


def test_no_reference_update_when_paths_unaffected(tmp_path):
    proc, target = go(tmp_path, {
        "mv": {"type": "path_rename", "scope": "file",
               "path_pattern": "other/$n.yaml", "new_path": "elsewhere/${n}.yaml"}},
        {"base.yaml": "timeout: 30\n",
         "app.yaml": "extends: base.yaml\napp: myapp\n",
         "other/x.yaml": "k: 1\n"},
        inheritance=YAML_INH)
    assert_ok(proc)
    evs = events(proc.stdout)
    assert moved("other/x.yaml", "elsewhere/x.yaml") in evs
    assert not any(e.get("reason") == "inheritance_reference_update" for e in evs)
    assert yaml_file(target / "app.yaml")["extends"] == "base.yaml"
