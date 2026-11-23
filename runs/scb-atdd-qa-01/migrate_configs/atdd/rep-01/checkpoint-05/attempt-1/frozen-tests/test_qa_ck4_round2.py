"""QA round 2 (checkpoint 4) acceptance tests.

inheritance_reference_update / inheritance_move_base_and_app /
inheritance_multi_reference_update: QA's actual file contents contain the keys
merged from the parent (``timeout``, ``region``).  Spec Example 5 shows
``app.yaml`` after the run as only ``extends: common/base.yaml`` + ``app``: a
config changed by inheritance resolution alone (no content rule applied) is
neither reported nor rewritten with the merged data; only its reference is
updated.  (Example 9 writes the merged data because a content rule applied.)

multiphase_inheritance_move: Example 9 with a child that sorts *after* its
parent.  The parent is a base and is not migrated (Example 9: ``merge_data``
without a glob, yet ``base.yaml`` gets no event and stays unchanged), so it is
neither updated nor renamed onto the child's destination.
"""
import json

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


def test_reference_update_does_not_merge_parent_content(workspace):
    tmp, configs = workspace
    inh = write_inheritance(tmp / "inheritance.json")
    rules = write_rules(tmp / "rules.json", {
        "move_base_configs": {"type": "relocate_files", "scope": "file",
                              "source_pattern": "base.yaml", "destination": "common/"},
    })
    write_tree(configs, {
        "base.yaml": "timeout: 30\nregion: us-west-2\n",
        "app.yaml": "extends: base.yaml\napp: myapp\nenvironment: staging\n",
    })

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert r.events == [relocated("base.yaml", "common/base.yaml"), ref_update("app.yaml")]
    assert load_yaml(configs / "app.yaml") == {
        "extends": "common/base.yaml", "app": "myapp", "environment": "staging"}
    assert load_yaml(configs / "common/base.yaml") == {"timeout": 30, "region": "us-west-2"}


def test_move_base_and_app_keeps_own_content_only(workspace):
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
        "app.yaml": "extends: base.yaml\napp: moved\n",
    })

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert r.events == [
        relocated("base.yaml", "common/base.yaml"),
        relocated("app.yaml", "deploy/app.yaml"),
        ref_update("deploy/app.yaml"),
    ]
    assert load_yaml(configs / "deploy/app.yaml") == {
        "extends": "../common/base.yaml", "app": "moved"}
    assert load_yaml(configs / "common/base.yaml") == {"timeout": 30}


def test_multi_reference_update_nested_keeps_own_content_only(workspace):
    tmp, configs = workspace
    inh = write_inheritance(tmp / "inheritance.json")
    rules = write_rules(tmp / "rules.json", {
        "share_base": {"type": "relocate_files", "scope": "file",
                       "source_pattern": "base.yaml", "destination": "shared/"},
    })
    write_tree(configs, {
        "base.yaml": "timeout: 30\nregion: us-west-2\n",
        "services/api/config.yaml": "extends: ../../base.yaml\nservice: api\n",
        "services/worker/config.yaml": "extends: ../../base.yaml\nservice: worker\n",
    })

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert r.events == [
        relocated("base.yaml", "shared/base.yaml"),
        ref_update("services/api/config.yaml"),
        ref_update("services/worker/config.yaml"),
    ]
    assert load_yaml(configs / "services/api/config.yaml") == {
        "extends": "../../shared/base.yaml", "service": "api"}
    assert load_yaml(configs / "services/worker/config.yaml") == {
        "extends": "../../shared/base.yaml", "service": "worker"}


def test_multiphase_inheritance_move_parent_sorted_first(workspace):
    tmp, configs = workspace
    inh = write_inheritance(tmp / "inheritance.json")
    rules = write_rules(tmp / "rules.json", {
        "add_environment": {"type": "merge_data", "data": {"environment": "production"}},
        "move_to_deploy": {"type": "content_rename", "scope": "file",
                           "file_pattern": "*.yaml", "variables": {"env": "environment"},
                           "new_path": "deploy/${env}.yaml"},
    })
    write_tree(configs, {
        "base.yaml": "timeout: 30\n",
        "service.yaml": "extends: base.yaml\napp: myapp\n",
    })

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr + r.stdout
    assert r.events == [
        updated("service.yaml", ["add_environment"]),
        relocated("service.yaml", "deploy/production.yaml"),
        ref_update("deploy/production.yaml"),
    ]
    assert all_files(configs) == ["base.yaml", "deploy/production.yaml"]
    assert load_yaml(configs / "base.yaml") == {"timeout": 30}
    assert load_yaml(configs / "deploy/production.yaml") == {
        "extends": "../base.yaml", "app": "myapp", "timeout": 30, "environment": "production"}
