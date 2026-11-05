"""Acceptance tests for checkpoint 4: file relocation rules."""

import json
import subprocess
import sys
import textwrap

import pytest

from conftest import MIGRATE, load_yaml


def dedent(s):
    return textwrap.dedent(s).lstrip("\n")


def upd(file, rules):
    return {"event": "file_updated", "file": file, "rules_applied": rules}


def rel(src, dst):
    return {"event": "file_relocated", "from": src, "to": dst}


def ref_upd(file):
    return {"event": "file_updated", "file": file, "rules_applied": [],
            "reason": "inheritance_reference_update"}


class Res:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    @property
    def events(self):
        return [json.loads(l) for l in self.stdout.splitlines() if l.strip()]

    @property
    def output(self):
        return self.stdout + self.stderr


@pytest.fixture
def run4(tmp_path):
    def _go(rules, files, inheritance=None):
        target = tmp_path / "target"
        target.mkdir(exist_ok=True)
        for r, content in files.items():
            p = target / r
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
        (tmp_path / "rules.json").write_text(json.dumps(rules), encoding="utf-8")
        args = ["rules.json", "target"]
        if inheritance is not None:
            (tmp_path / "inheritance.json").write_text(json.dumps(inheritance),
                                                       encoding="utf-8")
            args += ["--inheritance", "inheritance.json"]
        proc = subprocess.run([sys.executable, str(MIGRATE), *args], cwd=str(tmp_path),
                              capture_output=True, text=True, timeout=60)
        return Res(proc), target

    return _go


def tree(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


# ------------------------------------------------------------- path_rename


def test_example1_path_rename(run4):
    rules = {"flatten_service_configs": {
        "type": "path_rename", "scope": "file",
        "path_pattern": "services/$name/config.yaml",
        "new_path": "configs/$name.yaml"}}
    files = {"services/api/config.yaml": "port: 1\n",
             "services/worker/config.yaml": "port: 2\n"}
    res, t = run4(rules, files)
    assert res.returncode == 0, res.stderr
    assert res.events == [
        rel("services/api/config.yaml", "configs/api.yaml"),
        rel("services/worker/config.yaml", "configs/worker.yaml"),
    ]
    assert tree(t) == ["configs/api.yaml", "configs/worker.yaml"]
    assert (t / "configs/api.yaml").read_text() == "port: 1\n"
    assert (t / "configs/worker.yaml").read_text() == "port: 2\n"


def test_path_rename_braced_variable_and_non_matching_untouched(run4):
    rules = {"r": {"type": "path_rename", "scope": "file",
                   "path_pattern": "services/$name/config.yaml",
                   "new_path": "out/${name}-cfg.yaml"}}
    files = {"services/api/config.yaml": "a: 1\n",
             "services/api/other.yaml": "b: 2\n",
             "services/api/deep/config.yaml": "c: 3\n"}
    res, t = run4(rules, files)
    assert res.returncode == 0, res.stderr
    assert res.events == [rel("services/api/config.yaml", "out/api-cfg.yaml")]
    assert tree(t) == ["out/api-cfg.yaml", "services/api/deep/config.yaml",
                       "services/api/other.yaml"]


def test_path_rename_preserves_json_content_exactly(run4):
    content = '{\n    "b": 1,\n    "a": [1, 2]\n}\n'
    rules = {"r": {"type": "path_rename", "scope": "file",
                   "path_pattern": "old/$n.json", "new_path": "new/sub/${n}.json"}}
    res, t = run4(rules, {"old/x.json": content})
    assert res.returncode == 0, res.stderr
    assert res.events == [rel("old/x.json", "new/sub/x.json")]
    assert (t / "new/sub/x.json").read_text() == content
    assert not (t / "old/x.json").exists()


def test_example7_wildcard_collision_is_atomic(run4):
    rules = {"flatten_structure": {
        "type": "path_rename", "scope": "file",
        "path_pattern": "services/*/deploy/$env.yaml",
        "new_path": "deployments/${env}.yaml"}}
    files = {"services/api/deploy/staging.yaml": "a: 1\n",
             "services/api/deploy/production.yaml": "a: 2\n",
             "services/worker/deploy/staging.yaml": "a: 3\n",
             "services/worker/deploy/production.yaml": "a: 4\n"}
    res, t = run4(rules, files)
    assert res.returncode == 1
    assert "Error: destination already exists: deployments/" in res.output
    assert sorted(files) == tree(t)
    assert not any(e.get("event") == "file_relocated" for e in res.events)


def test_wildcard_path_rename_without_collision(run4):
    rules = {"r": {"type": "path_rename", "scope": "file",
                   "path_pattern": "services/*/deploy/$env.yaml",
                   "new_path": "deployments/${env}.yaml"}}
    files = {"services/api/deploy/staging.yaml": "a: 1\n",
             "services/api/deploy/production.yaml": "a: 2\n"}
    res, t = run4(rules, files)
    assert res.returncode == 0, res.stderr
    assert res.events == [
        rel("services/api/deploy/production.yaml", "deployments/production.yaml"),
        rel("services/api/deploy/staging.yaml", "deployments/staging.yaml"),
    ]
    assert tree(t) == ["deployments/production.yaml", "deployments/staging.yaml"]


def test_collision_with_existing_file(run4):
    rules = {"r": {"type": "path_rename", "scope": "file",
                   "path_pattern": "services/$name/config.yaml",
                   "new_path": "configs/$name.yaml"}}
    files = {"services/api/config.yaml": "new: 1\n",
             "services/web/config.yaml": "new: 2\n",
             "configs/api.yaml": "old: 1\n"}
    res, t = run4(rules, files)
    assert res.returncode == 1
    assert "Error: destination already exists: configs/api.yaml" in res.output
    assert (t / "configs/api.yaml").read_text() == "old: 1\n"
    assert (t / "services/web/config.yaml").read_text() == "new: 2\n"
    assert not (t / "configs/web.yaml").exists()


# ---------------------------------------------------------- content_rename


def test_example2_content_rename(run4):
    rules = {"name_by_service": {
        "type": "content_rename", "scope": "file",
        "file_pattern": "services/*/config.yaml",
        "variables": {"svc": "service.name"}, "new_path": "${svc}.yaml"}}
    a = "service:\n  name: api-gateway\n  port: 8080\n"
    w = "service:\n  name: background-worker\n  port: 8081\n"
    res, t = run4(rules, {"services/api/config.yaml": a, "services/worker/config.yaml": w})
    assert res.returncode == 0, res.stderr
    assert res.events == [
        rel("services/api/config.yaml", "services/api/api-gateway.yaml"),
        rel("services/worker/config.yaml", "services/worker/background-worker.yaml"),
    ]
    assert tree(t) == ["services/api/api-gateway.yaml",
                       "services/worker/background-worker.yaml"]
    assert (t / "services/api/api-gateway.yaml").read_text() == a


def test_example6_multi_variable_content_rename(run4):
    rules = {"descriptive_names": {
        "type": "content_rename", "scope": "file", "file_pattern": "*.yaml",
        "variables": {"svc": "service.name", "env": "environment"},
        "new_path": "${svc}.${env}.yaml"}}
    content = "service:\n  name: api\nenvironment: staging\nport: 8080\n"
    res, t = run4(rules, {"config.yaml": content})
    assert res.returncode == 0, res.stderr
    assert res.events == [rel("config.yaml", "api.staging.yaml")]
    assert tree(t) == ["api.staging.yaml"]
    assert load_yaml((t / "api.staging.yaml").read_text()) == {
        "service": {"name": "api"}, "environment": "staging", "port": 8080}


def test_example8_content_rename_into_subdirectories(run4):
    rules = {"organize_by_region": {
        "type": "content_rename", "scope": "file", "file_pattern": "services/*.yaml",
        "variables": {"region": "aws.region", "name": "service.name"},
        "new_path": "${region}/${name}.yaml"}}
    files = {"services/app.yaml": "service:\n  name: api\naws:\n  region: us-west-2\n",
             "services/worker.yaml": "service:\n  name: worker\naws:\n  region: eu-west-1\n"}
    res, t = run4(rules, files)
    assert res.returncode == 0, res.stderr
    assert res.events == [
        rel("services/app.yaml", "services/us-west-2/api.yaml"),
        rel("services/worker.yaml", "services/eu-west-1/worker.yaml"),
    ]
    assert tree(t) == ["services/eu-west-1/worker.yaml", "services/us-west-2/api.yaml"]


def test_content_rename_skips_file_with_missing_variable(run4):
    rules = {"r": {"type": "content_rename", "scope": "file", "file_pattern": "*.yaml",
                   "variables": {"svc": "service.name", "env": "environment"},
                   "new_path": "${svc}-${env}.yaml"}}
    files = {"a.yaml": "service:\n  name: api\nenvironment: prod\n",
             "b.yaml": "service:\n  name: web\n"}
    res, t = run4(rules, files)
    assert res.returncode == 0, res.stderr
    assert res.events == [rel("a.yaml", "api-prod.yaml")]
    assert tree(t) == ["api-prod.yaml", "b.yaml"]


def test_content_rename_star_glob_does_not_recurse(run4):
    rules = {"r": {"type": "content_rename", "scope": "file", "file_pattern": "*.yaml",
                   "variables": {"n": "name"}, "new_path": "${n}.yaml"}}
    files = {"top.yaml": "name: one\n", "sub/deep.yaml": "name: two\n"}
    res, t = run4(rules, files)
    assert res.returncode == 0, res.stderr
    assert res.events == [rel("top.yaml", "one.yaml")]
    assert tree(t) == ["one.yaml", "sub/deep.yaml"]


def test_content_rename_double_star_glob_recurses(run4):
    rules = {"r": {"type": "content_rename", "scope": "file",
                   "file_pattern": "services/**/*.json",
                   "variables": {"n": "name"}, "new_path": "${n}.json"}}
    files = {"services/a/x.json": '{"name": "alpha"}',
             "services/b/c/y.json": '{"name": "beta"}',
             "other/z.json": '{"name": "gamma"}'}
    res, t = run4(rules, files)
    assert res.returncode == 0, res.stderr
    assert res.events == [
        rel("services/a/x.json", "services/a/alpha.json"),
        rel("services/b/c/y.json", "services/b/c/beta.json"),
    ]
    assert tree(t) == ["other/z.json", "services/a/alpha.json", "services/b/c/beta.json"]


def test_content_rename_collision_error(run4):
    rules = {"r": {"type": "content_rename", "scope": "file", "file_pattern": "*.yaml",
                   "variables": {"n": "name"}, "new_path": "out/${n}.yaml"}}
    files = {"a.yaml": "name: same\n", "b.yaml": "name: same\n"}
    res, t = run4(rules, files)
    assert res.returncode == 1
    assert "Error: destination already exists: out/same.yaml" in res.output
    assert tree(t) == ["a.yaml", "b.yaml"]


def test_invalid_glob_pattern_error(run4):
    rules = {"rename_services": {"type": "content_rename", "scope": "file",
                                 "file_pattern": "*.{yaml",
                                 "variables": {"n": "name"}, "new_path": "${n}.yaml"}}
    res, t = run4(rules, {"a.yaml": "name: x\n"})
    assert res.returncode == 1
    assert "Error: invalid file pattern in rule 'rename_services': *.{yaml" in res.output
    assert tree(t) == ["a.yaml"]


# ---------------------------------------------------------- relocate_files


def test_example3_bulk_relocation(run4):
    rules = {"consolidate_envs": {"type": "relocate_files", "scope": "file",
                                  "source_pattern": "environments/$env/*.yaml",
                                  "destination": "configs/${env}/"}}
    files = {f"environments/{e}/{n}.yaml": f"{e}: {n}\n"
             for e in ("staging", "production") for n in ("app", "db")}
    res, t = run4(rules, files)
    assert res.returncode == 0, res.stderr
    assert res.events == [
        rel("environments/production/app.yaml", "configs/production/app.yaml"),
        rel("environments/production/db.yaml", "configs/production/db.yaml"),
        rel("environments/staging/app.yaml", "configs/staging/app.yaml"),
        rel("environments/staging/db.yaml", "configs/staging/db.yaml"),
    ]
    assert tree(t) == ["configs/production/app.yaml", "configs/production/db.yaml",
                       "configs/staging/app.yaml", "configs/staging/db.yaml"]
    assert (t / "configs/staging/db.yaml").read_text() == "staging: db\n"


def test_relocate_literal_source(run4):
    rules = {"r": {"type": "relocate_files", "scope": "file",
                   "source_pattern": "base.yaml", "destination": "common/"}}
    res, t = run4(rules, {"base.yaml": "timeout: 30\n", "other.yaml": "x: 1\n"})
    assert res.returncode == 0, res.stderr
    assert res.events == [rel("base.yaml", "common/base.yaml")]
    assert tree(t) == ["common/base.yaml", "other.yaml"]


def test_relocate_collision_is_atomic(run4):
    rules = {"r": {"type": "relocate_files", "scope": "file",
                   "source_pattern": "environments/*/*.yaml", "destination": "all/"}}
    files = {"environments/a/app.yaml": "a: 1\n", "environments/a/z.yaml": "z: 1\n",
             "environments/b/app.yaml": "a: 2\n"}
    res, t = run4(rules, files)
    assert res.returncode == 1
    assert "Error: destination already exists: all/app.yaml" in res.output
    assert tree(t) == sorted(files)


# ------------------------------------------------------- combined / phases


def test_example4_content_transform_then_relocation(run4):
    rules = {"set_production": {"type": "replace_value", "key": "environment",
                                "value": "production"},
             "rename_configs": {"type": "path_rename", "scope": "file",
                                "path_pattern": "temp/*.yaml",
                                "new_path": "configs/*.yaml"}}
    res, t = run4(rules, {"temp/app.yaml": "app: myapp\nenvironment: development\n"})
    assert res.returncode == 0, res.stderr
    assert res.events == [upd("temp/app.yaml", ["set_production"]),
                          rel("temp/app.yaml", "configs/app.yaml")]
    assert tree(t) == ["configs/app.yaml"]
    assert (t / "configs/app.yaml").read_text() == "app: myapp\nenvironment: production\n"


def test_relocation_sees_transformed_content(run4):
    rules = {"a_set": {"type": "replace_value", "key": "name", "value": "renamed"},
             "b_move": {"type": "content_rename", "scope": "file", "file_pattern": "*.json",
                        "variables": {"n": "name"}, "new_path": "${n}.json"}}
    res, t = run4(rules, {"orig.json": '{"name": "orig"}'})
    assert res.returncode == 0, res.stderr
    assert res.events == [upd("orig.json", ["a_set"]), rel("orig.json", "renamed.json")]
    assert json.loads((t / "renamed.json").read_text()) == {"name": "renamed"}


def test_file_scope_rules_not_listed_in_rules_applied(run4):
    rules = {"m": {"type": "merge_data", "data": {"x": 1}},
             "mv": {"type": "relocate_files", "scope": "file",
                    "source_pattern": "a.json", "destination": "d/"}}
    res, t = run4(rules, {"a.json": "{}", "b.json": "{}"})
    assert res.returncode == 0, res.stderr
    assert res.events == [upd("a.json", ["m"]), upd("b.json", ["m"]),
                          rel("a.json", "d/a.json")]
    assert json.loads((t / "d/a.json").read_text()) == {"x": 1}


def test_no_file_rules_behaves_as_before(run4):
    rules = {"r": {"type": "replace_value", "key": "a", "value": 2}}
    res, t = run4(rules, {"x.yaml": "a: 1\n"})
    assert res.returncode == 0, res.stderr
    assert res.events == [upd("x.yaml", ["r"])]
    assert tree(t) == ["x.yaml"]


# ------------------------------------------------- inheritance references


INH = {"yaml": {"pattern": "extends"}}


def test_example5_referenced_file_moves(run4):
    rules = {"move_base_configs": {"type": "relocate_files", "scope": "file",
                                   "source_pattern": "base.yaml",
                                   "destination": "common/"}}
    files = {"base.yaml": "timeout: 30\nregion: us-west-2\n",
             "app.yaml": "extends: base.yaml\napp: myapp\n"}
    res, t = run4(rules, files, inheritance=INH)
    assert res.returncode == 0, res.stderr
    assert tree(t) == ["app.yaml", "common/base.yaml"]
    data = load_yaml((t / "app.yaml").read_text())
    assert data["extends"] == "common/base.yaml"
    assert data["app"] == "myapp"
    assert res.events[-2:] == [rel("base.yaml", "common/base.yaml"), ref_upd("app.yaml")]


def test_referencing_file_moves_into_subdirectory(run4):
    rules = {"mv": {"type": "relocate_files", "scope": "file",
                    "source_pattern": "app.yaml", "destination": "deploy/"}}
    files = {"base.yaml": "timeout: 30\n",
             "app.yaml": "extends: base.yaml\napp: myapp\n"}
    res, t = run4(rules, files, inheritance=INH)
    assert res.returncode == 0, res.stderr
    assert tree(t) == ["base.yaml", "deploy/app.yaml"]
    data = load_yaml((t / "deploy/app.yaml").read_text())
    assert data["extends"] == "../base.yaml"
    assert data["app"] == "myapp"
    assert res.events[-2:] == [rel("app.yaml", "deploy/app.yaml"),
                               ref_upd("deploy/app.yaml")]


def test_example9_multi_phase(run4):
    rules = {"add_environment": {"type": "merge_data", "glob": "app.yaml",
                                 "data": {"environment": "production"}},
             "move_to_deploy": {"type": "content_rename", "scope": "file",
                                "file_pattern": "app.yaml",
                                "variables": {"env": "environment"},
                                "new_path": "deploy/${env}.yaml"}}
    files = {"base.yaml": "timeout: 30\n",
             "app.yaml": "extends: base.yaml\napp: myapp\n"}
    res, t = run4(rules, files, inheritance=INH)
    assert res.returncode == 0, res.stderr
    assert tree(t) == ["base.yaml", "deploy/production.yaml"]
    assert load_yaml((t / "deploy/production.yaml").read_text()) == {
        "extends": "../base.yaml", "app": "myapp", "timeout": 30,
        "environment": "production"}
    assert res.events == [upd("app.yaml", ["add_environment"]),
                          rel("app.yaml", "deploy/production.yaml"),
                          ref_upd("deploy/production.yaml")]


def test_no_reference_update_when_relative_path_unchanged(run4):
    rules = {"mv": {"type": "relocate_files", "scope": "file",
                    "source_pattern": "*.yaml", "destination": "all/"}}
    files = {"base.yaml": "timeout: 30\n",
             "app.yaml": "extends: base.yaml\napp: myapp\n"}
    res, t = run4(rules, files, inheritance=INH)
    assert res.returncode == 0, res.stderr
    assert tree(t) == ["all/app.yaml", "all/base.yaml"]
    assert load_yaml((t / "all/app.yaml").read_text())["extends"] == "base.yaml"
    assert not any(e.get("reason") == "inheritance_reference_update" for e in res.events)
