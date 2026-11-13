"""Auto-lock, manual lock, erase, -k and config guard tests (pty and pipe)."""
import os, subprocess, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pty_test import Session, ROOT

PM = os.path.join(ROOT, "pwd_manager.py")


class ArgSession(Session):
    def __init__(self, env, args):
        import pty
        pid, fd = pty.fork()
        if pid == 0:
            os.execve(sys.executable, [sys.executable, PM] + args, env)
        self.pid, self.fd, self.buf = pid, fd, ""


def wait(s):
    _, st = os.waitpid(s.pid, 0)
    return os.waitstatus_to_exitcode(st)


def main():
    home = tempfile.mkdtemp()
    env = dict(os.environ, HOME=home)
    # setup + idle lock at main menu (pipe)
    p = subprocess.Popen([sys.executable, PM, "-a", "2"], env=env, stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, text=True, bufsize=0)
    p.stdin.write("abcdefgh\nabcdefgh\nabcdefgh\n"); p.stdin.flush()
    import select as sel
    buf = ""; t = time.time()
    while "inactivity" not in buf and time.time() - t < 6:
        r, _, _ = sel.select([p.stdout], [], [], 0.2)
        if r:
            buf += os.read(p.stdout.fileno(), 4096).decode()
    assert "inactivity" in buf and time.time() - t < 4.5, buf
    assert buf.split("inactivity")[1].count("Vault Password Manager") >= 1
    p.stdin.write("abcdefgh\nx\n"); time.sleep(1.2); p.stdin.write("x\n"); time.sleep(1.2)
    p.stdin.write("x\n"); time.sleep(1.2); p.stdin.write("l\nabcdefgh\nq\n")
    out, _ = p.communicate(timeout=10)
    assert out.count("inactivity") == 0 and "Vault locked." in out and "[l] lock" in out, out
    assert "Goodbye" in out
    try:
        import pty; os.close(pty.openpty()[0])
    except OSError:
        print("pty unavailable; skipping tty checks")
        return rest(env, home)
    s = ArgSession(env, ["-a", "2"])
    s.expect("Enter master key: "); s.send("abcdefgh\r")
    s.expect("> ")
    t = time.time()
    s.expect("locked due to inactivity", timeout=5)
    assert time.time() - t < 4
    out = s.expect("Enter master key: ")
    assert "Vault Password Manager" in out
    s.send("wrongwrong\r"); s.expect("invalid"); s.expect("Enter master key: ")
    s.send("abcdefgh\r"); s.expect("[l] lock"); s.expect("> ")
    # activity resets timer
    for _ in range(3):
        time.sleep(1.2); s.send("x\r"); s.expect("> ")
    assert "inactivity" not in s.buf
    s.send("L\r"); s.expect("Vault locked."); s.expect("Enter master key: ")
    for _ in range(3):
        s.send("badbadbad\r")
    s.expect("Too many failed")
    assert wait(s) != 0
    rest(env, home)


def rest(env, home):
    # idle lock inside sub-prompt (pipe mode)
    p = subprocess.Popen([sys.executable, PM], env=env, stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, text=True)
    p.stdin.write("abcdefgh\n"); p.stdin.flush(); time.sleep(3.5)
    p.stdin.write("abcdefgh\nq\n"); p.stdin.flush()
    out, _ = p.communicate(timeout=10)
    assert "inactivity" in out and "Goodbye" in out, out
    # -k
    r = subprocess.run([sys.executable, PM, "-k"], env=env, capture_output=True, text=True)
    assert r.returncode == 0 and "export" in r.stdout.lower() and "import" in r.stdout.lower()
    # -e: invalid, then Enter -> No
    r = subprocess.run([sys.executable, PM, "-e"], env=env, input="maybe\n\n",
                       capture_output=True, text=True)
    assert "y / n" in r.stdout and r.stdout.count("y / n") == 2
    assert os.path.exists(os.path.join(home, ".vault", "vault.enc"))
    # guard
    cfg = os.path.join(home, ".vault", "config.json")
    os.rename(cfg, cfg + ".bak")
    r = subprocess.run([sys.executable, PM], env=env, input="", capture_output=True, text=True)
    assert r.returncode != 0 and "restore" in r.stdout, r.stdout
    os.rename(cfg + ".bak", cfg)
    # -e yes
    r = subprocess.run([sys.executable, PM, "-e"], env=env, input="y\n",
                       capture_output=True, text=True)
    assert r.returncode == 0 and "deleted" in r.stdout
    assert not os.path.exists(cfg) and not os.path.exists(os.path.join(home, ".vault", "vault.enc"))
    print("lock tests OK")


if __name__ == "__main__":
    main()
