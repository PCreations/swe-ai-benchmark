import sys, os, socket, threading
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import datagate as dg
dg.fetch = lambda s: b"a,b\n1,x\n"
def req(raw):
    a, b = socket.socketpair()
    t = threading.Thread(target=lambda: (dg.Handler(b, ("127.0.0.1", 1), None), b.close())); t.start()
    a.sendall(raw); a.shutdown(socket.SHUT_WR)
    out = b""
    while True:
        c = a.recv(65536)
        if not c: break
        out += c
    t.join(); return out.decode()
print(req(b"GET /convert?source=http%3A%2F%2Fh%2Fa.csv HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n"))
print(req(b"GET /datasets/" + dg.dataset_id("http://h/a.csv").encode() + b" HTTP/1.1\r\nConnection: close\r\n\r\n"))
print(req(b"GET /nope HTTP/1.1\r\nConnection: close\r\n\r\n"))
print(req(b"OPTIONS /convert HTTP/1.1\r\nConnection: close\r\n\r\n"))
