"""Smoke test: runs pwd_manager.py with piped input in an isolated HOME."""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))


def run(home, text):
    env = dict(os.environ, HOME=home)
    p = subprocess.run([sys.executable, os.path.join(HERE, "pwd_manager.py")],
                       input=text, capture_output=True, text=True, env=env)
    return p.returncode, p.stdout, p.stderr


home = tempfile.mkdtemp()
script = "\n".join([
    "short", "short", "password1", "password2", "password1", "password1",
    "wrong", "password1",
    "a", "GitHub", "https://github.com", "me@x", "secretpw", "line1", "line2", "",
    "a", "GitLab", "https://gitlab.com", "me2", "pw", "",
    "ALL", "all", "s", "Git", "2", "b",
    "s", "1", "s", "zzz",
    "s", "",
    "q",
]) + "\n"
code, out, err = run(home, script)
print(out, err, "exit", code)
blob = open(os.path.join(home, ".vault", "vault.enc"), "rb").read()
assert b"secretpw" not in blob and b"line1" not in blob
print(open(os.path.join(home, ".vault", "config.json")).read())

code, out, err = run(home, "a\nb\nc\n")
print(out, err, "exit", code)
assert "lock" in out and "master" in out

os.remove(os.path.join(home, ".vault", "config.json"))
code, out, err = run(home, "x\n")
print(out, err, "exit", code)
assert code != 0
print("OK")
