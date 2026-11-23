import os, sys, subprocess, tempfile, time, signal
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import pwd_manager as pm

c = pm.make_completer(["my site @#? x", "my other", "gh#1?", "Zed"])
assert c("my site @", 0) == "my site @#? x" and c("my site @", 1) is None
assert c("gh#", 0) == "gh#1?"
assert c("my", 0) == "my other" and c("my", 1) == "my site @#? x"
assert c("zE", 0) == "Zed"
a, b = pm.generate_password(), pm.generate_password()
assert a != b and len(a) == 20
for pw in ["x" * n for n in range(1, 30)]:
    assert len(pm._mask_for(pw)) != len(pw)
print("unit ok")

# fake clipboard tool on PATH (Linux-style xclip) to observe copy/clear
fake = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
clip = os.path.join(fake, "clip.txt")
for name, body in [("pbcopy", 'cat > "%s"' % clip), ("pbpaste", 'cat "%s"' % clip)]:
    p = os.path.join(fake, name)
    open(p, "w").write("#!/bin/sh\n%s\n" % body); os.chmod(p, 0o755)

home = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
env = dict(os.environ, HOME=home, PATH=fake + ":" + os.environ["PATH"],
           VAULT_CLIPBOARD_TTL="1", VAULT_HIDE_DELAY="1")
inp = "\n".join(["masterkey1", "masterkey1", "masterkey1",
  "a", "my site", "", "bob", "secretpw", "",
  "s", "my site", "u", "l", "o", "p", "e", "p", "newpw", "q", ""])
p = subprocess.run([sys.executable, pm.__file__], input=inp, env=env,
                   capture_output=True, text=True, timeout=60)
print(p.stdout.replace("\033[H\033[2J", "<CLR>"))
print("clipboard now:", repr(open(clip).read()))

# no clipboard mechanism at all
env2 = dict(env, PATH="/nonexistent")
inp = "\n".join(["masterkey1", "s", "my site", "l", "b", "q", ""])
p = subprocess.run([sys.executable, pm.__file__], input=inp, env=env2,
                   capture_output=True, text=True, timeout=60)
print(p.stdout.replace("\033[H\033[2J", "<CLR>")[-600:], p.stderr)

# Ctrl-C during countdown + clipboard changed by another app
env3 = dict(env, VAULT_CLIPBOARD_TTL="15")
proc = subprocess.Popen([sys.executable, pm.__file__], stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE, env=env3, text=True)
proc.stdin.write("masterkey1\ns\nmy site\nl\n"); proc.stdin.flush()
time.sleep(2); open(clip, "w").write("other app"); proc.send_signal(signal.SIGINT)
time.sleep(1); proc.stdin.write("q\n"); proc.stdin.close()
print(proc.stdout.read()[-400:]); print("clipboard now:", repr(open(clip).read()))
