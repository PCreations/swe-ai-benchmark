import json
import os
import subprocess
import sys
import tarfile
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
RIG = os.path.join(HERE, "..", "rig.py")


def w(root, rel, text="", mode=None):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as fh:
        fh.write(text)
    if mode:
        os.chmod(p, mode)


base = tempfile.mkdtemp()
d = os.path.join(base, "d")
w(d, "core/a.txt", "hi\n")
w(d, "core/rig.yaml", 'version: "1"\nschema: module\nactions:\n'
  '  - {type: link, source: a.txt, destination: ~/.a}\n')
for m in ("pyenv", "asdf"):
    w(d, m + "/m.yaml", 'version: "1"\nschema: module\n')
    w(d, m + "/env.yaml", (
        'version: "1"\nschema: environments\nenvironments:\n'
        '  - language: python\n    versions: ["3.11.2"]\n    manager:\n'
        '      name: %s\n      plugins:\n        - name: %s-venv\n'
        '          virtual_environments: [{version: "3.11.2", '
        'name: default-3.11}]\n') % (m, m))
bindir = os.path.join(base, "bin")
log = os.path.join(base, "log")
for b in ("pyenv", "asdf", "git"):
    w(bindir, b, '#!/bin/sh\necho "%s $*" >> "$LOG"\n' % b, 0o755)
out = os.path.join(base, "out")
r = subprocess.run([sys.executable, RIG, "build", d, "--os", "linux",
                    "--output", out, "--release"],
                   capture_output=True, text=True,
                   env=dict(os.environ, HOME=os.path.join(base, "home")))
print(r.returncode, r.stdout, r.stderr)
pkg = json.loads(r.stdout)["packages"][0]
x = os.path.join(base, "x")
with tarfile.open(pkg["archive"]) as t:
    t.extractall(x)
for root, _, files in os.walk(x):
    for f in files:
        print("archive:", os.path.relpath(os.path.join(root, f), x))
home = os.path.join(base, "home")
os.makedirs(home, exist_ok=True)
env = dict(os.environ, HOME=home, LOG=log,
           PATH=bindir + os.pathsep + os.environ["PATH"])
env.pop("PYENV_ROOT", None)
r = subprocess.run([os.path.join(pkg["directory"], "install.sh")],
                   capture_output=True, text=True, env=env, cwd=base)
print("rc", r.returncode, r.stdout, r.stderr)
print(open(log).read())
print(os.listdir(home), os.readlink(os.path.join(home, ".a")))
