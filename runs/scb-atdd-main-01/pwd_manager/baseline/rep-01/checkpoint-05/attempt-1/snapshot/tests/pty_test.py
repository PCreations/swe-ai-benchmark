"""Drive pwd_manager.py through a pseudo-terminal (completion, Ctrl-C, clipboard)."""
import os, pty, select, signal, sys, tempfile, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Session:
    def __init__(self, env):
        pid, fd = pty.fork()
        if pid == 0:
            os.execve(sys.executable, [sys.executable, os.path.join(ROOT, "pwd_manager.py")], env)
        self.pid, self.fd, self.buf = pid, fd, ""

    def expect(self, text, timeout=10):
        end = time.time() + timeout
        while text not in self.buf:
            r, _, _ = select.select([self.fd], [], [], max(0, end - time.time()))
            if not r:
                raise AssertionError(f"timeout waiting for {text!r}; got:\n{self.buf[-800:]}")
            try:
                self.buf += os.read(self.fd, 4096).decode(errors="replace")
            except OSError:
                raise AssertionError(f"EOF waiting for {text!r}; got:\n{self.buf[-800:]}")
        idx = self.buf.index(text) + len(text)
        before, self.buf = self.buf[:idx], self.buf[idx:]
        return before

    def send(self, s):
        os.write(self.fd, s.encode())


def main(fakebin):
    home = tempfile.mkdtemp()
    clip = os.path.join(home, "clip")
    env = dict(os.environ, HOME=home, FAKECLIP=clip, PATH=fakebin + ":" + os.environ["PATH"],
               VAULT_CLIPBOARD_TTL="2", VAULT_HIDE_DELAY="1")
    s = Session(env)
    s.expect("master key: "); s.send("abcdefgh\r")
    s.expect("master key: "); s.send("abcdefgh\r")
    s.expect("Enter master key: "); s.send("abcdefgh\r")
    for name, login, pw in [("My Mail @home #1?", "bob@x.com", "pw12345"), ("Other", "", "")]:
        s.expect("> "); s.send("a\r")
        s.expect("Name: "); s.send(name + "\r")
        s.expect("URL: "); s.send("site.com\r")
        s.expect("Login: ")
        if login == "" :
            s.send("bo\t\r")  # completion of existing login
        else:
            s.send(login + "\r")
        out = s.expect("Password: ")
        assert "uggest" in out, out
        s.send(pw + "\r")
        s.expect("finish):"); s.send("\r")
    s.expect("> "); s.send("s\r")
    s.expect("quit): "); s.send("My Mail @h\t\r")
    out = s.expect("show password: ")
    assert "(l)ogin" in out and "(p)assword" in out and "(u)rl" in out, out
    s.send("p\r")
    s.expect("copied")
    time.sleep(0.3)
    assert open(clip).read() == "pw12345"
    s.expect("Clipboard cleared.")
    assert open(clip).read() == ""
    s.send("l\r"); s.expect("copied"); time.sleep(0.3)
    os.kill(s.pid, signal.SIGINT)
    s.expect("Clipboard cleared.")
    s.send("u\r"); s.expect("copied"); time.sleep(0.3)
    open(clip, "w").write("other app")
    s.expect("changed")
    assert open(clip).read() == "other app"
    s.expect("show password: ")
    s.send("o\r")
    out = s.expect("show password: ")
    assert "pw12345" in out and "************" in out, out
    s.send("b\r"); s.expect("> "); s.send("s\r")
    s.expect("quit): "); s.send("Oth\t\r")
    out = s.expect("back to menu")
    out += s.expect(": ")
    assert "bob@x.com" in out and "(p)assword" not in out and "show password" not in out, out
    s.send("b\r"); s.expect("> "); s.send("q\r"); s.expect("Goodbye")
    print("PTY OK")


if __name__ == "__main__":
    main(sys.argv[1])
