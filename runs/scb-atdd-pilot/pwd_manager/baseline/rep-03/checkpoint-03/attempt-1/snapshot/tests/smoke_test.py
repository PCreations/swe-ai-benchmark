"""Smoke test: runs the program with piped input against a temporary HOME."""
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(home, text):
    env = dict(os.environ, HOME=home)
    p = subprocess.run([sys.executable, os.path.join(ROOT, "pwd_manager.py")],
                       input=text, capture_output=True, text=True, env=env, timeout=60)
    return p.returncode, p.stdout.replace("\x1b[2J\x1b[H", "<CLR>"), p.stderr


def main():
    home = tempfile.mkdtemp()
    script = ("short\nabcdefgh1\nabcdefgh2\nabcdefgh1\nabcdefgh1\nwrong\nabcdefgh1\n"
              "a\nGitHub\nhttps://github.com\nme@x.com\nsecretpw\nline1\nline2\n\n"
              "a\nGitLab\ngitlab.com\nme\npw\n\nall\nGit\n2\nb\ns\n1\ns\nzzz\ns\n\nq\n")
    rc, out, err = run(home, script)
    print(out, err, "rc=", rc)
    vd = os.path.join(home, ".vault")
    print(os.listdir(vd))
    print(open(os.path.join(vd, ".config")).read())
    assert b"secretpw" not in open(os.path.join(vd, ".secure.db"), "rb").read()
    print("=== lockout")
    rc, out, err = run(home, "x\ny\nz\n")
    print(out, err, "rc=", rc)
    print("=== missing config")
    os.remove(os.path.join(vd, ".config"))
    rc, out, err = run(home, "abcdefgh1\n")
    print(out, err, "rc=", rc)


main()
