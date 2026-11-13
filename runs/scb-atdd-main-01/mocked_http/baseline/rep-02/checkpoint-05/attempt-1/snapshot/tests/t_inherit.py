import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.argv = [sys.argv[0], os.path.join(os.path.dirname(os.path.abspath(__file__)), 'inherit')]
exec(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 't_server.py')).read().split('for r in')[0])
for r in ['GET /teapot HTTP/1.1\r\nHost: x\r\n\r\n',
          'GET /api HTTP/1.1\r\nHost: x\r\n\r\n',
          'GET /secured HTTP/1.1\r\nHost: x\r\nX-Token: prod-secret-123\r\n\r\n',
          'GET /secured HTTP/1.1\r\nHost: x\r\nX-Token: default-token\r\n\r\n',
          'GET /orphan HTTP/1.1\r\nHost: x\r\n\r\n']:
    out, dt = req(r)
    print('%.2fs' % dt, repr(out)); print()
