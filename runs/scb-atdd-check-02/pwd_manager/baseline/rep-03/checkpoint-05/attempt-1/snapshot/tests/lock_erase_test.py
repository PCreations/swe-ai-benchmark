"""Manual checks for auto-lock, manual lock, erase, -k and the config guard."""
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PROG = os.path.join(HERE, "..", "pwd_manager.py")


def run(args, stdin_text, home, delay_chunks=None):
    env = dict(os.environ, HOME=home)
    p = subprocess.Popen([sys.executable, PROG] + args, stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         env=env, text=True)
    if delay_chunks:
        for chunk, pause in delay_chunks:
            p.stdin.write(chunk)
            p.stdin.flush()
            time.sleep(pause)
        p.stdin.close()
        out = p.stdout.read()
        p.wait()
    else:
        out, _ = p.communicate(stdin_text)
    return p.returncode, out


def main():
    home = tempfile.mkdtemp()
    vd = os.path.join(home, ".vault")
    rc, out = run([], "masterkey1\nmasterkey1\nmasterkey1\nl\nbadkey\n"
                  "masterkey1\nq\n", home)
    assert "[l] lock" in out and "Vault locked" in out, out
    assert out.count("Vault Password Manager\n") >= 3, out
    assert "incorrect master key" in out and rc == 0, out

    rc, out = run(["-a", "2"], None, home,
                  delay_chunks=[("masterkey1\n", 3.5), ("masterkey1\nq\n", 0)])
    assert "inactivity" in out and out.count("Vault unlocked") == 2, out

    rc, out = run(["-k"], "", home)
    assert rc == 0 and "Export" in out and "Enter your master key" not in out

    rc, out = run(["-e"], "x\n\n", home)
    assert "y / n" in out and "Please answer" in out, out
    assert os.path.exists(os.path.join(vd, "vault.enc"))
    rc, out = run(["-e"], "y\n", home)
    assert rc == 0 and "erased" in out, out
    assert not os.path.exists(os.path.join(vd, "vault.enc"))
    assert not os.path.exists(os.path.join(vd, "config.json"))

    run([], "masterkey1\nmasterkey1\nq\n", home)
    os.remove(os.path.join(vd, "config.json"))
    rc, out = run([], "", home)
    assert rc != 0 and "restore" in out and "required" in out, out
    print("all ok")


if __name__ == "__main__":
    main()
