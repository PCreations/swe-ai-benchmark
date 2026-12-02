"""v2: the QA's clock control, for tickets whose behaviour depends on time passing (Track S step S6: payment deadlines
of waiting-list offers, checked by a periodic background job).

A tester cannot wait hours, and the periodic job does not run on the QA instance (no Celery beat). A human tester
would ask for the same thing: "make N hours pass, then run the job". This small HTTP server, reachable by the QA on
the deployment's host name, does exactly that, through the ticket's Expected interface only (the same way the hidden
tests do): it moves the stored deadlines named in the task N hours earlier, then calls the background job once.

    POST /advance-clock?hours=N   ->  200 "done: <k> deadline(s) moved N hour(s) earlier; background check ran"
                                      500 "the background check failed" (details in the deployment's log only)

Usage: python -m bench.qa_clock <venv python> <indico.conf> <listen host> <port> <clock json> <log file>
clock json: {"shift": [["module", "Model", "column"], ...], "run": "module:function"}
"""
import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

SCRIPT = r'''
import importlib, json, sys
from datetime import timedelta
from indico.web.flask.app import make_app
from indico.core.db import db
clock, hours = json.loads(sys.argv[1]), float(sys.argv[2])
app = make_app(testing=False)
# An application context only, as in Celery: no request context. The job is called as the scheduler would call it
# (the task's own wrapper sets up whatever context the task declares), so code that wrongly needs a web request fails
# here as it would in production. (A request context here hid such failures from the QA in S6-A-r1 and S6-C-r1.)
with app.app_context():
    moved = 0
    for mod, model, col in clock['shift']:
        cls = getattr(importlib.import_module(mod), model)
        column = getattr(cls, col)
        for obj in cls.query.filter(column.isnot(None)):
            setattr(obj, col, getattr(obj, col) - timedelta(hours=hours))
            moved += 1
    db.session.commit()
    mod, fn = clock['run'].split(':')
    getattr(importlib.import_module(mod), fn)()
    db.session.commit()
    print(json.dumps({'moved': moved}))
'''


def main(py, conf, host, port, clock, log):
    class H(BaseHTTPRequestHandler):
        def _send(self, code, text):
            body = (text + '\n').encode()
            self.send_response(code)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            self._send(200, 'POST /advance-clock?hours=N makes N hours pass for the payment deadlines, then runs the '
                            'background check once.')

        def do_POST(self):  # noqa: N802
            u = urlparse(self.path)
            if u.path.rstrip('/') != '/advance-clock':
                return self._send(404, 'not found')
            try:
                hours = float(parse_qs(u.query).get('hours', ['0'])[0])
                assert 0 <= hours <= 24 * 365
            except Exception:  # noqa: BLE001
                return self._send(400, 'hours must be a number between 0 and 8760')
            r = subprocess.run([py, '-c', SCRIPT, json.dumps(clock), str(hours)], env={**os.environ, 'INDICO_CONFIG': conf},
                               capture_output=True, text=True, timeout=300)
            with open(log, 'a') as f:
                f.write(f'--- advance-clock hours={hours} rc={r.returncode}\n{r.stdout[-3000:]}\n{r.stderr[-6000:]}\n')
            if r.returncode != 0:
                return self._send(500, 'the background check failed')
            moved = json.loads(r.stdout.strip().splitlines()[-1])['moved']
            self._send(200, f'done: {moved} deadline(s) moved {hours:g} hour(s) earlier; background check ran')

        def log_message(self, *a):
            pass

    ThreadingHTTPServer((host, int(port)), H).serve_forever()


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], json.loads(sys.argv[5]), sys.argv[6])
