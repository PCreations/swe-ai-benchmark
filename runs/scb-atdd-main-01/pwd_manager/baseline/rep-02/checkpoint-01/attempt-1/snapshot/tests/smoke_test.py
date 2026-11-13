"""Smoke test: runs pwd_manager.py with piped input under a temporary HOME."""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROG = os.path.join(HERE, "pwd_manager.py")


def run(home, text):
    env = dict(os.environ, HOME=home)
    p = subprocess.run([sys.executable, PROG], input=text, env=env,
                       capture_output=True, text=True, timeout=60)
    return p.returncode, p.stdout + p.stderr


def main():
    home = tempfile.mkdtemp()
    code, out = run(home, "short\nshort\nabcdefgh\nabcdefgi\nabcdefgh\nabcdefgh\n"
                    "abcdefgh\na\ngmail\nhttps://g.com\nbob\npw1\nline1\nline2\n\n"
                    "a\ngithub\ngh.com\nbobby\npw2\n\nall\nbob\n2\ns\n1\nb\nq\n")
    print(code, out)
    vd = os.path.join(home, ".vault")
    print(os.listdir(vd))
    print(open(os.path.join(vd, "config.json")).read())
    raw = open(os.path.join(vd, "vault.enc"), "rb").read()
    assert b"pw1" not in raw and b"line1" not in raw
    code, out = run(home, "x\ny\nz\n")
    print(code, out)
    code, out = run(home, "abcdefgh\ns\n\ns\nzzz\ns\nall\ns\n99\nq\n")
    print(code, out)
    os.remove(os.path.join(vd, "config.json"))
    code, out = run(home, "")
    print(code, out)


if __name__ == "__main__":
    main()
