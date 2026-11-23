import os, pty, sys, time, tempfile, select

PROG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pwd_manager.py")

def session(home, lines, wait=0.0):
    pid, fd = pty.fork()
    if pid == 0:
        os.environ["HOME"] = home
        os.execv(sys.executable, [sys.executable, PROG])
    out = b""
    time.sleep(0.3)
    for l in lines:
        os.write(fd, (l + "\n").encode())
        if wait: time.sleep(wait)
    end = time.time() + 30
    while time.time() < end:
        r, _, _ = select.select([fd], [], [], 0.5)
        if r:
            try:
                d = os.read(fd, 65536)
            except OSError:
                break
            if not d: break
            out += d
    os.waitpid(pid, 0)
    return out.decode(errors="replace").replace("\033[H\033[2J", "<CLR>")

home = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
o = session(home, ["masterkey1", "masterkey1", "masterkey1",
    "a", "seed", "https://seed.example.com", "me", "pw1", "n1", "n2", "",
    "cat", "a", "beforecat", "b",
    "s", "seed", "e", "n", "renamed", "e", "c", "1",
    "e", "o"] + ["edited-note-%d" % i for i in range(1, 18)] + ["",
    "e", "p", "newpw", "e", "u", "https://x", "d", "x", "", "d", "y", "q"])
print(o)
print("SECRET LEAK" if "newpw" in o or "masterkey1" in o else "no echo of secrets")
