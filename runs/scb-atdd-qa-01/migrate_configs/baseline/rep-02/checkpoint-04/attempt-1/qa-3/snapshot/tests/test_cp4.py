"""Checkpoint 4 example tests. Run: python tests/test_cp4.py"""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
MIGRATE = os.path.join(HERE, "..", "migrate.py")
INH = {"yaml": {"pattern": "extends"}}


def run(files, rules, inh=None):
    d = tempfile.mkdtemp()
    cfg = os.path.join(d, "cfg")
    os.makedirs(cfg)
    for p, c in files.items():
        full = os.path.join(cfg, p)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as f:
            f.write(c)
    rp = os.path.join(d, "rules.json")
    with open(rp, "w") as f:
        json.dump(rules, f)
    args = [sys.executable, MIGRATE, rp, cfg]
    if inh:
        ip = os.path.join(d, "inh.json")
        with open(ip, "w") as f:
            json.dump(inh, f)
        args += ["--inheritance", ip]
    r = subprocess.run(args, capture_output=True, text=True)
    out = {}
    for dp, _, fns in os.walk(cfg):
        for fn in fns:
            full = os.path.join(dp, fn)
            out[os.path.relpath(full, cfg)] = open(full).read()
    dirs = sorted(os.path.relpath(os.path.join(dp, x), cfg) for dp, ds, _ in os.walk(cfg) for x in ds)
    return r, [json.loads(l) for l in r.stdout.splitlines()], out, dirs


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else " :: " + str(info)))


r, ev, fs, dirs = run({"services/api/config.yaml": "a: 1\n", "services/worker/config.yaml": "a: 2\n"},
                      {"f": {"type": "path_rename", "scope": "file",
                             "path_pattern": "services/$name/config.yaml", "new_path": "configs/$name.yaml"}})
check("ex1", ev == [{"event": "file_relocated", "from": "services/api/config.yaml", "to": "configs/api.yaml"},
                    {"event": "file_relocated", "from": "services/worker/config.yaml", "to": "configs/worker.yaml"}]
      and sorted(fs) == ["configs/api.yaml", "configs/worker.yaml"] and dirs == ["configs"], (ev, fs, dirs, r.stderr))

r, ev, fs, _ = run({"services/api/config.yaml": "service:\n  name: api-gateway\n",
                    "services/worker/config.yaml": "service:\n  name: background-worker\n"},
                   {"n": {"type": "content_rename", "scope": "file", "file_pattern": "services/*/config.yaml",
                          "variables": {"svc": "service.name"}, "new_path": "${svc}.yaml"}})
check("ex2", sorted(fs) == ["services/api/api-gateway.yaml", "services/worker/background-worker.yaml"]
      and len(ev) == 2, (ev, fs, r.stderr))

files = {"environments/%s/%s.yaml" % (e, f): "x: 1\n" for e in ("staging", "production") for f in ("app", "db")}
r, ev, fs, _ = run(files, {"c": {"type": "relocate_files", "scope": "file",
                                 "source_pattern": "environments/$env/*.yaml", "destination": "configs/${env}/"}})
check("ex3", [e["from"] for e in ev] == sorted(files) and sorted(fs) == sorted(
    p.replace("environments", "configs") for p in files), (ev, fs, r.stderr))

r, ev, fs, _ = run({"temp/app.yaml": "app: myapp\nenvironment: development\n"},
                   {"set_production": {"type": "replace_value", "key": "environment", "value": "production"},
                    "rename_configs": {"type": "path_rename", "scope": "file", "path_pattern": "temp/*.yaml",
                                       "new_path": "configs/*.yaml"}})
check("ex4", ev == [{"event": "file_updated", "file": "temp/app.yaml", "rules_applied": ["set_production"]},
                    {"event": "file_relocated", "from": "temp/app.yaml", "to": "configs/app.yaml"}]
      and fs == {"configs/app.yaml": "app: myapp\nenvironment: production\n"}, (ev, fs, r.stderr))

r, ev, fs, _ = run({"base.yaml": "timeout: 30\nregion: us-west-2\n", "app.yaml": "extends: base.yaml\napp: myapp\n"},
                   {"m": {"type": "relocate_files", "scope": "file", "source_pattern": "base.yaml",
                          "destination": "common/"}}, INH)
check("ex5", ev == [{"event": "file_relocated", "from": "base.yaml", "to": "common/base.yaml"},
                    {"event": "file_updated", "file": "app.yaml", "rules_applied": [],
                     "reason": "inheritance_reference_update"}]
      and fs.get("app.yaml") == "extends: common/base.yaml\napp: myapp\n", (ev, fs, r.stderr))

r, ev, fs, _ = run({"config.yaml": "service:\n  name: api\nenvironment: staging\nport: 8080\n"},
                   {"d": {"type": "content_rename", "scope": "file", "file_pattern": "*.yaml",
                          "variables": {"svc": "service.name", "env": "environment"},
                          "new_path": "${svc}.${env}.yaml"}})
check("ex6", ev == [{"event": "file_relocated", "from": "config.yaml", "to": "api.staging.yaml"}], (ev, r.stderr))

files = {"services/%s/deploy/%s.yaml" % (s, e): "x: 1\n" for s in ("api", "worker") for e in ("staging", "production")}
r, ev, fs, _ = run(files, {"f": {"type": "path_rename", "scope": "file",
                                 "path_pattern": "services/*/deploy/$env.yaml",
                                 "new_path": "deployments/${env}.yaml"}})
check("ex7", r.returncode == 1 and r.stderr.strip() ==
      "Error: destination already exists: deployments/production.yaml" and sorted(fs) == sorted(files),
      (r.stderr, fs))

r, ev, fs, _ = run({"services/app.yaml": "service:\n  name: api\naws:\n  region: us-west-2\n",
                    "services/worker.yaml": "service:\n  name: worker\naws:\n  region: eu-west-1\n"},
                   {"o": {"type": "content_rename", "scope": "file", "file_pattern": "services/*.yaml",
                          "variables": {"region": "aws.region", "name": "service.name"},
                          "new_path": "${region}/${name}.yaml"}})
check("ex8", sorted(fs) == ["services/eu-west-1/worker.yaml", "services/us-west-2/api.yaml"], (ev, fs, r.stderr))

r, ev, fs, _ = run({"base.yaml": "timeout: 30\n", "app.yaml": "extends: base.yaml\napp: myapp\n"},
                   {"add_environment": {"type": "merge_data", "data": {"environment": "production"}},
                    "move_to_deploy": {"type": "content_rename", "scope": "file", "file_pattern": "*.yaml",
                                       "variables": {"env": "environment"}, "new_path": "deploy/${env}.yaml"}},
                   INH)
check("ex9", ev == [{"event": "file_updated", "file": "app.yaml", "rules_applied": ["add_environment"]},
                    {"event": "file_relocated", "from": "app.yaml", "to": "deploy/production.yaml"},
                    {"event": "file_updated", "file": "deploy/production.yaml", "rules_applied": [],
                     "reason": "inheritance_reference_update"}]
      and fs.get("deploy/production.yaml") ==
      "extends: ../base.yaml\napp: myapp\ntimeout: 30\nenvironment: production\n"
      and fs.get("base.yaml") == "timeout: 30\n", (ev, fs, r.stderr))

r, ev, fs, _ = run({"a.yaml": "a: 1\n"},
                   {"rename_services": {"type": "content_rename", "scope": "file", "file_pattern": "*.{yaml",
                                        "variables": {}, "new_path": "x.yaml"}})
check("glob error", r.returncode == 1 and r.stderr.strip() ==
      "Error: invalid file pattern in rule 'rename_services': *.{yaml", r.stderr)

r, ev, fs, _ = run({"a.yaml": "a: 1\n", "b.yaml": "a: 2\n"},
                   {"x": {"type": "path_rename", "scope": "file", "path_pattern": "a.yaml", "new_path": "b.yaml"}})
check("existing dest", r.returncode == 1 and "destination already exists: b.yaml" in r.stderr, r.stderr)

# CP3 behaviour unchanged without file rules
r, ev, fs, _ = run({"base.yaml": "timeout: 30\n", "app.yaml": "extends: base.yaml\napp: myapp\n"}, {}, INH)
check("cp3 compat", fs["app.yaml"] == "app: myapp\ntimeout: 30\n" and
      ev == [{"event": "file_updated", "file": "app.yaml", "rules_applied": []}], (ev, fs))
