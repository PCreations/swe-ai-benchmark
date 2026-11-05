"""Checkpoint 4 smoke tests. Run: .venv/bin/python tests/test_cp4.py"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_cp3 import write, read, run  # noqa: E402


def files(base):
    out = []
    for root, _, names in os.walk(base):
        for n in names:
            out.append(os.path.relpath(os.path.join(root, n), base))
    return sorted(out)


def events(out):
    return [json.loads(l) for l in out.splitlines()]


def setup(rules, tree, inh=None):
    d = tempfile.mkdtemp()
    write(d, "r.json", json.dumps(rules))
    if inh:
        write(d, "inh.json", json.dumps(inh))
    for k, v in tree.items():
        write(d, "c/" + k, v)
    return d


def test_path_rename():
    d = setup({"f": {"type": "path_rename", "scope": "file", "path_pattern": "services/$name/config.yaml",
                     "new_path": "configs/$name.yaml"}},
              {"services/api/config.yaml": "a: 1\n", "services/worker/config.yaml": "b: 1\n"})
    code, out, err = run(d, "r.json", "c")
    assert code == 0, err
    assert events(out) == [
        {"event": "file_relocated", "from": "services/api/config.yaml", "to": "configs/api.yaml"},
        {"event": "file_relocated", "from": "services/worker/config.yaml", "to": "configs/worker.yaml"}]
    assert files(d + "/c") == ["configs/api.yaml", "configs/worker.yaml"]
    assert read(d, "c/configs/api.yaml") == "a: 1\n"
    assert not os.path.exists(d + "/c/services")


def test_content_rename():
    d = setup({"n": {"type": "content_rename", "scope": "file", "file_pattern": "services/*.yaml",
                     "variables": {"region": "aws.region", "name": "service.name"},
                     "new_path": "${region}/${name}.yaml"}},
              {"services/app.yaml": "service:\n  name: api\naws:\n  region: us-west-2\n",
               "services/worker.yaml": "service:\n  name: worker\naws:\n  region: eu-west-1\n",
               "services/skip.yaml": "service:\n  name: x\n"})
    code, out, err = run(d, "r.json", "c")
    assert code == 0, err
    assert events(out) == [
        {"event": "file_relocated", "from": "services/app.yaml", "to": "services/us-west-2/api.yaml"},
        {"event": "file_relocated", "from": "services/worker.yaml", "to": "services/eu-west-1/worker.yaml"}]


def test_relocate_and_combined():
    d = setup({"set": {"type": "replace_value", "key": "environment", "value": "production"},
               "mv": {"type": "path_rename", "scope": "file", "path_pattern": "temp/*.yaml",
                      "new_path": "configs/*.yaml"},
               "z": {"type": "relocate_files", "scope": "file", "source_pattern": "environments/$env/*.yaml",
                     "destination": "configs/${env}/"}},
              {"temp/app.yaml": "app: myapp\nenvironment: development\n",
               "environments/staging/db.yaml": "x: 1\n", "environments/production/app.yaml": "x: 1\n"})
    code, out, err = run(d, "r.json", "c")
    assert code == 0, err
    assert events(out) == [
        {"event": "file_updated", "file": "temp/app.yaml", "rules_applied": ["set"]},
        {"event": "file_relocated", "from": "temp/app.yaml", "to": "configs/app.yaml"},
        {"event": "file_relocated", "from": "environments/production/app.yaml", "to": "configs/production/app.yaml"},
        {"event": "file_relocated", "from": "environments/staging/db.yaml", "to": "configs/staging/db.yaml"}], out
    assert read(d, "c/configs/app.yaml") == "app: myapp\nenvironment: production\n"


def test_collision_atomic():
    d = setup({"f": {"type": "path_rename", "scope": "file", "path_pattern": "services/*/deploy/$env.yaml",
                     "new_path": "deployments/${env}.yaml"}},
              {"services/api/deploy/staging.yaml": "a: 1\n", "services/worker/deploy/staging.yaml": "a: 2\n",
               "services/api/deploy/production.yaml": "a: 1\n"})
    before = files(d)
    code, out, err = run(d, "r.json", "c")
    assert code == 1 and err.strip() == "Error: destination already exists: deployments/staging.yaml", err
    assert files(d) == before and out == ""
    d = setup({"f": {"type": "relocate_files", "scope": "file", "source_pattern": "a.yaml", "destination": "b.yaml"}},
              {"a.yaml": "a: 1\n", "b.yaml": "b: 1\n"})
    code, out, err = run(d, "r.json", "c")
    assert code == 1 and err.strip() == "Error: destination already exists: b.yaml", err


def test_bad_glob():
    d = setup({"rename_services": {"type": "content_rename", "scope": "file", "file_pattern": "*.{yaml",
                                   "variables": {}, "new_path": "x.yaml"}}, {"a.yaml": "a: 1\n"})
    code, out, err = run(d, "r.json", "c")
    assert code == 1 and err.strip() == "Error: invalid file pattern in rule 'rename_services': *.{yaml", err


def test_inheritance_refs():
    d = setup({"m": {"type": "relocate_files", "scope": "file", "source_pattern": "base.yaml",
                     "destination": "common/"}},
              {"base.yaml": "timeout: 30\n", "app.yaml": "extends: base.yaml\napp: myapp\n"})
    code, out, err = run(d, "r.json", "c")
    assert code == 0, err
    assert events(out) == [
        {"event": "file_relocated", "from": "base.yaml", "to": "common/base.yaml"},
        {"event": "file_updated", "file": "app.yaml", "rules_applied": [], "reason": "inheritance_reference_update"}]
    assert read(d, "c/app.yaml") == "extends: common/base.yaml\napp: myapp\n"

    d = setup({"add_environment": {"type": "merge_data", "data": {"environment": "production"}, "glob": "app.yaml"},
               "move": {"type": "content_rename", "scope": "file", "file_pattern": "*.yaml",
                        "variables": {"env": "environment"}, "new_path": "deploy/${env}.yaml"}},
              {"base.yaml": "timeout: 30\n", "app.yaml": "extends: base.yaml\napp: myapp\n"},
              inh={"yaml": {"pattern": "extends"}})
    code, out, err = run(d, "r.json", "c", "--inheritance", "inh.json")
    assert code == 0, err
    assert events(out) == [
        {"event": "file_updated", "file": "app.yaml", "rules_applied": ["add_environment"]},
        {"event": "file_relocated", "from": "app.yaml", "to": "deploy/production.yaml"},
        {"event": "file_updated", "file": "deploy/production.yaml", "rules_applied": [],
         "reason": "inheritance_reference_update"}], out
    assert read(d, "c/deploy/production.yaml") == ("extends: ../base.yaml\napp: myapp\ntimeout: 30\n"
                                                   "environment: production\n")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
