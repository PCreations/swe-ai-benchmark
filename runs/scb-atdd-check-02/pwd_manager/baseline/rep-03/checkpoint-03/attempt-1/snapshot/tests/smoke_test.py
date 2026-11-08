"""Smoke test: drives pwd_manager.py through piped stdin in a temp HOME."""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PROG = os.path.join(HERE, "..", "pwd_manager.py")


def run(home, inp):
    env = dict(os.environ, HOME=home, VAULT_CLIPBOARD_TTL="1",
               VAULT_HIDE_DELAY="1")
    p = subprocess.run([sys.executable, PROG], input=inp, env=env,
                       capture_output=True, text=True, timeout=60)
    return p.stdout + p.stderr


def main():
    home = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
    out = run(home, "\n".join([
        "masterkey1", "masterkey1", "masterkey1",
        "a", "Git Hub @#?", "http://x", "me@x", "secretpw", "note", "",
        "a", "NoPwd", "", "", "", "",
        "s", "Git Hub", "l", "p", "u", "o", "e", "p", "newpw", "b", "q", ""]))
    print(out)
    print("=" * 60)
    out = run(home, "\n".join(["masterkey1", "s", "NoPwd", "p", "l", "u", "o",
                               "q", ""]))
    print(out)


if __name__ == "__main__":
    main()
