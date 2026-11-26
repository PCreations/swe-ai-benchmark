"""Manual checks for checkpoint 13 (value interpolation)."""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PROG = os.path.join(HERE, "..", "cfgpipe.py")

BASE = {
    "server": {
        "host": {"type": "string", "default": "localhost", "env": "APP_HOST"},
        "port": {"type": "integer", "default": "08080"},
    },
    "url": {"type": "string", "default": "http://${server.host}:${server.port}/",
            "env": "APP_URL"},
    "timeout": {"type": "duration", "default": "${retries}0s"},
    "retries": {"type": "integer", "default": "9"},
    "hint": {"type": "string", "default": "set $${HOME} or $HOME"},
    "region": {"type": "string", "env": "REGION", "required": False},
}


def run(schema, flags=(), env=None):
    fd, path = tempfile.mkstemp(suffix=".json")
    with os.fdopen(fd, "w") as fh:
        json.dump(schema, fh)
    e = dict(os.environ)
    e.pop("APP_URL", None)
    e.pop("REGION", None)
    e["APP_HOST"] = "example.org"
    e.update(env or {})
    p = subprocess.run([sys.executable, PROG] + list(flags) + [path],
                       capture_output=True, text=True, env=e)
    os.unlink(path)
    print("flags=%s env=%s -> exit %d" % (list(flags), env, p.returncode))
    print("  out:", p.stdout.strip())
    print("  err:", p.stderr.strip())


def variant(**changes):
    s = json.loads(json.dumps(BASE))
    for k, v in changes.items():
        node = s
        parts = k.split("__")
        for name in parts[:-1]:
            node = node[name]
        node[parts[-1]] = v
    return s


run(BASE)
run(BASE, ["--format", "env"])
run(BASE, ["--format", "flat"])
run(BASE, ["--explain"], {"APP_URL": "${server.host}"})
run(BASE, ["--explain", "--explain-path", "url"])
run(variant(url__default="${server}"), ["--print-priority"])
run(variant(url__default="${server.hosts}"))
run(variant(url__default="${}"))
run(variant(retries__default="${timeout}"))
run(variant(retries__default="${retries}"))
run(variant(timeout__default="${retries"))
run(variant(timeout__default="$${retries"))
run(variant(zone={"type": "string", "default": "${region}-a"}), ["--error-format", "json"])
run(variant(timeout__default="${server.host}s"), ["--error-format", "json"])
run(variant(retries__max="5", retries__default="${server.port}"), ["--error-format", "json"])
run(variant(secret={"type": "redacted", "default": "x"},
            show={"type": "string", "default": "s=${secret}"}))
run(variant(secret={"type": "redacted", "default": "${url}"}), ["--explain"])
