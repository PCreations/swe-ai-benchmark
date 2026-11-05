"""Ad-hoc checks for checkpoint 3 examples."""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
MIGRATE = os.path.join(HERE, "..", "migrate.py")


def run(files, rules, inheritance=None):
    d = tempfile.mkdtemp()
    target = os.path.join(d, "cfg")
    os.makedirs(target)
    for name, text in files.items():
        p = os.path.join(d, name)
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
            f.write(inheritance if isinstance(inheritance, str) else json.dumps(inheritance))
        cmd += ["--inheritance", ip]
    r = subprocess.run(cmd, capture_output=True, text=True)
    out = {}
    for name in files:
        with open(os.path.join(d, name)) as f:
            out[name] = f.read()
    return r, out


def show(title, r, out, *names):
    print("=====", title, "rc=%d" % r.returncode)
    print(r.stdout + r.stderr, end="")
    for n in names:
        print("--", n)
        print(out[n], end="")


r, o = run({"cfg/config.json": json.dumps({
    "services": [
        {"name": "api", "env": "production", "type": "api", "replicas": 1, "enabled": True},
        {"name": "worker", "env": "production", "type": "worker", "replicas": 1, "enabled": False},
        {"name": "api", "env": "staging", "type": "api", "replicas": 1}],
    "primary_endpoint": "unused", "backup": "x",
    "servers": [{"host": "api.example.com", "port": 8080}],
    "users": [{"role": "admin", "permissions": "limited"}, {"role": "user", "permissions": "limited"}],
}, indent=2)}, {
    "a": {"type": "pattern_replace", "key_pattern": "services[?env=production&type=api].replicas", "value": 5},
    "b": {"type": "template_string", "key": "primary_endpoint",
          "variables": {"host": "servers[0].host", "port": "servers[0].port"}, "template": "http://${host}:${port}"},
    "c": {"type": "template_string", "key": "backup", "variables": {"host": "servers[5].host"}, "template": "x${host}"},
    "d": {"type": "conditional_replace", "key": "users[?role=admin].permissions", "value": "all",
          "condition": {"current_value_equals": "limited"}},
    "e": {"type": "pattern_replace", "key_pattern": "services[?enabled=true].name", "value": "API"},
    "f": {"type": "pattern_replace", "key_pattern": "services[?type=database].port", "value": 1},
    "g": {"type": "replace_value", "key": "servers[0].port", "value": 9090},
})
show("arrays json", r, o, "cfg/config.json")

r, o = run({"cfg/config.yaml": "users:\n  - name: alice\n    status: active\n    role: basic\n"
            "  - name: bob\n    status: inactive\n    role: basic\n"},
           {"p": {"type": "pattern_replace", "key_pattern": "users[?status=active].role", "value": "premium"}})
show("arrays yaml", r, o, "cfg/config.yaml")

r, o = run({"cfg/config.json": '{"services": [{"type": "web", "port": 8080}]}\n'},
           {"p": {"type": "pattern_replace", "key_pattern": "services[?type=database].port", "value": 1}})
show("no match", r, o)

r, o = run({"cfg/base.yaml": "timeout: 30\nregion: us-west-2\nextends: root.yaml\n",
            "cfg/root.yaml": "retry: 3\nnested:\n  a: 1\n  b: 2\n",
            "cfg/app.yaml": "extends: base.yaml\napp: myapp\ntimeout: 60\nnested:\n  a: 9\n"},
           {}, {"yaml": {"pattern": "extends"}})
show("nested inheritance", r, o, "cfg/app.yaml", "cfg/base.yaml")

r, o = run({"cfg/base.json": '{"timeout": 30, "environment": "development", "services": '
            '[{"name": "api", "enabled": true, "host": "localhost"}, {"name": "w", "enabled": false, "host": "localhost"}]}',
            "cfg/app.json": '{\n  "extends": "base.json",\n  "name": "myapp"\n}\n'},
           {"set_env": {"type": "replace_value", "key": "environment", "value": "production"},
            "u": {"type": "pattern_replace", "key_pattern": "services[?enabled=true].host", "value": "prod"}},
           {"json": {"pattern": "extends"}})
show("json inheritance + rules", r, o, "cfg/app.json")

r, o = run({"cfg/base.toml": "timeout = 30\n",
            "cfg/app.toml": '[import]\nbase = "base.toml"\n\n[server]\nport = 8080\n'},
           {}, {"toml": {"pattern": "import.base"}})
show("toml nested pattern", r, o, "cfg/app.toml")

r, o = run({"shared/base.yaml": "timeout: 30\n", "cfg/app.yaml": "extends: ../shared/base.yaml\napp: x\n"},
           {}, {"yaml": {"pattern": "extends"}})
show("outside parent", r, o, "cfg/app.yaml")

r, o = run({"cfg/app.yaml": "extends: missing.yaml\napp: x\n"}, {}, {"yaml": {"pattern": "extends"}})
show("missing parent", r, o, "cfg/app.yaml")

r, o = run({"cfg/app.yaml": "extends: base.yaml\napp: x\n", "cfg/base.yaml": "extends: app.yaml\n"},
           {}, {"yaml": {"pattern": "extends"}})
show("circular", r, o)

r, o = run({"cfg/app.yaml": "extends: base.yaml\napp: x\n", "cfg/base.yaml": "a: [\n"},
           {}, {"yaml": {"pattern": "extends"}})
show("parent parse error", r, o)

r, o = run({"cfg/app.yaml": "app: x\n"}, {}, "{bad")
show("invalid inheritance", r, o)

r, o = run({"cfg/base.ini": "[db]\nhost = a\nport = 1\n",
            "cfg/app.ini": "[base]\nfile = base.ini\n\n[db]\nhost = b\n"},
           {}, {"ini": {"pattern": "base.file"}})
show("ini", r, o, "cfg/app.ini")
