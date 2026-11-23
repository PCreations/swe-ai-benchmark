"""Smoke test: runs pwd_manager.py with piped input in a temporary HOME."""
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
    return p.returncode, p.stdout.replace("\033[H\033[2J", "<CLR>")


def main():
    home = tempfile.mkdtemp()
    script = ("short\nshort\nabcdefgh\nabcdefgx\nabcdefgh\nabcdefgh\nabcdefgh\n"
              "a\nGitHub\nhttps://github.com\nme@x\npw1\nline1\nline2\n\n"
              "A\nGitLab\ngitlab.com\nme\npw2\n\n"
              "all\nGit\n2\nb\ns\n1\ns\nzzz\nS\n\nq\n")
    code, outp = run(home, script)
    print(outp)
    print("exit", code)
    vdir = os.path.join(home, ".vault")
    print(os.listdir(vdir))
    print(open(os.path.join(vdir, "config.json")).read())
    blob = open(os.path.join(vdir, ".secure.db"), "rb").read()
    assert b"pw1" not in blob and b"line1" not in blob
    code, outp = run(home, "bad\nbad\nbad\n")
    print(outp, "exit", code)
    os.remove(os.path.join(vdir, "config.json"))
    code, outp = run(home, "x\n")
    print(outp, "exit", code)


if __name__ == "__main__":
    main()
