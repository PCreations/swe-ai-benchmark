"""Acceptance tests for checkpoint 4: file relocation rules."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MIGRATE = ROOT / "migrate.py"


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    @property
    def events(self):
        return [json.loads(line) for line in self.stdout.splitlines() if line.strip()]


def run(rules_path, target_dir, inheritance_path=None):
    cmd = [sys.executable, str(MIGRATE), str(rules_path), str(target_dir)]
    if inheritance_path is not None:
        cmd += ["--inheritance", str(inheritance_path)]
    proc = subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT, timeout=60)
    return Result(proc)


def load_yaml(path):
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def tree(root):
    return sorted(
        p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()
    )


@pytest.fixture
def ws(tmp_path):
    configs = tmp_path / "configs"
    configs.mkdir()

    class W:
        dir = configs

        @staticmethod
        def write(rel, content):
            p = configs / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
            return p

        @staticmethod
        def rules(rules):
            p = tmp_path / "rules.json"
            p.write_text(json.dumps(rules), encoding="utf-8")
            return p

        @staticmethod
        def inheritance(cfg):
            p = tmp_path / "inheritance.json"
            p.write_text(json.dumps(cfg), encoding="utf-8")
            return p

    return W


def relocated(src, dst):
    return {"event": "file_relocated", "from": src, "to": dst}


def strip_inheritance_only(events):
    """Drop phase-1 inheritance-only events (checkpoint 3 behaviour, which the
    checkpoint 4 spec examples omit), keeping everything else in order."""
    return [
        e
        for e in events
        if not (
            e.get("event") == "file_updated"
            and e.get("rules_applied") == []
            and "reason" not in e
        )
    ]


def ref_update(f):
    return {
        "event": "file_updated",
        "file": f,
        "rules_applied": [],
        "reason": "inheritance_reference_update",
    }


# ---------------------------------------------------------------- path_rename


def test_path_rename_flatten_services(ws):
    api = "service:\n  name: api\n  port: 8080\n"
    worker = "service:\n  name: worker\n  port: 8081\n"
    ws.write("services/api/config.yaml", api)
    ws.write("services/worker/config.yaml", worker)
    rules = ws.rules(
        {
            "flatten_service_configs": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "services/$name/config.yaml",
                "new_path": "configs/${name}.yaml",
            }
        }
    )
    r = run(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        relocated("services/api/config.yaml", "configs/api.yaml"),
        relocated("services/worker/config.yaml", "configs/worker.yaml"),
    ]
    assert tree(ws.dir) == ["configs/api.yaml", "configs/worker.yaml"]
    # content preserved byte-for-byte
    assert (ws.dir / "configs/api.yaml").read_text(encoding="utf-8") == api
    assert (ws.dir / "configs/worker.yaml").read_text(encoding="utf-8") == worker


def test_path_rename_dollar_variable_without_braces_in_new_path(ws):
    ws.write("services/api/config.yaml", "a: 1\n")
    rules = ws.rules(
        {
            "r": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "services/$name/config.yaml",
                "new_path": "configs/$name.yaml",
            }
        }
    )
    r = run(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert r.events == [relocated("services/api/config.yaml", "configs/api.yaml")]
    assert tree(ws.dir) == ["configs/api.yaml"]


def test_path_rename_preserves_json_content_and_ignores_non_matching(ws):
    content = '{\n  "name": "x",\n  "port": 1\n}\n'
    ws.write("services/api/config.json", content)
    ws.write("other/config.json", '{"a": 1}\n')
    rules = ws.rules(
        {
            "r": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "services/$name/config.json",
                "new_path": "flat/${name}.json",
            }
        }
    )
    r = run(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert r.events == [relocated("services/api/config.json", "flat/api.json")]
    assert tree(ws.dir) == ["flat/api.json", "other/config.json"]
    assert (ws.dir / "flat/api.json").read_text(encoding="utf-8") == content


def test_path_rename_collision_between_moved_files_is_atomic(ws):
    for svc in ("api", "worker"):
        for env in ("staging", "production"):
            ws.write(f"services/{svc}/deploy/{env}.yaml", f"svc: {svc}\nenv: {env}\n")
    before = tree(ws.dir)
    rules = ws.rules(
        {
            "flatten_structure": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "services/*/deploy/$env.yaml",
                "new_path": "deployments/${env}.yaml",
            }
        }
    )
    r = run(rules, ws.dir)
    assert r.returncode != 0
    assert "Error: destination already exists: deployments/" in r.stderr
    assert r.events == []
    assert tree(ws.dir) == before


def test_path_rename_collision_with_existing_file(ws):
    ws.write("services/api/config.yaml", "a: 1\n")
    ws.write("services/worker/config.yaml", "b: 2\n")
    ws.write("configs/api.yaml", "existing: true\n")
    before = tree(ws.dir)
    rules = ws.rules(
        {
            "r": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "services/$name/config.yaml",
                "new_path": "configs/${name}.yaml",
            }
        }
    )
    r = run(rules, ws.dir)
    assert r.returncode != 0
    assert "Error: destination already exists: configs/api.yaml" in r.stderr
    assert r.events == []
    # no file was moved, not even the non-colliding worker config
    assert tree(ws.dir) == before
    assert (ws.dir / "configs/api.yaml").read_text(encoding="utf-8") == "existing: true\n"


# -------------------------------------------------------------- content_rename


def test_content_rename_in_current_directory(ws):
    ws.write("services/api/config.yaml", "service:\n  name: api-gateway\n  port: 8080\n")
    ws.write("services/worker/config.yaml", "service:\n  name: background-worker\n  port: 8081\n")
    rules = ws.rules(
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
    r = run(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        relocated("services/api/config.yaml", "services/api/api-gateway.yaml"),
        relocated("services/worker/config.yaml", "services/worker/background-worker.yaml"),
    ]
    assert tree(ws.dir) == [
        "services/api/api-gateway.yaml",
        "services/worker/background-worker.yaml",
    ]
    assert load_yaml(ws.dir / "services/api/api-gateway.yaml") == {
        "service": {"name": "api-gateway", "port": 8080}
    }


def test_content_rename_multi_variable(ws):
    ws.write("config.yaml", "service:\n  name: api\nenvironment: staging\nport: 8080\n")
    rules = ws.rules(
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
    r = run(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert r.events == [relocated("config.yaml", "api.staging.yaml")]
    assert tree(ws.dir) == ["api.staging.yaml"]


def test_content_rename_creates_subdirectories(ws):
    ws.write("services/app.yaml", "service:\n  name: api\naws:\n  region: us-west-2\n")
    ws.write("services/worker.yaml", "service:\n  name: worker\naws:\n  region: eu-west-1\n")
    rules = ws.rules(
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
    r = run(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        relocated("services/app.yaml", "services/us-west-2/api.yaml"),
        relocated("services/worker.yaml", "services/eu-west-1/worker.yaml"),
    ]
    assert tree(ws.dir) == ["services/eu-west-1/worker.yaml", "services/us-west-2/api.yaml"]


def test_content_rename_skips_files_missing_variable(ws):
    ws.write("a.yaml", "service:\n  name: alpha\n")
    ws.write("b.yaml", "other: 1\n")
    ws.write("c.yaml", "service:\n  port: 1\n")
    rules = ws.rules(
        {
            "r": {
                "type": "content_rename",
                "scope": "file",
                "file_pattern": "*.yaml",
                "variables": {"svc": "service.name"},
                "new_path": "svc-${svc}.yaml",
            }
        }
    )
    r = run(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert r.events == [relocated("a.yaml", "svc-alpha.yaml")]
    assert tree(ws.dir) == ["b.yaml", "c.yaml", "svc-alpha.yaml"]


def test_content_rename_file_pattern_star_is_single_component(ws):
    ws.write("top.yaml", "service:\n  name: top\n")
    ws.write("sub/nested.yaml", "service:\n  name: nested\n")
    ws.write("other.json", '{"service": {"name": "js"}}\n')
    rules = ws.rules(
        {
            "r": {
                "type": "content_rename",
                "scope": "file",
                "file_pattern": "*.yaml",
                "variables": {"svc": "service.name"},
                "new_path": "renamed-${svc}.yaml",
            }
        }
    )
    r = run(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert r.events == [relocated("top.yaml", "renamed-top.yaml")]
    assert tree(ws.dir) == ["other.json", "renamed-top.yaml", "sub/nested.yaml"]


def test_content_rename_double_star_is_recursive(ws):
    ws.write("services/a/b/conf.json", '{"service": {"name": "deep"}}\n')
    ws.write("services/top.json", '{"service": {"name": "shallow"}}\n')
    ws.write("elsewhere/x.json", '{"service": {"name": "no"}}\n')
    rules = ws.rules(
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
    r = run(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    events = r.events
    assert relocated("services/a/b/conf.json", "services/a/b/deep.json") in events
    assert all(e["from"] != "elsewhere/x.json" for e in events)
    assert "services/a/b/deep.json" in tree(ws.dir)
    assert "elsewhere/x.json" in tree(ws.dir)


def test_content_rename_collision(ws):
    ws.write("a.yaml", "env: prod\n")
    ws.write("b.yaml", "env: prod\n")
    before = tree(ws.dir)
    rules = ws.rules(
        {
            "r": {
                "type": "content_rename",
                "scope": "file",
                "file_pattern": "*.yaml",
                "variables": {"e": "env"},
                "new_path": "out/${e}.yaml",
            }
        }
    )
    r = run(rules, ws.dir)
    assert r.returncode != 0
    assert "Error: destination already exists: out/prod.yaml" in r.stderr
    assert r.events == []
    assert tree(ws.dir) == before


def test_invalid_file_pattern_error(ws):
    ws.write("a.yaml", "x: 1\n")
    rules = ws.rules(
        {
            "rename_services": {
                "type": "content_rename",
                "scope": "file",
                "file_pattern": "*.{yaml",
                "variables": {"x": "x"},
                "new_path": "${x}.yaml",
            }
        }
    )
    r = run(rules, ws.dir)
    assert r.returncode != 0
    assert "Error: invalid file pattern in rule 'rename_services': *.{yaml" in r.stderr
    assert r.events == []
    assert tree(ws.dir) == ["a.yaml"]


# ------------------------------------------------------------- relocate_files


def test_relocate_files_bulk(ws):
    for env in ("staging", "production"):
        ws.write(f"environments/{env}/app.yaml", f"app: x\nenv: {env}\n")
        ws.write(f"environments/{env}/db.yaml", f"db: y\nenv: {env}\n")
    rules = ws.rules(
        {
            "consolidate_envs": {
                "type": "relocate_files",
                "scope": "file",
                "source_pattern": "environments/$env/*.yaml",
                "destination": "configs/${env}/",
            }
        }
    )
    r = run(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        relocated("environments/production/app.yaml", "configs/production/app.yaml"),
        relocated("environments/production/db.yaml", "configs/production/db.yaml"),
        relocated("environments/staging/app.yaml", "configs/staging/app.yaml"),
        relocated("environments/staging/db.yaml", "configs/staging/db.yaml"),
    ]
    assert tree(ws.dir) == [
        "configs/production/app.yaml",
        "configs/production/db.yaml",
        "configs/staging/app.yaml",
        "configs/staging/db.yaml",
    ]
    assert (ws.dir / "configs/staging/db.yaml").read_text(encoding="utf-8") == "db: y\nenv: staging\n"


def test_relocate_files_collision_atomic(ws):
    ws.write("a/app.yaml", "x: 1\n")
    ws.write("b/app.yaml", "x: 2\n")
    ws.write("a/other.yaml", "x: 3\n")
    before = tree(ws.dir)
    rules = ws.rules(
        {
            "r": {
                "type": "relocate_files",
                "scope": "file",
                "source_pattern": "*/*.yaml",
                "destination": "merged/",
            }
        }
    )
    r = run(rules, ws.dir)
    assert r.returncode != 0
    assert "Error: destination already exists: merged/app.yaml" in r.stderr
    assert r.events == []
    assert tree(ws.dir) == before


# ------------------------------------------------------- combined / ordering


def test_content_transform_then_relocation(ws):
    ws.write("temp/app.yaml", "app: myapp\nenvironment: development\n")
    rules = ws.rules(
        {
            "set_production": {
                "type": "replace_value",
                "key": "environment",
                "value": "production",
            },
            "rename_configs": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "temp/$f.yaml",
                "new_path": "configs/${f}.yaml",
            },
        }
    )
    r = run(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "file_updated", "file": "temp/app.yaml", "rules_applied": ["set_production"]},
        relocated("temp/app.yaml", "configs/app.yaml"),
    ]
    assert tree(ws.dir) == ["configs/app.yaml"]
    assert load_yaml(ws.dir / "configs/app.yaml") == {"app": "myapp", "environment": "production"}


def test_spec_example_wildcard_in_new_path(ws):
    ws.write("temp/app.yaml", "app: myapp\nenvironment: development\n")
    rules = ws.rules(
        {
            "set_production": {
                "type": "replace_value",
                "key": "environment",
                "value": "production",
            },
            "rename_configs": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "temp/*.yaml",
                "new_path": "configs/*.yaml",
            },
        }
    )
    r = run(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "file_updated", "file": "temp/app.yaml", "rules_applied": ["set_production"]},
        relocated("temp/app.yaml", "configs/app.yaml"),
    ]
    assert load_yaml(ws.dir / "configs/app.yaml") == {"app": "myapp", "environment": "production"}


def test_content_rename_uses_transformed_content(ws):
    ws.write("app.yaml", "name: svc\nenvironment: development\n")
    rules = ws.rules(
        {
            "a_set_env": {"type": "replace_value", "key": "environment", "value": "production"},
            "b_rename": {
                "type": "content_rename",
                "scope": "file",
                "file_pattern": "*.yaml",
                "variables": {"n": "name", "e": "environment"},
                "new_path": "${n}-${e}.yaml",
            },
        }
    )
    r = run(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "file_updated", "file": "app.yaml", "rules_applied": ["a_set_env"]},
        relocated("app.yaml", "svc-production.yaml"),
    ]
    assert tree(ws.dir) == ["svc-production.yaml"]


def test_relocation_rules_are_not_reported_as_content_rules(ws):
    ws.write("x/a.yaml", "k: v\n")
    rules = ws.rules(
        {
            "mv": {
                "type": "relocate_files",
                "scope": "file",
                "source_pattern": "x/*.yaml",
                "destination": "y/",
            }
        }
    )
    r = run(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert r.events == [relocated("x/a.yaml", "y/a.yaml")]
    assert (ws.dir / "y/a.yaml").read_text(encoding="utf-8") == "k: v\n"


# ----------------------------------------------- inheritance reference updates


def test_referenced_file_moves_updates_reference(ws):
    inh = ws.inheritance({"yaml": {"pattern": "extends"}})
    ws.write("base.yaml", "timeout: 30\n")
    # child already overrides every parent key, so inheritance changes nothing
    ws.write("app.yaml", "extends: base.yaml\napp: myapp\ntimeout: 60\n")
    rules = ws.rules(
        {
            "move_base_configs": {
                "type": "relocate_files",
                "scope": "file",
                "source_pattern": "base.yaml",
                "destination": "common/",
            }
        }
    )
    r = run(rules, ws.dir, inh)
    assert r.returncode == 0, r.stderr
    assert strip_inheritance_only(r.events) == [
        relocated("base.yaml", "common/base.yaml"),
        ref_update("app.yaml"),
    ]
    assert tree(ws.dir) == ["app.yaml", "common/base.yaml"]
    assert load_yaml(ws.dir / "app.yaml") == {
        "extends": "common/base.yaml",
        "app": "myapp",
        "timeout": 60,
    }


def test_spec_example_5_reference_update(ws):
    inh = ws.inheritance({"yaml": {"pattern": "extends"}})
    ws.write("base.yaml", "timeout: 30\nregion: us-west-2\n")
    ws.write("app.yaml", "extends: base.yaml\napp: myapp\n")
    rules = ws.rules(
        {
            "move_base_configs": {
                "type": "relocate_files",
                "scope": "file",
                "source_pattern": "base.yaml",
                "destination": "common/",
            }
        }
    )
    r = run(rules, ws.dir, inh)
    assert r.returncode == 0, r.stderr
    events = strip_inheritance_only(r.events)
    assert relocated("base.yaml", "common/base.yaml") in events
    assert ref_update("app.yaml") in events
    assert events.index(relocated("base.yaml", "common/base.yaml")) < events.index(
        ref_update("app.yaml")
    )
    assert tree(ws.dir) == ["app.yaml", "common/base.yaml"]
    assert load_yaml(ws.dir / "app.yaml")["extends"] == "common/base.yaml"
    assert load_yaml(ws.dir / "common/base.yaml") == {"timeout": 30, "region": "us-west-2"}


def test_referencing_file_moves_updates_reference(ws):
    inh = ws.inheritance({"yaml": {"pattern": "extends"}})
    ws.write("base.yaml", "timeout: 30\n")
    ws.write("app.yaml", "extends: base.yaml\napp: myapp\ntimeout: 60\n")
    rules = ws.rules(
        {
            "mv": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "app.yaml",
                "new_path": "deploy/app.yaml",
            }
        }
    )
    r = run(rules, ws.dir, inh)
    assert r.returncode == 0, r.stderr
    assert strip_inheritance_only(r.events) == [
        relocated("app.yaml", "deploy/app.yaml"),
        ref_update("deploy/app.yaml"),
    ]
    assert tree(ws.dir) == ["base.yaml", "deploy/app.yaml"]
    assert load_yaml(ws.dir / "deploy/app.yaml") == {
        "extends": "../base.yaml",
        "app": "myapp",
        "timeout": 60,
    }


def test_both_files_move_together_keeps_reference_valid(ws):
    inh = ws.inheritance({"yaml": {"pattern": "extends"}})
    ws.write("old/base.yaml", "timeout: 30\n")
    ws.write("old/app.yaml", "extends: base.yaml\ntimeout: 60\n")
    rules = ws.rules(
        {
            "mv": {
                "type": "relocate_files",
                "scope": "file",
                "source_pattern": "old/*.yaml",
                "destination": "new/",
            }
        }
    )
    r = run(rules, ws.dir, inh)
    assert r.returncode == 0, r.stderr
    assert strip_inheritance_only(r.events)[:2] == [
        relocated("old/app.yaml", "new/app.yaml"),
        relocated("old/base.yaml", "new/base.yaml"),
    ]
    assert tree(ws.dir) == ["new/app.yaml", "new/base.yaml"]
    assert load_yaml(ws.dir / "new/app.yaml")["extends"] == "base.yaml"


def test_json_reference_update_when_parent_moves(ws):
    inh = ws.inheritance({"json": {"pattern": "extends"}})
    ws.write("base.json", '{"timeout": 30}\n')
    ws.write("svc/app.json", '{"extends": "../base.json", "timeout": 60}\n')
    rules = ws.rules(
        {
            "mv": {
                "type": "path_rename",
                "scope": "file",
                "path_pattern": "base.json",
                "new_path": "shared/defaults/base.json",
            }
        }
    )
    r = run(rules, ws.dir, inh)
    assert r.returncode == 0, r.stderr
    assert strip_inheritance_only(r.events) == [
        relocated("base.json", "shared/defaults/base.json"),
        ref_update("svc/app.json"),
    ]
    data = json.loads((ws.dir / "svc/app.json").read_text(encoding="utf-8"))
    assert data == {"extends": "../shared/defaults/base.json", "timeout": 60}


def test_full_event_ordering_with_inheritance(ws):
    inh = ws.inheritance({"yaml": {"pattern": "extends"}})
    ws.write("base.yaml", "timeout: 30\n")
    ws.write("app.yaml", "extends: base.yaml\napp: myapp\n")
    rules = ws.rules(
        {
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
    )
    r = run(rules, ws.dir, inh)
    assert r.returncode == 0, r.stderr
    assert strip_inheritance_only(r.events) == [
        {"event": "file_updated", "file": "app.yaml", "rules_applied": ["add_environment"]},
        relocated("app.yaml", "deploy/production.yaml"),
        ref_update("deploy/production.yaml"),
    ]
    assert tree(ws.dir) == ["base.yaml", "deploy/production.yaml"]
    assert load_yaml(ws.dir / "deploy/production.yaml") == {
        "extends": "../base.yaml",
        "app": "myapp",
        "timeout": 30,
        "environment": "production",
    }


# ------------------------------------------------------------ rule ordering


def test_relocation_rules_apply_in_lexicographic_order(ws):
    ws.write("a/x.yaml", "k: 1\n")
    rules = ws.rules(
        {
            "z_second": {
                "type": "relocate_files",
                "scope": "file",
                "source_pattern": "b/*.yaml",
                "destination": "c/",
            },
            "a_first": {
                "type": "relocate_files",
                "scope": "file",
                "source_pattern": "a/*.yaml",
                "destination": "b/",
            },
        }
    )
    r = run(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert tree(ws.dir) == ["c/x.yaml"]
