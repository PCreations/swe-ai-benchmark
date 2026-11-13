import sys, os, socket, threading, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import hmock
hmock.STATE['mocks'] = hmock.load_mocks(sys.argv[1])
def req(raw):
    a, b = socket.socketpair()
    class S: pass
    t = threading.Thread(target=lambda: (hmock.Handler(b, ('127.0.0.1', 1), S()), b.close()))
    t.start(); a.sendall(raw.encode()); a.shutdown(socket.SHUT_WR)
    t0 = time.time(); data = b''
    while True:
        c = a.recv(65536)
        if not c: break
        data += c
    t.join(); return data.decode(), time.time() - t0
for r in ['GET /ping HTTP/1.1\r\nHost: x\r\n\r\n',
          'GET /token HTTP/1.1\r\nHost: x\r\nX-Token: t1234\r\n\r\n',
          'GET /token HTTP/1.1\r\nHost: x\r\nx-token: bad\r\n\r\n',
          'POST /api/v1/42/resource?foo=bar HTTP/1.1\r\nHost: x\r\nContent-Length: 7\r\n\r\n{"x":1}',
          'GET /nope HTTP/1.1\r\nHost: x\r\n\r\n']:
    out, dt = req(r)
    print('%.2fs' % dt, repr(out)); print()
