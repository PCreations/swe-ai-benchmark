"""Smoke test for CLI flags, custom paths and JSON import/export."""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))


def run(home, args, lines):
    env = dict(os.environ, HOME=home)
    for k in ("VAULT_CLIPBOARD_TTL", "VAULT_HIDE_DELAY"):
        env.pop(k, None)
    p = subprocess.run([sys.executable, os.path.join(HERE, "pwd_manager.py"), *args],
                       input="\n".join(lines) + "\n", capture_output=True, text=True, env=env)
    return p.returncode, p.stdout + p.stderr


home = tempfile.mkdtemp()
vp = os.path.join(home, "a", "b", "v.enc")
cp = os.path.join(home, "c", "cfg.json")
P = ["-v", vp, "-c", cp]
code, out = run(home, P + ["-t", "-3", "-p", "2", "-a", "60"],
                ["password1", "password1", "password1", "q"])
assert "set to -3 seconds" in out, out
assert os.path.exists(vp) and os.path.exists(cp)
assert not os.path.exists(os.path.join(home, ".vault", "vault.enc"))
cfg = json.load(open(cp))
assert cfg["clipboard_ttl"] == -3 and cfg["hide_delay"] == 2 and cfg["auto_lock"] == 60, cfg

# bad format
code, out = run(home, P + ["-x", "o.json", "-f", "csv"], [])
assert "unsupported format" in out and code != 0, out
# -f ignored without import/export
code, out = run(home, P + ["-f", "csv"], ["password1", "q"])
assert "Goodbye" in out, out

imp = os.path.join(home, "in.json")
json.dump([{"name": "A", "url": "a.com", "login": "al", "password": "pa",
            "notes": "n1\nn2", "category": "Work"},
           {"name": "B", "url": "", "login": "bl", "password": "pb", "notes": "",
            "category": ""},
           {"name": "C", "url": "c", "login": "cl", "password": "pc", "notes": "",
            "category": "Work"}], open(imp, "w"))
code, out = run(home, P + ["-i", imp], ["password1", "maybe", ""])
assert "back up" in out and "[y / n]" in out and "Please answer" in out, out
assert "have been imported" not in out
code, out = run(home, P + ["-i", imp], ["password1", "y"])
assert "3 items have been imported." in out and "| Category" in out, out

bad = os.path.join(home, "bad.json")
open(bad, "w").write('[{"name": "x"}, 3]')
code, out = run(home, P + ["-i", bad], ["password1"])
assert "not a JSON object" in out, out
open(bad, "w").write('[{')
code, out = run(home, P + ["-i", bad], ["password1"])
assert "not valid JSON" in out, out
missing = os.path.join(home, "nope.json")
code, out = run(home, P + ["-i", missing], ["password1"])
assert missing in out, out

exp = os.path.join(home, "out", "e.json")
code, out = run(home, P + ["-x", exp], ["password1"])
assert exp in out and "saved in the vault" not in out, out
data = json.load(open(exp))
assert [d["name"] for d in data] == ["A", "B", "C"], data
assert data[0] == {"name": "A", "url": "a.com", "login": "al", "password": "pa",
                   "notes": "n1\nn2", "category": "Work"}
assert data[1]["category"] == ""
code, out = run(home, P + [], ["password1", "cat", "b", "q"])
assert out.count("| Work") == 1, out
print("OK")
