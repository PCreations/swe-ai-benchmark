"""Checkpoint 6 in-process tests: CORS, binary payloads, hot reload, omctl.
usage: python tests/t_cp6.py <workdir with t/ and push/>"""
import os, socket, sys, threading, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WD = sys.argv[1]
os.environ['HM_CORS_ENABLED'] = 'true'
import hmock, omctl

def req(handler, raw):
    a, b = socket.socketpair()
    class S: pass
    t = threading.Thread(target=lambda: (handler(b, ('127.0.0.1', 1), S()), b.close()))
    t.start(); a.sendall(raw); a.shutdown(socket.SHUT_WR)
    data = b''
    while True:
        c = a.recv(65536)
        if not c: break
        data += c
    t.join(); return data

def G(m, p, body=b'', handler=hmock.Handler):
    return req(handler, b'%s %s HTTP/1.1\r\nHost: x\r\nContent-Length: %d\r\n\r\n%s' % (m.encode(), p.encode(), len(body), body))

d = os.path.join(WD, 't')
hmock.STATE['dir'] = d
os.environ['HM_STORE_FILE'] = os.path.join(d, '.hmock_store.json')
hmock.init_store()
hmock.reload_state(force=True, quiet=True)
print(G('GET', '/bin')); print()
print(G('OPTIONS', '/whatever')); print()
print(G('OPTIONS', '/explicit')); print()
print(G('GET', '/nope')); print()

sent = []
class FakeResp:
    status = 200
    def read(self): return b'ok'
    def __enter__(self): return self
    def __exit__(self, *a): pass
class FakeOpener:
    def open(self, r, timeout=None):
        sent.append((r.get_method(), dict(r.header_items()), r.data)); return FakeResp()
hmock._OPENER = FakeOpener()
G('GET', '/send')
for s in sent: print(s)
print()

# hot reload
with open(os.path.join(d, 'new.yaml'), 'w') as f:
    f.write("- key: hot\n  expect: {http: {path: /hot}}\n  actions: [{reply_http: {body: hot1}}]\n")
hmock.reload_state(quiet=True); print(G('GET', '/hot').split(b'\r\n\r\n')[1])
time.sleep(0.01)
with open(os.path.join(d, 'new.yaml'), 'w') as f:
    f.write("- key: hot\n  expect: {http: {path: /hot}}\n  actions: [{reply_http: {body: hot2}}]\n")
hmock.reload_state(quiet=True); print(G('GET', '/hot').split(b'\r\n\r\n')[1])
os.remove(os.path.join(d, 'new.yaml'))
hmock.reload_state(quiet=True); print(G('GET', '/hot').split(b'\r\n')[0])

# omctl via fake transport into AdminHandler
def fake_do(method, url, body=None, headers=None):
    path = url.split('18998', 1)[1]
    h = ''.join('%s: %s\r\n' % kv for kv in (headers or {}).items())
    raw = ('%s %s HTTP/1.1\r\nHost: x\r\n%sContent-Length: %d\r\n\r\n' % (method, path, h, len(body or b''))).encode() + (body or b'')
    out = req(hmock.AdminHandler, raw)
    return int(out.split()[1]), out.split(b'\r\n\r\n', 1)[1]
omctl.do_request = fake_do
print(omctl.main(['push', '-d', os.path.join(WD, 'push'), '-u', 'http://localhost:18998', '-k', 's1']))
print(G('GET', '/pushed').split(b'\r\n\r\n')[1])
print(omctl.main(['delete', '-u', 'http://localhost:18998', '-k', 's1']))
print(G('GET', '/pushed').split(b'\r\n')[0])
print(omctl.main(['push', '-d', os.path.join(WD, 'push'), '-u', 'http://localhost:18998']))
print(G('GET', '/pushed').split(b'\r\n\r\n')[1])
