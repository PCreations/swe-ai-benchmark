"""Smoke test driving pwd_manager.py through piped stdin with an isolated HOME."""
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(home, text):
    env = dict(os.environ, HOME=home)
    p = subprocess.run([sys.executable, os.path.join(ROOT, "pwd_manager.py")],
                       input=text, capture_output=True, text=True, env=env, timeout=60)
    return p.returncode, p.stdout + p.stderr


def main():
    home = tempfile.mkdtemp()
    code, out = run(home, "short\nabcdefgh\nabcdefgz\nabcdefgh\nabcdefgh\nabcdefgh\n"
                    "a\nGmail\nmail.google.com\nbob\nsecret\nline1\nline2\n\n"
                    "a\nGitHub\ngithub.com\nbobby\npw\n\n"
                    "all\nbob\n2\nb\ns\n1\nb\ns\nzzz\ns\n\nq\n")
    print(out, "exit", code)
    vd = os.path.join(home, ".vault")
    print(os.listdir(vd))
    with open(os.path.join(vd, "vault.enc"), "rb") as fh:
        assert b"secret" not in fh.read()
    code, out = run(home, "x\ny\nz\n")
    print(out, "exit", code)
    assert "lock" in out and "master" in out and code != 0
    os.remove(os.path.join(vd, "config.json"))
    code, out = run(home, "")
    print(out, "exit", code)
    assert code != 0


if __name__ == "__main__":
    main()
