"""Clipboard tests over pipes with a fake pbcopy/pbpaste; completer unit test."""
import os, signal, subprocess, sys, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import clip_test as ct  # reuse fake bin setup
import pwd_manager as pm

def drive():
    os.makedirs(os.path.join(ct.TMP, "home"))
    p = subprocess.Popen([sys.executable, ct.PROG], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         env=ct.env(2), bufsize=0)
    buf = bytearray()
    def reader():
        while True:
            d = p.stdout.read(1)
            if not d: break
            buf.extend(d)
    threading.Thread(target=reader, daemon=True).start()
    def expect(needle, t=10):
        end = time.time() + t
        start = len(buf)
        while time.time() < end:
            if needle.encode() in bytes(buf): 
                i = bytes(buf).index(needle.encode())
                out = bytes(buf[:i+len(needle)]).decode(); del buf[:i+len(needle)]
                return out
            time.sleep(0.05)
        raise AssertionError("missing %r in %r" % (needle, bytes(buf)))
    def send(s): p.stdin.write(s.encode()); p.stdin.flush()
    send("masterkey1\nmasterkey1\nmasterkey1\na\nSite\nhttp://u\nme@ex.com\npw1\n\n")
    expect("Secret saved"); send("s\nSite\n"); expect("(b)ack: ")
    send("l\n"); expect("Copied login"); assert ct.clip() == "me@ex.com"
    expect("Clipboard cleared", 6); assert ct.clip() == ""; expect("(b)ack: ")
    send("p\n"); expect("Copied password"); open(ct.CLIP, "w").write("other")
    expect("left untouched", 6); assert ct.clip() == "other"; expect("(b)ack: ")
    send("u\n"); expect("Copied URL"); time.sleep(0.2); p.send_signal(signal.SIGINT)
    expect("Clipboard cleared", 1.5); assert ct.clip() == ""; expect("(b)ack: ")
    send("o\n"); expect("pw1"); time.sleep(0.2); p.send_signal(signal.SIGINT)
    print(repr(expect("Password hidden", 1.5))); expect("(b)ack: ")
    send("q\n"); expect("Goodbye"); p.wait()

def completer():
    names = ["Git Hub @#? x", "Bank #1", "what? site", "Gmail"]
    c = pm.make_completer(names)
    def all_(t):
        r, i = [], 0
        while True:
            v = c(t, i)
            if v is None: return r
            r.append(v); i += 1
    assert all_("Git Hub @#") == ["Git Hub @#? x"], all_("Git Hub @#")
    assert all_("Bank #") == ["Bank #1"]
    assert all_("what?") == ["what? site"]
    assert all_("G") == ["Git Hub @#? x", "Gmail"]

completer(); drive(); print("ALL OK")
