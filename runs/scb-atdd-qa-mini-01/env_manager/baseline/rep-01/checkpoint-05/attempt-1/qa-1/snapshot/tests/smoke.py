import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
RIG = os.path.join(HERE, "..", "rig.py")


def w(root, rel, text=""):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as fh:
        fh.write(text)


def run(*args):
    r = subprocess.run([sys.executable, RIG] + list(args),
                       capture_output=True, text=True,
                       env=dict(os.environ, HOME=os.path.join(HERE, "..", "h")))
    print("$ rig", " ".join(args[:1]), *args[2:], "-> exit", r.returncode)
    print(r.stdout.strip() or r.stderr.strip())


base = tempfile.mkdtemp(dir=HERE)
try:
    T = os.path.join(base, "t1")
    w(T, "git/config.yaml", """version: "1"
schema: module
os: {name: macos, package_manager: brew, packages: [zsh, coreutils], applications: [firefox]}
actions:
  - {type: link, source: gitconfig, destination: ~/.gitconfig}
  - {type: run, source: setup.sh, destination: /x, elevated: true}
  - {type: copy, source: gitconfig, destination: ~/cfg/, hidden: true}
""")
    for f in ["git/gitconfig", "git/setup.sh", "fonts/b.ttf", "fonts/a.ttf",
              "fonts/.h", ".git/x.yaml"]:
        w(T, f, "version: 1\n" if f.endswith("yaml") else "")
    w(T, "fonts/m.json", '{"version":"1","schema":"module","os":{"name":"linux"},'
      '"actions":[{"type":"copy","source":"*","destination":"~/f/","hidden":true}]}')
    w(T, "notrig.yaml", "foo: 1\n")
    run("validate", T)
    run("plan", T)
    run("plan", T, "--os", "linux")
    run("plan", T, "--module", "git", "nope", "--os", "macos")
    run("plan", T, "--module", "git", "--os", "linux")
    w(T, "git/config.yaml", 'version: "1"\nschema: module\nactions: [{type: link, source: missing.txt, destination: /a}]\n')
    run("plan", T)

    T = os.path.join(base, "t2")
    w(T, "bad/c.yaml", "version: 2\nos: 5\nactions:\n  - {type: zap, source: /a, destination: rel, hidden: 1}\n  - {type: copy, source: '*', destination: /a}\n")
    w(T, "dup/a.yaml", 'version: "1"\nschema: module\n')
    w(T, "dup/b.yml", 'version: "1"\nschema: module\n')
    w(T, "x.json", "{bad")
    run("validate", T)
    run("plan", T)

    T = os.path.join(base, "t3")
    w(T, "e/k.yaml", "a: [\n")
    run("plan", T)
    T = os.path.join(base, "t4")
    w(T, "e/k.yaml", "a: 1\n")
    run("plan", T)
finally:
    shutil.rmtree(base)
