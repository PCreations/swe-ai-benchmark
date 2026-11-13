import json

import pytest

from conftest import events, run_migrate


def yaml_load(text):
    mod = pytest.importorskip("yaml")
    return mod.safe_load(text)


def write_files(base, files):
    for rel, content in files.items():
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")


def out_err(r):
    return r.stdout + r.stderr


@pytest.fixture
def inh(tmp_path):
    """Run migrate.py with --inheritance. Returns (result, target)."""

    def _run(rules, files, inheritance):
        rules_path = tmp_path / "rules.json"
        rules_path.write_text(json.dumps(rules), encoding="utf-8")
        target = tmp_path / "configs"
        target.mkdir()
        write_files(target, files)
        inh_path = tmp_path / "inheritance.json"
        inh_path.write_text(json.dumps(inheritance), encoding="utf-8")
        r = run_migrate(rules_path, target, "--inheritance", inh_path)
        return r, target

    return _run


def snapshot(target):
    return {
        p.relative_to(target).as_posix(): p.read_text(encoding="utf-8")
        for p in sorted(target.rglob("*"))
        if p.is_file()
    }


# ===========================================================================
# path_rename
# ===========================================================================

def test_cp4_ex1_path_rename(setup):
    rules = {"flatten_service_configs": {
        "type": "path_rename", "scope": "file",
        "path_pattern": "services/$name/config.yaml",
        "new_path": "configs/$name.yaml",
    }}
    api = "service: api\nport: 8080\n"
    worker = "service: worker\nport: 8081\n"
    rules_path, target = setup(rules, {
        "services/api/config.yaml": api,
        "services/worker/config.yaml": worker,
    })
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert (target / "configs/api.yaml").read_text() == api
    assert (target / "configs/worker.yaml").read_text() == worker
    assert not (target / "services/api/config.yaml").exists()
    assert not (target / "services/worker/config.yaml").exists()
    assert events(r.stdout) == [
        {"event": "file_relocated", "from": "services/api/config.yaml", "to": "configs/api.yaml"},
        {"event": "file_relocated", "from": "services/worker/config.yaml", "to": "configs/worker.yaml"},
    ]


def test_path_rename_braced_variable_and_preserves_content(setup):
    rules = {"mv": {
        "type": "path_rename", "scope": "file",
        "path_pattern": "services/$name/settings.json",
        "new_path": "out/${name}/settings.json",
    }}
    src = '{\n    "b": 1,\n    "a": [1, 2]\n}\n'
    rules_path, target = setup(rules, {"services/api/settings.json": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert (target / "out/api/settings.json").read_text() == src
    assert not (target / "services/api/settings.json").exists()
    assert events(r.stdout) == [
        {"event": "file_relocated", "from": "services/api/settings.json", "to": "out/api/settings.json"}
    ]


def test_path_rename_non_matching_files_untouched(setup):
    rules = {"mv": {
        "type": "path_rename", "scope": "file",
        "path_pattern": "services/$name/config.yaml",
        "new_path": "configs/${name}.yaml",
    }}
    rules_path, target = setup(rules, {
        "services/api/other.yaml": "a: 1\n",
        "services/api/deep/config.yaml": "b: 2\n",
        "config.yaml": "c: 3\n",
    })
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert snapshot(target) == {
        "services/api/other.yaml": "a: 1\n",
        "services/api/deep/config.yaml": "b: 2\n",
        "config.yaml": "c: 3\n",
    }
    assert r.stdout.strip() == ""


def test_cp4_ex4_combined_content_and_relocation(setup):
    rules = {
        "set_production": {"type": "replace_value", "key": "environment", "value": "production"},
        "rename_configs": {
            "type": "path_rename", "scope": "file",
            "path_pattern": "temp/*.yaml",
            "new_path": "configs/*.yaml",
        },
    }
    rules_path, target = setup(rules, {"temp/app.yaml": "app: myapp\nenvironment: development\n"})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert not (target / "temp/app.yaml").exists()
    assert yaml_load((target / "configs/app.yaml").read_text()) == {"app": "myapp", "environment": "production"}
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "temp/app.yaml", "rules_applied": ["set_production"]},
        {"event": "file_relocated", "from": "temp/app.yaml", "to": "configs/app.yaml"},
    ]


def test_cp4_ex7_wildcard_collision_is_atomic(setup):
    rules = {"flatten_structure": {
        "type": "path_rename", "scope": "file",
        "path_pattern": "services/*/deploy/$env.yaml",
        "new_path": "deployments/${env}.yaml",
    }}
    files = {
        "services/api/deploy/staging.yaml": "a: 1\n",
        "services/api/deploy/production.yaml": "a: 2\n",
        "services/worker/deploy/staging.yaml": "a: 3\n",
        "services/worker/deploy/production.yaml": "a: 4\n",
    }
    rules_path, target = setup(rules, files)
    r = run_migrate(rules_path, target)
    assert r.returncode == 1
    msg = out_err(r)
    assert "Error: destination already exists: deployments/" in msg
    assert ("deployments/staging.yaml" in msg) or ("deployments/production.yaml" in msg)
    assert snapshot(target) == files
    assert not (target / "deployments").exists()
    assert "file_relocated" not in r.stdout


def test_path_rename_wildcard_no_collision(setup):
    rules = {"flat": {
        "type": "path_rename", "scope": "file",
        "path_pattern": "services/*/deploy/$env.yaml",
        "new_path": "deployments/${env}.yaml",
    }}
    rules_path, target = setup(rules, {"services/api/deploy/staging.yaml": "a: 1\n"})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert (target / "deployments/staging.yaml").read_text() == "a: 1\n"
    assert events(r.stdout) == [
        {"event": "file_relocated", "from": "services/api/deploy/staging.yaml", "to": "deployments/staging.yaml"}
    ]


def test_destination_exists_on_disk_error(setup):
    rules = {"mv": {
        "type": "path_rename", "scope": "file",
        "path_pattern": "services/$name/config.yaml",
        "new_path": "configs/${name}.yaml",
    }}
    files = {
        "services/api/config.yaml": "a: 1\n",
        "services/worker/config.yaml": "a: 2\n",
        "configs/api.yaml": "existing: true\n",
    }
    rules_path, target = setup(rules, files)
    r = run_migrate(rules_path, target)
    assert r.returncode == 1
    assert "Error: destination already exists: configs/api.yaml" in out_err(r)
    # atomic: nothing moved
    assert snapshot(target) == files
    assert "file_relocated" not in r.stdout


# ===========================================================================
# content_rename
# ===========================================================================

def test_cp4_ex2_content_rename(setup):
    rules = {"name_by_service": {
        "type": "content_rename", "scope": "file",
        "file_pattern": "services/*/config.yaml",
        "variables": {"svc": "service.name"},
        "new_path": "${svc}.yaml",
    }}
    api = "service:\n  name: api-gateway\n  port: 8080\n"
    worker = "service:\n  name: background-worker\n  port: 8081\n"
    rules_path, target = setup(rules, {
        "services/api/config.yaml": api,
        "services/worker/config.yaml": worker,
    })
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert snapshot(target) == {
        "services/api/api-gateway.yaml": api,
        "services/worker/background-worker.yaml": worker,
    }
    assert events(r.stdout) == [
        {"event": "file_relocated", "from": "services/api/config.yaml", "to": "services/api/api-gateway.yaml"},
        {"event": "file_relocated", "from": "services/worker/config.yaml", "to": "services/worker/background-worker.yaml"},
    ]


def test_cp4_ex6_multi_variable_content_rename(setup):
    rules = {"descriptive_names": {
        "type": "content_rename", "scope": "file",
        "file_pattern": "*.yaml",
        "variables": {"svc": "service.name", "env": "environment"},
        "new_path": "${svc}.${env}.yaml",
    }}
    src = "service:\n  name: api\nenvironment: staging\nport: 8080\n"
    rules_path, target = setup(rules, {"config.yaml": src})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert snapshot(target) == {"api.staging.yaml": src}
    assert events(r.stdout) == [
        {"event": "file_relocated", "from": "config.yaml", "to": "api.staging.yaml"}
    ]


def test_cp4_ex8_content_rename_into_subdirectories(setup):
    rules = {"organize_by_region": {
        "type": "content_rename", "scope": "file",
        "file_pattern": "services/*.yaml",
        "variables": {"region": "aws.region", "name": "service.name"},
        "new_path": "${region}/${name}.yaml",
    }}
    app = "service:\n  name: api\naws:\n  region: us-west-2\n"
    worker = "service:\n  name: worker\naws:\n  region: eu-west-1\n"
    rules_path, target = setup(rules, {"services/app.yaml": app, "services/worker.yaml": worker})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert snapshot(target) == {
        "services/us-west-2/api.yaml": app,
        "services/eu-west-1/worker.yaml": worker,
    }
    assert events(r.stdout) == [
        {"event": "file_relocated", "from": "services/app.yaml", "to": "services/us-west-2/api.yaml"},
        {"event": "file_relocated", "from": "services/worker.yaml", "to": "services/eu-west-1/worker.yaml"},
    ]


def test_content_rename_skips_file_missing_variable(setup):
    rules = {"rn": {
        "type": "content_rename", "scope": "file",
        "file_pattern": "*.yaml",
        "variables": {"svc": "service.name", "env": "environment"},
        "new_path": "${svc}-${env}.yaml",
    }}
    files = {
        "a.yaml": "service:\n  name: api\nenvironment: prod\n",
        "b.yaml": "service:\n  name: worker\n",
    }
    rules_path, target = setup(rules, files)
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert snapshot(target) == {
        "api-prod.yaml": files["a.yaml"],
        "b.yaml": files["b.yaml"],
    }
    assert events(r.stdout) == [{"event": "file_relocated", "from": "a.yaml", "to": "api-prod.yaml"}]


def test_content_rename_star_does_not_cross_directories(setup):
    rules = {"rn": {
        "type": "content_rename", "scope": "file",
        "file_pattern": "*.json",
        "variables": {"n": "name"},
        "new_path": "${n}.json",
    }}
    files = {
        "top.json": json.dumps({"name": "renamed"}),
        "sub/inner.json": json.dumps({"name": "inner-renamed"}),
    }
    rules_path, target = setup(rules, files)
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert snapshot(target) == {
        "renamed.json": files["top.json"],
        "sub/inner.json": files["sub/inner.json"],
    }
    assert events(r.stdout) == [{"event": "file_relocated", "from": "top.json", "to": "renamed.json"}]


def test_content_rename_recursive_glob(setup):
    rules = {"rn": {
        "type": "content_rename", "scope": "file",
        "file_pattern": "services/**/*.json",
        "variables": {"n": "name"},
        "new_path": "${n}.json",
    }}
    files = {
        "services/a/b/c.json": json.dumps({"name": "deep"}),
        "services/x/y.json": json.dumps({"name": "mid"}),
        "other/z.json": json.dumps({"name": "nope"}),
    }
    rules_path, target = setup(rules, files)
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert snapshot(target) == {
        "services/a/b/deep.json": files["services/a/b/c.json"],
        "services/x/mid.json": files["services/x/y.json"],
        "other/z.json": files["other/z.json"],
    }
    assert events(r.stdout) == [
        {"event": "file_relocated", "from": "services/a/b/c.json", "to": "services/a/b/deep.json"},
        {"event": "file_relocated", "from": "services/x/y.json", "to": "services/x/mid.json"},
    ]


def test_content_rename_collision_error(setup):
    rules = {"rn": {
        "type": "content_rename", "scope": "file",
        "file_pattern": "*.yaml",
        "variables": {"svc": "service.name"},
        "new_path": "${svc}.yaml",
    }}
    files = {
        "a.yaml": "service:\n  name: same\n",
        "b.yaml": "service:\n  name: same\n",
    }
    rules_path, target = setup(rules, files)
    r = run_migrate(rules_path, target)
    assert r.returncode == 1
    assert "Error: destination already exists: same.yaml" in out_err(r)
    assert snapshot(target) == files


def test_invalid_glob_pattern_error(setup):
    rules = {"rename_services": {
        "type": "content_rename", "scope": "file",
        "file_pattern": "*.{yaml",
        "variables": {"svc": "service.name"},
        "new_path": "${svc}.yaml",
    }}
    files = {"a.yaml": "service:\n  name: api\n"}
    rules_path, target = setup(rules, files)
    r = run_migrate(rules_path, target)
    assert r.returncode == 1
    assert "Error: invalid file pattern in rule 'rename_services': *.{yaml" in out_err(r)
    assert snapshot(target) == files


# ===========================================================================
# relocate_files
# ===========================================================================

def test_cp4_ex3_bulk_relocation(setup):
    rules = {"consolidate_envs": {
        "type": "relocate_files", "scope": "file",
        "source_pattern": "environments/$env/*.yaml",
        "destination": "configs/${env}/",
    }}
    files = {
        "environments/staging/app.yaml": "a: s-app\n",
        "environments/staging/db.yaml": "a: s-db\n",
        "environments/production/app.yaml": "a: p-app\n",
        "environments/production/db.yaml": "a: p-db\n",
    }
    rules_path, target = setup(rules, files)
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    after = snapshot(target)
    assert after == {
        "configs/staging/app.yaml": "a: s-app\n",
        "configs/staging/db.yaml": "a: s-db\n",
        "configs/production/app.yaml": "a: p-app\n",
        "configs/production/db.yaml": "a: p-db\n",
    }
    assert events(r.stdout) == [
        {"event": "file_relocated", "from": "environments/production/app.yaml", "to": "configs/production/app.yaml"},
        {"event": "file_relocated", "from": "environments/production/db.yaml", "to": "configs/production/db.yaml"},
        {"event": "file_relocated", "from": "environments/staging/app.yaml", "to": "configs/staging/app.yaml"},
        {"event": "file_relocated", "from": "environments/staging/db.yaml", "to": "configs/staging/db.yaml"},
    ]


def test_relocate_files_collision_atomic(setup):
    rules = {"flat": {
        "type": "relocate_files", "scope": "file",
        "source_pattern": "environments/*/app.yaml",
        "destination": "all/",
    }}
    files = {
        "environments/staging/app.yaml": "a: 1\n",
        "environments/production/app.yaml": "a: 2\n",
    }
    rules_path, target = setup(rules, files)
    r = run_migrate(rules_path, target)
    assert r.returncode == 1
    assert "Error: destination already exists: all/app.yaml" in out_err(r)
    assert snapshot(target) == files
    assert not (target / "all").exists()


def test_relocate_single_file_mixed_formats(setup):
    rules = {"mv": {
        "type": "relocate_files", "scope": "file",
        "source_pattern": "legacy/*",
        "destination": "modern/",
    }}
    files = {
        "legacy/a.json": '{"x": 1}',
        "legacy/b.toml": 'x = 1\n',
        "legacy/c.ini": '[s]\nx = 1\n',
    }
    rules_path, target = setup(rules, files)
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert snapshot(target) == {
        "modern/a.json": '{"x": 1}',
        "modern/b.toml": 'x = 1\n',
        "modern/c.ini": '[s]\nx = 1\n',
    }
    assert events(r.stdout) == [
        {"event": "file_relocated", "from": "legacy/a.json", "to": "modern/a.json"},
        {"event": "file_relocated", "from": "legacy/b.toml", "to": "modern/b.toml"},
        {"event": "file_relocated", "from": "legacy/c.ini", "to": "modern/c.ini"},
    ]


# ===========================================================================
# Scope handling / phase ordering
# ===========================================================================

def test_rules_without_scope_are_content_rules(setup):
    rules = {"set_env": {"type": "replace_value", "key": "environment", "value": "production"}}
    rules_path, target = setup(rules, {"app.yaml": "environment: dev\n"})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert yaml_load((target / "app.yaml").read_text()) == {"environment": "production"}
    assert events(r.stdout) == [{"event": "file_updated", "file": "app.yaml", "rules_applied": ["set_env"]}]


def test_content_rename_uses_transformed_content(setup):
    # Content rules (phase 2) run before relocation (phase 3), even though the
    # relocation rule name sorts first.
    rules = {
        "a_rename": {
            "type": "content_rename", "scope": "file",
            "file_pattern": "*.yaml",
            "variables": {"env": "environment"},
            "new_path": "deploy/${env}.yaml",
        },
        "z_set_env": {"type": "replace_value", "key": "environment", "value": "production"},
    }
    rules_path, target = setup(rules, {"app.yaml": "app: myapp\nenvironment: dev\n"})
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert list(snapshot(target)) == ["deploy/production.yaml"]
    assert yaml_load((target / "deploy/production.yaml").read_text()) == {
        "app": "myapp", "environment": "production"
    }
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "app.yaml", "rules_applied": ["z_set_env"]},
        {"event": "file_relocated", "from": "app.yaml", "to": "deploy/production.yaml"},
    ]


def test_file_updated_events_precede_relocations(setup):
    rules = {
        "set_env": {"type": "replace_value", "key": "environment", "value": "production"},
        "mv": {
            "type": "relocate_files", "scope": "file",
            "source_pattern": "a.yaml",
            "destination": "moved/",
        },
    }
    rules_path, target = setup(rules, {
        "a.yaml": "x: 1\n",
        "b.yaml": "environment: dev\n",
    })
    r = run_migrate(rules_path, target)
    assert r.returncode == 0, r.stderr
    assert (target / "moved/a.yaml").read_text() == "x: 1\n"
    assert yaml_load((target / "b.yaml").read_text()) == {"environment": "production"}
    assert events(r.stdout) == [
        {"event": "file_updated", "file": "b.yaml", "rules_applied": ["set_env"]},
        {"event": "file_relocated", "from": "a.yaml", "to": "moved/a.yaml"},
    ]


# ===========================================================================
# Inheritance reference updates
# ===========================================================================

def test_cp4_ex5_referenced_file_moves(inh):
    rules = {"move_base_configs": {
        "type": "relocate_files", "scope": "file",
        "source_pattern": "base.yaml",
        "destination": "common/",
    }}
    r, target = inh(
        rules,
        {"base.yaml": "timeout: 30\nregion: us-west-2\n",
         "app.yaml": "extends: base.yaml\napp: myapp\n"},
        {"yaml": {"pattern": "extends"}},
    )
    assert r.returncode == 0, r.stderr
    assert not (target / "base.yaml").exists()
    assert yaml_load((target / "common/base.yaml").read_text()) == {"timeout": 30, "region": "us-west-2"}
    app = yaml_load((target / "app.yaml").read_text())
    assert app["extends"] == "common/base.yaml"
    assert app["app"] == "myapp"
    evts = events(r.stdout)
    reloc = {"event": "file_relocated", "from": "base.yaml", "to": "common/base.yaml"}
    upd = {"event": "file_updated", "file": "app.yaml", "rules_applied": [],
           "reason": "inheritance_reference_update"}
    assert reloc in evts and upd in evts
    assert evts.index(reloc) < evts.index(upd)


def test_cp4_ex9_referencing_file_moves(inh):
    rules = {
        "add_environment": {"type": "merge_data", "data": {"environment": "production"}},
        "move_to_deploy": {
            "type": "content_rename", "scope": "file",
            "file_pattern": "app.yaml",
            "variables": {"env": "environment"},
            "new_path": "deploy/${env}.yaml",
        },
    }
    r, target = inh(
        rules,
        {"base.yaml": "timeout: 30\n",
         "app.yaml": "extends: base.yaml\napp: myapp\n"},
        {"yaml": {"pattern": "extends"}},
    )
    assert r.returncode == 0, r.stderr
    assert not (target / "app.yaml").exists()
    moved = yaml_load((target / "deploy/production.yaml").read_text())
    assert moved["extends"] == "../base.yaml"
    assert moved["app"] == "myapp"
    assert moved["environment"] == "production"
    evts = events(r.stdout)
    reloc = {"event": "file_relocated", "from": "app.yaml", "to": "deploy/production.yaml"}
    upd = {"event": "file_updated", "file": "deploy/production.yaml", "rules_applied": [],
           "reason": "inheritance_reference_update"}
    assert reloc in evts and upd in evts
    assert evts.index(reloc) < evts.index(upd)
    content_evts = [e for e in evts if e["event"] == "file_updated" and "reason" not in e]
    assert {"event": "file_updated", "file": "app.yaml", "rules_applied": ["add_environment"]} in content_evts
    for e in content_evts:
        assert evts.index(e) < evts.index(reloc)


def test_both_referencing_and_referenced_move(inh):
    rules = {
        "mv_app": {
            "type": "relocate_files", "scope": "file",
            "source_pattern": "app.json",
            "destination": "apps/",
        },
        "mv_base": {
            "type": "relocate_files", "scope": "file",
            "source_pattern": "base.json",
            "destination": "common/shared/",
        },
    }
    r, target = inh(
        rules,
        {"base.json": json.dumps({"timeout": 30}),
         "app.json": json.dumps({"extends": "base.json", "name": "x"})},
        {"json": {"pattern": "extends"}},
    )
    assert r.returncode == 0, r.stderr
    app = json.loads((target / "apps/app.json").read_text())
    assert app["extends"] == "../common/shared/base.json"
    evts = events(r.stdout)
    assert {"event": "file_relocated", "from": "app.json", "to": "apps/app.json"} in evts
    assert {"event": "file_relocated", "from": "base.json", "to": "common/shared/base.json"} in evts
    upd = {"event": "file_updated", "file": "apps/app.json", "rules_applied": [],
           "reason": "inheritance_reference_update"}
    assert upd in evts
    assert evts[-1] == upd


def test_no_reference_update_when_relative_path_unchanged(inh):
    # Both files move into the same directory: relative reference stays valid.
    rules = {"mv": {
        "type": "relocate_files", "scope": "file",
        "source_pattern": "*.yaml",
        "destination": "moved/",
    }}
    r, target = inh(
        rules,
        {"base.yaml": "timeout: 30\n",
         "app.yaml": "extends: base.yaml\napp: myapp\n"},
        {"yaml": {"pattern": "extends"}},
    )
    assert r.returncode == 0, r.stderr
    assert (target / "moved/base.yaml").exists()
    assert yaml_load((target / "moved/base.yaml").read_text()) == {"timeout": 30}
    evts = events(r.stdout)
    assert {"event": "file_relocated", "from": "app.yaml", "to": "moved/app.yaml"} in evts
    assert {"event": "file_relocated", "from": "base.yaml", "to": "moved/base.yaml"} in evts
    assert not any(e.get("reason") == "inheritance_reference_update" for e in evts)
