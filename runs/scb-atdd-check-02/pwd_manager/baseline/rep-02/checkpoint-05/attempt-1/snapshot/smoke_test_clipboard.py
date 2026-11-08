"""Smoke test for copy/show/suggest features (piped stdin, fake clipboard)."""
import os, stat, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))

def run(home, lines, path=None, ttl="1", hide="1"):
    env = dict(os.environ, HOME=home, VAULT_CLIPBOARD_TTL=ttl, VAULT_HIDE_DELAY=hide)
    if path is not None:
        env["PATH"] = path
    p = subprocess.run([sys.executable, os.path.join(HERE, "pwd_manager.py")],
                       input="\n".join(lines) + "\n", capture_output=True, text=True, env=env)
    return p.returncode, p.stdout + p.stderr

home = tempfile.mkdtemp()
fake = tempfile.mkdtemp()
clip = os.path.join(fake, "clip.txt")
for name, body in (("pbcopy", f'cat > "{clip}"'), ("pbpaste", f'cat "{clip}" 2>/dev/null'),
                   ("xclip", f'if [ "$3" = "-o" ]; then cat "{clip}"; else cat > "{clip}"; fi')):
    fp = os.path.join(fake, name)
    open(fp, "w").write("#!/bin/sh\n" + body + "\n")
    os.chmod(fp, 0o755)
PATH = fake + os.pathsep + os.environ["PATH"]
code, out = run(home, ["password1", "password1", "password1",
    "a", "Mail @#?", "m.com", "bob", "S3cret!", "",
    "a", "Bare", "", "", "", "",
    "s", "Mail", "p", "l", "u", "o", "e", "p", "newpw", "b",
    "s", "Bare", "p", "l", "u", "o", "b", "q"], path=PATH)
print(out)
assert out.count("Suggested password") == 3
sugg = [l.split(": ")[-1] for l in out.splitlines() if "Suggested password" in l]
assert len(set(sugg)) == 3
assert "(l)ogin, (p)assword, (u)rl" in out and "show password" in out
assert "Password copied to clipboard" in out and "Clipboard cleared." in out
assert "Password: S3cret!" in out and "Password: **********" in out
assert out.count("Nothing to copy") == 3
assert "Copy:" not in out.split("| Bare")[-1] and "show password" not in out.split("| Bare")[-1]
assert open(clip).read() == ""
# another app changes clipboard during countdown -> left alone
import threading, time
def clobber():
    time.sleep(1.5); open(clip, "w").write("other")
threading.Thread(target=clobber).start()
code, out = run(home, ["password1", "s", "Mail", "l", "b", "q"], path=PATH, ttl="3")
assert "left untouched" in out, out
assert open(clip).read() == "other"
# fake empty PATH -> no clipboard
code, out = run(home, ["password1", "s", "Mail", "p", "b", "q"], path="/nonexistent")
assert "no clipboard mechanism" in out, out
print("OK")
