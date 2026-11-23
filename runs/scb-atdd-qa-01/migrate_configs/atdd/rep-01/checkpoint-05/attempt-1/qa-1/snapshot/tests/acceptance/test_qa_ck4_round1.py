"""QA round 1 (checkpoint 4) acceptance tests.

Inheritance + relocation (inheritance_reference_update,
inheritance_multi_reference_update, inheritance_move_base_and_app,
multiphase_inheritance_move): QA's actual output contains an extra
``{"event": "file_updated", "file": "app.yaml", "rules_applied": []}`` event
(no ``reason``) produced by inheritance resolution alone.  Spec Example 5
(run with an inheritance config) lists only the relocation and the
``inheritance_reference_update`` event, so a file changed only by inheritance
resolution must not produce its own ``file_updated`` event when relocation runs.

relocate_files_recursive_pattern: QA relocates ``.log`` files
(``logs/archive/2024-01-01/app.log`` -> ``logs_flat/2024-01-01/app.log``);
``relocate_files`` moves every matching file, not only parsed config files.

invalid_relocate_pattern: an invalid pattern in a ``relocate_files`` rule must
exit 1 with ``Error: invalid file pattern in rule '<name>': <pattern>``.
"""
import json

import pytest

from conftest import load_yaml, run_migrate, write_rules, write_tree


def write_inheritance(path):
    path.write_text(json.dumps({"yaml": {"pattern": "extends"}}), encoding="utf-8")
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


def test_example5_inheritance_reference_update_exact_events(workspace):
    tmp, configs = workspace
    inh = write_inheritance(tmp / "inheritance.json")
    rules = write_rules(tmp / "rules.json", {
        "move_base_configs": {"type": "relocate_files", "scope": "file",
                              "source_pattern": "base.yaml", "destination": "common/"},
    })
    write_tree(configs, {
        "base.yaml": "timeout: 30\nregion: us-west-2\n",
        "app.yaml": "extends: base.yaml\napp: myapp\n",
    })

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert r.events == [relocated("base.yaml", "common/base.yaml"), ref_update("app.yaml")]
    assert all_files(configs) == ["app.yaml", "common/base.yaml"]
    app = load_yaml(configs / "app.yaml")
    assert app["extends"] == "common/base.yaml"
    assert app["app"] == "myapp"


def test_inheritance_multi_reference_update(workspace):
    tmp, configs = workspace
    inh = write_inheritance(tmp / "inheritance.json")
    rules = write_rules(tmp / "rules.json", {
        "share_base": {"type": "relocate_files", "scope": "file",
                       "source_pattern": "base.yaml", "destination": "shared/"},
    })
    write_tree(configs, {
        "base.yaml": "timeout: 30\n",
        "app.yaml": "extends: base.yaml\napp: myapp\n",
        "worker.yaml": "extends: base.yaml\nworker: true\n",
    })

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert r.events == [
        relocated("base.yaml", "shared/base.yaml"),
        ref_update("app.yaml"),
        ref_update("worker.yaml"),
    ]
    assert load_yaml(configs / "app.yaml")["extends"] == "shared/base.yaml"
    assert load_yaml(configs / "worker.yaml")["extends"] == "shared/base.yaml"


def test_inheritance_move_base_and_app(workspace):
    tmp, configs = workspace
    inh = write_inheritance(tmp / "inheritance.json")
    rules = write_rules(tmp / "rules.json", {
        "a_move_base": {"type": "relocate_files", "scope": "file",
                        "source_pattern": "base.yaml", "destination": "common/"},
        "b_move_app": {"type": "relocate_files", "scope": "file",
                       "source_pattern": "app.yaml", "destination": "deploy/"},
    })
    write_tree(configs, {
        "base.yaml": "timeout: 30\n",
        "app.yaml": "extends: base.yaml\napp: myapp\n",
    })

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert r.events == [
        relocated("base.yaml", "common/base.yaml"),
        relocated("app.yaml", "deploy/app.yaml"),
        ref_update("deploy/app.yaml"),
    ]
    assert all_files(configs) == ["common/base.yaml", "deploy/app.yaml"]
    assert load_yaml(configs / "deploy/app.yaml")["extends"] == "../common/base.yaml"


def test_multiphase_inheritance_move_inheritance_only_child(workspace):
    """Example 9 plus a second child that only changes through inheritance:
    it gets no content event of its own, only the relocation and the
    reference update."""
    tmp, configs = workspace
    inh = write_inheritance(tmp / "inheritance.json")
    rules = write_rules(tmp / "rules.json", {
        "add_environment": {"type": "merge_data", "glob": "app.yaml",
                            "data": {"environment": "production"}},
        "move_to_deploy": {"type": "content_rename", "scope": "file",
                           "file_pattern": "*.yaml", "variables": {"env": "environment"},
                           "new_path": "deploy/${env}.yaml"},
    })
    write_tree(configs, {
        "base.yaml": "timeout: 30\n",
        "app.yaml": "extends: base.yaml\napp: myapp\n",
        "web.yaml": "extends: base.yaml\napp: web\nenvironment: staging\n",
    })

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert r.events == [
        updated("app.yaml", ["add_environment"]),
        relocated("app.yaml", "deploy/production.yaml"),
        relocated("web.yaml", "deploy/staging.yaml"),
        ref_update("deploy/production.yaml"),
        ref_update("deploy/staging.yaml"),
    ]
    assert all_files(configs) == ["base.yaml", "deploy/production.yaml",
                                  "deploy/staging.yaml"]
    assert load_yaml(configs / "deploy/production.yaml")["extends"] == "../base.yaml"
    assert load_yaml(configs / "deploy/staging.yaml")["extends"] == "../base.yaml"


def test_relocate_files_moves_non_config_files(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "flatten_logs": {"type": "relocate_files", "scope": "file",
                         "source_pattern": "logs/archive/$date/*.log",
                         "destination": "logs_flat/${date}/"},
    })
    write_tree(configs, {
        "logs/archive/2024-01-01/app.log": "one\n",
        "logs/archive/2024-01-02/app.log": "two\n",
    })

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.events == [
        relocated("logs/archive/2024-01-01/app.log", "logs_flat/2024-01-01/app.log"),
        relocated("logs/archive/2024-01-02/app.log", "logs_flat/2024-01-02/app.log"),
    ]
    assert all_files(configs) == ["logs_flat/2024-01-01/app.log",
                                  "logs_flat/2024-01-02/app.log"]
    assert (configs / "logs_flat/2024-01-01/app.log").read_text(encoding="utf-8") == "one\n"


@pytest.mark.parametrize("pattern", ["environments/{env/*.yaml", "*.{yaml"])
def test_invalid_relocate_pattern(workspace, pattern):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "bad_move": {"type": "relocate_files", "scope": "file",
                     "source_pattern": pattern, "destination": "x/"},
    })
    write_tree(configs, {"environments/staging/app.yaml": "a: 1\n", "app.yaml": "a: 1\n"})

    r = run_migrate(rules, configs)

    assert r.returncode == 1
    assert f"Error: invalid file pattern in rule 'bad_move': {pattern}" in r.stderr + r.stdout
    assert r.stdout.strip() == ""
    assert all_files(configs) == ["app.yaml", "environments/staging/app.yaml"]
