import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.argv = [sys.argv[0], os.path.join(os.path.dirname(os.path.abspath(__file__)), 'redis')]
import importlib
src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 't_server.py')).read().split('for r in')[0]
exec(src)
for r in ['GET /items HTTP/1.1\r\nHost: x\r\n\r\n',
          'POST /items/1 HTTP/1.1\r\nHost: x\r\nContent-Length: 3\r\n\r\none',
          'POST /items/2 HTTP/1.1\r\nHost: x\r\nContent-Length: 3\r\n\r\ntwo',
          'POST /items/3 HTTP/1.1\r\nHost: x\r\nContent-Length: 5\r\n\r\nthree',
          'GET /items HTTP/1.1\r\nHost: x\r\n\r\n',
          'DELETE /items HTTP/1.1\r\nHost: x\r\n\r\n']:
    out, dt = req(r)
    print('%.2fs' % dt, repr(out.split('\r\n\r\n',1)[1])); print()
