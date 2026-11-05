"""Ad-hoc checks for checkpoint 4 examples."""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
MIGRATE = os.path.join(HERE, "..", "migrate.py")


def run(title, files, rules, inheritance=None):
    d = tempfile.mkdtemp()
    target = os.path.join(d, "cfg")
    os.makedirs(target)
    for name, text in files.items():
        p = os.path.join(target, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text)
    rp = os.path.join(d, "rules.json")
    with open(rp, "w") as f:
        json.dump(rules, f)
    cmd = [sys.executable, MIGRATE, rp, target]
    if inheritance is not None:
        ip = os.path.join(d, "inh.json")
        with open(ip, "w") as f:
            json.dump(inheritance, f)
        cmd += ["--inheritance", ip]
    r = subprocess.run(cmd, capture_output=True, text=True)
    print("=====", title, "rc=%d" % r.returncode)
    print(r.stdout + r.stderr, end="")
    for dp, _, fns in sorted(os.walk(target)):
        for fn in sorted(fns):
            p = os.path.join(dp, fn)
            print("--", os.path.relpath(p, target))
            print(open(p).read(), end="")


Y = {"yaml": {"pattern": "extends"}}

run("ex1", {"services/api/config.yaml": "a: 1\n", "services/worker/config.yaml": "a: 2\n"},
    {"f": {"type": "path_rename", "scope": "file", "path_pattern": "services/$name/config.yaml",
           "new_path": "configs/$name.yaml"}})
run("ex2", {"services/api/config.yaml": "service:\n  name: api-gateway\n  port: 8080\n",
            "services/worker/config.yaml": "service:\n  name: background-worker\n"},
    {"n": {"type": "content_rename", "scope": "file", "file_pattern": "services/*/config.yaml",
           "variables": {"svc": "service.name"}, "new_path": "${svc}.yaml"}})
run("ex3", {"environments/staging/app.yaml": "a: 1\n", "environments/staging/db.yaml": "a: 1\n",
            "environments/production/app.yaml": "a: 1\n", "environments/production/db.yaml": "a: 1\n"},
    {"c": {"type": "relocate_files", "scope": "file", "source_pattern": "environments/$env/*.yaml",
           "destination": "configs/${env}/"}})
run("ex4", {"temp/app.yaml": "app: myapp\nenvironment: development\n"},
    {"set_production": {"type": "replace_value", "key": "environment", "value": "production"},
     "rename_configs": {"type": "path_rename", "scope": "file", "path_pattern": "temp/*.yaml",
                        "new_path": "configs/*.yaml"}})
run("ex5", {"base.yaml": "timeout: 30\nregion: us-west-2\n", "app.yaml": "extends: base.yaml\napp: myapp\n"},
    {"m": {"type": "relocate_files", "scope": "file", "source_pattern": "base.yaml", "destination": "common/"}}, Y)
run("ex6", {"config.yaml": "service:\n  name: api\nenvironment: staging\nport: 8080\n"},
    {"d": {"type": "content_rename", "scope": "file", "file_pattern": "*.yaml",
           "variables": {"svc": "service.name", "env": "environment"}, "new_path": "${svc}.${env}.yaml"}})
run("ex7", {"services/api/deploy/staging.yaml": "a: 1\n", "services/api/deploy/production.yaml": "a: 1\n",
            "services/worker/deploy/staging.yaml": "a: 1\n", "services/worker/deploy/production.yaml": "a: 1\n"},
    {"f": {"type": "path_rename", "scope": "file", "path_pattern": "services/*/deploy/$env.yaml",
           "new_path": "deployments/${env}.yaml"}})
run("ex8", {"services/app.yaml": "service:\n  name: api\naws:\n  region: us-west-2\n",
            "services/worker.yaml": "service:\n  name: worker\naws:\n  region: eu-west-1\n"},
    {"o": {"type": "content_rename", "scope": "file", "file_pattern": "services/*.yaml",
           "variables": {"region": "aws.region", "name": "service.name"}, "new_path": "${region}/${name}.yaml"}})
run("ex9", {"base.yaml": "timeout: 30\n", "app.yaml": "extends: base.yaml\napp: myapp\n"},
    {"add_environment": {"type": "merge_data", "glob": "app.yaml", "data": {"environment": "production"}},
     "move_to_deploy": {"type": "content_rename", "scope": "file", "file_pattern": "*.yaml",
                        "variables": {"env": "environment"}, "new_path": "deploy/${env}.yaml"}}, Y)
run("bad glob", {"a.yaml": "a: 1\n"},
    {"rename_services": {"type": "content_rename", "scope": "file", "file_pattern": "*.{yaml",
                         "variables": {}, "new_path": "x.yaml"}})
run("existing dest", {"a.yaml": "a: 1\n", "b.yaml": "b: 1\n"},
    {"r": {"type": "path_rename", "scope": "file", "path_pattern": "a.yaml", "new_path": "b.yaml"}})
run("both move", {"sub/app.yaml": "extends: ../base.yaml\n", "base.yaml": "x: 1\n"},
    {"a": {"type": "relocate_files", "scope": "file", "source_pattern": "base.yaml", "destination": "common/"},
     "b": {"type": "path_rename", "scope": "file", "path_pattern": "sub/$n.yaml", "new_path": "deep/x/$n.yaml"}}, Y)
