import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PROG = os.path.join(HERE, "..", "pwd_manager.py")


def run(home, stdin):
    env = dict(os.environ, HOME=home)
    p = subprocess.run([sys.executable, PROG], input=stdin, env=env,
                       capture_output=True, text=True, timeout=60)
    return p.returncode, p.stdout


def main():
    home = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
    rc, out = run(home, "short\nshort\nabcdefgh\nabcdefgx\nabcdefgh\nabcdefgh\n")
    print(rc, out, sep="\n")
    rc, out = run(home, "wrong\nabcdefgh\na\nGitHub\nhttps://github.com\nme@x\n"
                  "S3cretPW\nline1\nline2\n\nA\nGitLab\ngitlab.com\nme2\npw\n\n"
                  "all\nGit\n2\nb\ns\n1\ns\nall\nb\ns\n\nS\nzzz\nq\n")
    print(rc, out, sep="\n")
    vd = os.path.join(home, ".vault")
    for f in os.listdir(vd):
        data = open(os.path.join(vd, f)).read()
        assert "S3cretPW" not in data and "line1" not in data, f
        print(f, data[:200])
    rc, out = run(home, "x\ny\nz\n")
    print(rc, out, sep="\n")
    os.remove(os.path.join(vd, "config.json"))
    rc, out = run(home, "")
    print(rc, out, sep="\n")
    assert rc != 0


if __name__ == "__main__":
    main()
