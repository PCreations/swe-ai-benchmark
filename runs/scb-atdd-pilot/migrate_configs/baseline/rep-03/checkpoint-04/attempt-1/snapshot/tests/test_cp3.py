"""Checkpoint 3 smoke tests. Run: .venv/bin/python tests/test_cp3.py"""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
MIGRATE = os.path.join(HERE, "..", "migrate.py")


def write(base, rel, text):
    p = os.path.join(base, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write(text)


def read(base, rel):
    with open(os.path.join(base, rel)) as f:
        return f.read()


def run(base, *args):
    r = subprocess.run([sys.executable, MIGRATE] + list(args), cwd=base,
                       capture_output=True, text=True)
    return r.returncode, r.stdout, r.stderr


def test_arrays():
    d = tempfile.mkdtemp()
    write(d, "r.json", json.dumps({
        "a": {"type": "pattern_replace", "key_pattern": "services[*].port", "value": 8080},
        "b": {"type": "pattern_replace", "key_pattern": "users[?status=active].role", "value": "premium"},
        "c": {"type": "pattern_replace", "key_pattern": "servers[0].host", "value": "primary.example.com"},
        "d": {"type": "pattern_replace", "key_pattern": "svc[?env=production&type=api].replicas", "value": 5},
        "e": {"type": "template_string", "key": "primary_endpoint",
              "variables": {"host": "servers[0].host", "port": "servers[0].port"},
              "template": "http://${host}:${port}"},
        "f": {"type": "conditional_replace", "key": "users[?role=premium].perm", "value": "all",
              "condition": {"current_value_equals": "limited"}},
        "g": {"type": "template_string", "key": "backup", "variables": {"host": "servers[5].host"},
              "template": "x${host}"},
        "h": {"type": "pattern_replace", "key_pattern": "svc[?type=database].port", "value": 1},
        "i": {"type": "pattern_replace", "key_pattern": "a.b[*].c.d[0].e", "value": "deep"},
        "j": {"type": "pattern_replace", "key_pattern": "flags[?on=true&n=null].v", "value": 1},
    }))
    write(d, "c/config.json", json.dumps({
        "primary_endpoint": "unused", "backup": "b",
        "services": [{"name": "api", "port": 3000}, {"name": "worker", "port": 3001}],
        "servers": [{"host": "localhost", "port": 8080}, {"host": "localhost", "port": 8081}],
        "svc": [{"env": "production", "type": "api", "replicas": 1},
                {"env": "production", "type": "worker", "replicas": 1},
                {"env": "staging", "type": "api", "replicas": 1}],
        "a": {"b": [{"c": {"d": [{"e": 1}, {"e": 2}]}}, {"c": {"d": [{"e": 3}]}}]},
        "flags": [{"on": True, "n": None, "v": 0}, {"on": "true", "n": None, "v": 0}],
    }, indent=2) + "\n")
    write(d, "c/config.yaml", "users:\n  - name: alice\n    status: active\n    role: basic\n"
          "    perm: limited\n  - name: bob\n    status: inactive\n    role: basic\n    perm: limited\n")
    write(d, "c/none.json", json.dumps({"svc": [{"type": "web", "port": 1}]}))
    code, out, err = run(d, "r.json", "c")
    assert code == 0, err
    lines = [json.loads(l) for l in out.splitlines()]
    assert lines == [
        {"event": "file_updated", "file": "config.json", "rules_applied": ["a", "c", "d", "e", "i", "j"]},
        {"event": "file_updated", "file": "config.yaml", "rules_applied": ["b", "f"]},
    ], lines
    cj = json.loads(read(d, "c/config.json"))
    assert [s["port"] for s in cj["services"]] == [8080, 8080]
    assert cj["servers"][0]["host"] == "primary.example.com" and cj["servers"][1]["host"] == "localhost"
    assert [s["replicas"] for s in cj["svc"]] == [5, 1, 1]
    assert cj["primary_endpoint"] == "http://primary.example.com:8080"  # c runs before e
    assert cj["backup"] == "b"
    assert cj["a"]["b"][0]["c"]["d"] == [{"e": "deep"}, {"e": 2}]
    assert cj["a"]["b"][1]["c"]["d"] == [{"e": "deep"}]
    assert [f["v"] for f in cj["flags"]] == [1, 0]
    y = read(d, "c/config.yaml")
    assert y == ("users:\n  - name: alice\n    status: active\n    role: premium\n"
                 "    perm: all\n  - name: bob\n    status: inactive\n    role: basic\n    perm: limited\n"), y


def test_inheritance():
    d = tempfile.mkdtemp()
    write(d, "inh.json", json.dumps({"yaml": {"pattern": "extends"}, "json": {"pattern": "extends"},
                                     "toml": {"pattern": "import.base"}}))
    write(d, "r.json", json.dumps({
        "s": {"type": "pattern_replace", "key_pattern": "services[?enabled=true].host", "value": "prod"},
        "e": {"type": "replace_value", "key": "environment", "value": "production"}}))
    write(d, "c/root.yaml", "timeout: 30\nregion: us-west-2\n")
    write(d, "c/base.yaml", "extends: root.yaml\nretry: 3\n")
    write(d, "c/app.yaml", "extends: base.yaml\napp: myapp\ntimeout: 60\ndatabase:\n  host: prod\n")
    write(d, "c/root.yaml", "timeout: 30\nregion: us-west-2\ndatabase:\n  host: localhost\n  port: 5432\n")
    write(d, "c/base.toml", "timeout = 30\n")
    write(d, "c/app.toml", '[import]\nbase = "base.toml"\n\n[server]\nport = 8080\n')
    write(d, "shared/b.json", json.dumps({"services": [{"name": "api", "enabled": True, "host": "localhost"},
                                                      {"name": "w", "enabled": False, "host": "localhost"}],
                                          "environment": "development"}))
    write(d, "c/app.json", '{\n  "extends": "../shared/b.json",\n  "app": "myapp"\n}\n')
    write(d, "c/miss.json", '{\n  "extends": "missing.json",\n  "app": "x"\n}\n')
    code, out, err = run(d, "r.json", "c", "--inheritance", "inh.json")
    assert code == 0, err
    print(out)
    for f in ["app.json", "app.toml", "app.yaml", "base.yaml", "miss.json"]:
        print("==", f)
        print(read(d, "c/" + f))
    assert read(d, "c/app.toml") == "timeout = 30\n\n[server]\nport = 8080\n"
    assert read(d, "c/app.yaml") == ("app: myapp\ntimeout: 60\ndatabase:\n  host: prod\n  port: 5432\n"
                                     "retry: 3\nregion: us-west-2\n")
    assert json.loads(read(d, "c/miss.json")) == {"extends": "missing.json", "app": "x"}


def test_errors():
    d = tempfile.mkdtemp()
    write(d, "inh.json", json.dumps({"yaml": {"pattern": "extends"}}))
    write(d, "r.json", "{}")
    write(d, "c/app.yaml", "extends: base.yaml\na: 1\n")
    write(d, "c/base.yaml", "extends: app.yaml\nb: 1\n")
    code, out, err = run(d, "r.json", "c", "--inheritance", "inh.json")
    assert code == 1 and err.strip() == "Error: circular dependency detected: app.yaml -> base.yaml -> app.yaml", err
    write(d, "c/base.yaml", "a: [\n")
    code, out, err = run(d, "r.json", "c", "--inheritance", "inh.json")
    # base.yaml in target dir is itself unparseable -> regular parse error first
    assert code == 1, err
    write(d, "p/base.yaml", "a: [\n")
    os.remove(os.path.join(d, "c/base.yaml"))
    write(d, "c/app.yaml", "extends: ../p/base.yaml\na: 1\n")
    code, out, err = run(d, "r.json", "c", "--inheritance", "inh.json")
    assert code == 1 and err.strip() == "Error: failed to parse parent config: ../p/base.yaml", err
    write(d, "bad.json", "[1]")
    code, out, err = run(d, "r.json", "c", "--inheritance", "bad.json")
    assert code == 1 and err.strip() == "Error: invalid inheritance config: bad.json", err


def test_regressions():
    d = tempfile.mkdtemp()
    write(d, "r.json", json.dumps({
        "a": {"type": "pattern_replace", "key_pattern": "envs.$e.host", "value": "${e}.example.com"},
        "b": {"type": "pattern_replace", "key_pattern": "*.port", "value": 1},
        "c": {"type": "rename_key", "old_key": "old", "new_key": "new"},
        "d": {"type": "replace_value", "key": "list.0", "value": "z"},
        "e": {"type": "rename_key", "old_key": "items[*].nm", "new_key": "items[*].name"},
        "f": {"type": "template_string", "key": "url", "variables": {"h": "envs.dev.host"},
              "template": "http://${h}"},
    }))
    write(d, "c/x.json", json.dumps({"old": 1, "url": "", "list": ["a", "b"],
                                     "envs": {"dev": {"host": "h"}, "prod": {"host": "h"}},
                                     "svc": {"port": 5}, "items": [{"nm": "q", "k": 1}]}))
    code, out, err = run(d, "r.json", "c")
    assert code == 0, err
    data = json.loads(read(d, "c/x.json"))
    assert data == {"new": 1, "url": "http://dev.example.com", "list": ["a", "b"],
                    "envs": {"dev": {"host": "dev.example.com"}, "prod": {"host": "prod.example.com"}},
                    "svc": {"port": 1}, "items": [{"name": "q", "k": 1}]}, data
    assert json.loads(out)["rules_applied"] == ["a", "b", "c", "e", "f"], out


if __name__ == "__main__":
    test_regressions()
    test_arrays()
    test_inheritance()
    test_errors()
    print("OK")
