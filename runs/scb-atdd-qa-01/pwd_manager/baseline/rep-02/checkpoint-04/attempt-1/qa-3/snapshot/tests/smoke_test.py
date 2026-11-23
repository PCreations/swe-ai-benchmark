import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PROG = os.path.join(HERE, "..", "pwd_manager.py")


def run(home, inp):
    env = dict(os.environ, HOME=home)
    p = subprocess.run([sys.executable, PROG], input=inp, env=env,
                       capture_output=True, text=True, timeout=60)
    return p.returncode, p.stdout


def main():
    home = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
    inp = "\n".join([
        "short", "abcdefgh", "abcdefgx", "abcdefgh", "abcdefgh", "abcdefgh",
        "A", "github", "https://github.com", "me@x", "sup3rsecret",
        "line1", "line2", "",
        "a", "gitlab", "https://gitlab.com", "me2", "pw", "",
        "all", "git", "2", "b",
        "S", "1", "s", "zzz",
        "s", "", "s", "all", "s", "b", "q", ""])
    rc, out = run(home, inp)
    print(out.replace("\033[H\033[2J", "<CLR>"))
    print("rc", rc)
    print(os.listdir(os.path.join(home, ".vault")))
    with open(os.path.join(home, ".vault", ".secure.db"), "rb") as f:
        assert b"sup3r" not in f.read()
    rc, out = run(home, "x\ny\nz\n")
    print(out, "rc", rc)
    os.remove(os.path.join(home, ".vault", "configs"))
    rc, out = run(home, "x\n")
    print(out, "rc", rc)


main()
