import socket, sys, threading
sys.path.insert(0, ".")
import config_server as cs
def run(raw):
    a, b = socket.socketpair()
    t = threading.Thread(target=lambda: (cs.Handler(b, ("x", 0), None), b.close())); t.start()
    a.sendall(raw); a.shutdown(socket.SHUT_WR)
    out = b""
    while True:
        d = a.recv(65536)
        if not d: break
        out += d
    t.join(); return out.decode()
body = b'{"scope":{},"config":{"a":1}}'
print(run(b"GET /healthz HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n"))
print(run(b"POST /v1/configs/z HTTP/1.1\r\nHost: x\r\nConnection: close\r\nContent-Length: %d\r\n\r\n" % len(body) + body))
print(run(b"POST /v1/configs/z HTTP/1.1\r\nHost: x\r\nContent-Length: 2000000\r\n\r\n{}"))
