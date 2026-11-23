import json, subprocess, sys, os, tempfile
W = "/Users/pierrec/scb-atdd-work/scb-atdd-qa-01/slot-3/workspace"
spec = json.load(open(sys.argv[1]))
d = tempfile.mkdtemp(dir=os.environ["TMPDIR"])
repo = os.path.join(d, "repo")
for name, content in spec["files"].items():
    p = os.path.join(repo, name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(content)
rf = os.path.join(d, "rules.json")
json.dump(spec["rules"], open(rf, "w"))
r = subprocess.run([W + "/.venv/bin/python", W + "/code_search.py", repo, "--rules", rf], capture_output=True, text=True)
print("rc", r.returncode, r.stderr)
for l in r.stdout.splitlines():
    o = json.loads(l)
    print(o["rule_id"], o["file"], o["start"], repr(o["match"]), {k: v["text"] for k, v in o.get("captures", {}).items()})
