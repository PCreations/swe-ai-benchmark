"""Socket-free smoke test: python tests_local/smoke.py <scratch_dir>"""
import io
import os
import shutil
import sys

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)
import textdrop as td  # noqa: E402

scratch = sys.argv[1]
os.makedirs(scratch, exist_ok=True)
for d in ("static", "docs", "templates"):
    dst = os.path.join(scratch, d)
    if os.path.isdir(dst):
        shutil.rmtree(dst)
    shutil.copytree(os.path.join(APP, d), dst)
os.chdir(scratch)


class FakeSock:
    def __init__(self, data):
        self.r = io.BytesIO(data)
        self.w = io.BytesIO()

    def makefile(self, mode, *a, **k):
        return self.r if "r" in mode else self.w

    def sendall(self, b):
        self.w.write(b)


class Srv:
    store = td.Store(":memory:")


class H(td.Handler):
    def log_message(self, *a):
        pass

    def finish(self):
        self.raw = self.request.w.getvalue()
        super().finish()


def get(u, res):
    td.RESOURCES = res
    sock = FakeSock(f"GET {u} HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n".encode())
    h = H.__new__(H)
    h.request, h.client_address, h.server = sock, ("x", 0), Srv()
    h.setup()
    h.handle()
    h.finish()
    head, _, body = h.raw.partition(b"\r\n\r\n")
    lines = head.decode().split("\r\n")
    ct = [ln.split(": ", 1)[1] for ln in lines if ln.lower().startswith("content-type")]
    return int(lines[0].split()[1]), ct[0] if ct else None, body


rb = td.Resources(False)
rd = td.Resources(True)
for u in ["/about", "/help/formatting", "/static/style.css", "/favicon.ico", "/robots.txt",
          "/static/", "/static", "/static/nope.css", "/static/../textdrop.py",
          "/static/%2e%2e/textdrop.py", "/nothing", "/"]:
    s, ct, b = get(u, rb)
    print(u, s, ct, len(b), b[:15] if s == 404 else "")
print(get("/help/formatting", rb)[2].decode()[:1200])
print(get("/robots.txt", rb)[2].decode())
with open("docs/about.md", "w") as f:
    f.write("# Changed\n\nNew para.\n")
print("debug changed:", b"<title>Changed" in get("/about", rd)[2],
      "bundled unchanged:", b"Changed" not in get("/about", rb)[2])
os.remove("static/style.css")
os.remove("docs/help/formatting.md")
with open("docs/new.md", "w") as f:
    f.write("# n")
for u in ["/static/style.css", "/help/formatting", "/new", "/about", "/favicon.ico"]:
    print("debug", u, get(u, rd)[:2])
print("bundled css", get("/static/style.css", rb)[:2])
