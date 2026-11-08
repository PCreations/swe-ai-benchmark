"""Smoke test for auto-lock, manual lock, erase mode, -k advisory and integrity guard."""
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
home = tempfile.mkdtemp()
env = dict(os.environ, HOME=home)
PM = [sys.executable, os.path.join(HERE, "pwd_manager.py")]


def run(args, lines):
    p = subprocess.run(PM + args, input="\n".join(lines) + "\n",
                       capture_output=True, text=True, env=env)
    return p.returncode, p.stdout + p.stderr


vp = os.path.join(home, ".vault", "vault.enc")
cp = os.path.join(home, ".vault", "config.json")
code, out = run([], ["password1", "password1", "password1", "q"])
assert "[l] lock" in out, out

# manual lock: L -> wrong, right -> back to menu
code, out = run([], ["password1", "L", "bad", "password1", "q"])
assert "Vault locked." in out and out.count("Vault Password Manager\n=") == 2, out
assert "invalid master key" in out and "Goodbye" in out, out
code, out = run([], ["password1", "l", "x", "y", "z"])
assert "Too many failed attempts" in out and code == 1, out

# idle lock at main menu while no input arrives
p = subprocess.Popen(PM + ["-a", "2"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                     stderr=subprocess.STDOUT, text=True, env=env)
p.stdin.write("password1\n"); p.stdin.flush()
time.sleep(4.5)
p.stdin.write("password1\nq\n"); p.stdin.flush(); p.stdin.close()
out = p.stdout.read(); p.wait()
assert "locked after 2 seconds of inactivity" in out, out
assert out.index("inactivity") < out.rindex("Enter master key")
assert "Goodbye" in out, out

# -k advisory
code, out = run(["-k"], [])
assert code == 0 and "Export" in out and "Enter master key" not in out, out

# erase: re-prompt, default No
code, out = run(["-e"], ["maybe", ""])
assert "[y / n]" in out and os.path.exists(vp) and os.path.exists(cp), out
code, out = run(["-e"], ["y"])
assert not os.path.exists(vp) and not os.path.exists(cp) and "deleted" in out, out

# integrity guard
run([], ["password1", "password1", "password1", "q"])
os.remove(cp)
code, out = run([], ["password1"])
assert code != 0 and "config" in out and "restore" in out, out
print("OK")
