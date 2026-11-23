import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PROG = os.path.join(HERE, "..", "pwd_manager.py")


def run(home, lines):
    env = dict(os.environ, HOME=home)
    p = subprocess.run([sys.executable, PROG], input="\n".join(lines) + "\n",
                       env=env, capture_output=True, text=True, timeout=60)
    return p.stdout.replace("\033[H\033[2J", "<CLR>\n")


def main():
    home = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
    k = "abcdefgh"
    out = run(home, [k, k, k,
                     "cat", "a", "Work", "a", "Home", "r", "2", "Personal",
                     "b",
                     "a", "1", "gh", "u", "l", "p", "",
                     "a", "99", "x", "u", "l", "p", "",
                     "cat", "d", "1", "d", "2", "maybe", "y", "b",
                     "s", "gh", "e", "c", "1", "e", "n", "github",
                     "e", "o", "n1", "", "d", "", "d", "y",
                     "all", "b", "q"])
    print(out)


main()
