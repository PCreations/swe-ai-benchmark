"""In-process admin API test (socketpair based; no port binding needed).

usage: python tests/t_admin.py <workdir-with-templates-dir>
"""
import json, os, socket, sys, threading
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import hmock

WD = sys.argv[1]


def boot():
    os.environ['HM_STORE_FILE'] = os.path.join(WD, 'templates', '.hmock_store.json')
    hmock.STATE['dir'] = os.path.join(WD, 'templates')
    hmock.STATE['fs_items'] = hmock.collect_fs_items(hmock.STATE['dir'])
    hmock.STATE['snapshot'] = None
    hmock.init_store()
    hmock.reload_state(force=True, quiet=True)


def req(handler, method, path, body=''):
    raw = '%s %s HTTP/1.1\r\nHost: x\r\nContent-Length: %d\r\nConnection: close\r\n\r\n%s' % (
        method, path, len(body.encode()), body)
    a, b = socket.socketpair()

    class S: pass
    t = threading.Thread(target=lambda: (handler(b, ('127.0.0.1', 1), S()), b.close()))
    t.start(); a.sendall(raw.encode()); a.shutdown(socket.SHUT_WR)
    data = b''
    while True:
        c = a.recv(65536)
        if not c: break
        data += c
    t.join()
    head, _, body = data.decode().partition('\r\n\r\n')
    return int(head.split()[1]), body


def A(m, p, b=''):
    return req(hmock.AdminHandler, m, '/api/v1' + p, b)


def M(p):
    return req(hmock.Handler, 'GET', p)


def mock(key, path, body):
    return {'key': key, 'expect': {'http': {'method': 'GET', 'path': path}},
            'actions': [{'reply_http': {'body': body}}]}


def check(label, got, want):
    print('ok  ' if got == want else 'FAIL', label, got, '' if got == want else '(want %r)' % (want,))


boot()
check('health', A('GET', '/health'), (200, '{"status": "OK"}\n'))
yaml_body = '''- key: api1
  expect:
    http: {method: GET, path: /api}
  actions:
    - reply_http: {status_code: 201, body: api1}
- key: shared
  expect: {http: {method: GET, path: /shared}}
  actions: [{reply_http: {body: fromapi}}]
- key: bad
  expect: {http: {method: GET, path: /bad}}
  actions: [{reply_http: {body: '{{ redisDo "GET" "__hmock_internal:templates" }}'}}]
'''
check('post yaml', A('POST', '/templates', yaml_body)[0], 200)
check('post invalid field', A('POST', '/templates', '[{"key":"x","foo":1}]')[0], 400)
check('post not list', A('POST', '/templates', 'notalist')[0], 400)
check('post bad yaml', A('POST', '/templates', '[{')[0], 400)
check('post no expect', A('POST', '/templates', '[{"key":"y"}]')[0], 400)
check('api', M('/api'), (201, 'api1'))
check('shared api wins', M('/shared'), (200, 'fromapi'))
check('reserved blocked', M('/bad')[0], 500)
check('set s1', A('POST', '/template_sets/s1', json.dumps([mock('s1m', '/s1', 's1')]))[0], 200)
check('set s2', A('POST', '/template_sets/s2', json.dumps([mock('s2m', '/s2', 's2')]))[0], 200)
st, body = A('GET', '/templates')
check('list keys', sorted(m['key'] for m in json.loads(body)),
      ['api1', 'bad', 'fs1', 's1m', 's2m', 'shared'])

boot()  # simulated restart
check('restart s1', M('/s1'), (200, 's1'))
check('restart api', M('/api'), (201, 'api1'))
check('replace set s1', A('POST', '/template_sets/s1', json.dumps([mock('s1b', '/s1b', 's1b')]))[0], 200)
check('s1 old gone', M('/s1')[0], 404)
check('s1b', M('/s1b'), (200, 's1b'))
check('del set s1', A('DELETE', '/template_sets/s1')[0], 204)
check('s1b gone', M('/s1b')[0], 404)
check('s2 kept', M('/s2'), (200, 's2'))
check('del shared', A('DELETE', '/templates/shared')[0], 204)
check('shared falls back to fs', M('/shared'), (200, 'fromfs'))
check('del fs-only key 404', A('DELETE', '/templates/fs1')[0], 404)
check('del all', A('DELETE', '/templates')[0], 204)
check('api gone', M('/api')[0], 404)
check('s2 still', M('/s2'), (200, 's2'))
check('fs still', M('/fs'), (200, 'fs1'))
check('redis keys filtered', hmock.redis_do('KEYS', '*'), '')
