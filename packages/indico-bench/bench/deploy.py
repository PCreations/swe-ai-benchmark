"""v2: deploy a workspace's Indico as a running web application, for the browser QA oracle.

A deployment: an empty database, an indico.conf outside the workspace, `indico db prepare`, web assets built
(webpack, from node modules installed beforehand), seed data (accounts with known passwords, a category, an event with
a registration form), a local SMTP catcher whose mailbox the QA may read, and `indico run` on a local port.
Usage (spike): python -m bench.deploy <workspace> <name> <port>
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from . import services
from .config import DATA

TOOLS = Path('/srv/bench/tools/bin/python')
PASSWORD = 'qa-password-123'
ACCOUNTS = (
    # (username, first name, last name, email, role)
    ('admin', 'Ada', 'Admin', 'admin@example.org', 'server administrator'),
    ('manager', 'Morgan', 'Manager', 'manager@example.org', 'manager of the event "Bench Conference 2027"'),
    ('alice', 'Alice', 'Martin', 'alice@example.org', 'regular user'),
    ('bob', 'Bob', 'Durand', 'bob@example.org', 'regular user'),
    ('carol', 'Carol', 'Petit', 'carol@example.org', 'regular user'),
)

SEED = r'''
import json, sys
from datetime import timedelta
from indico.web.flask.app import make_app
from indico.core.db import db
from indico.util.date_time import now_utc
app = make_app(testing=False)
with app.app_context(), app.test_request_context():
    from indico.modules.auth import Identity
    from indico.modules.users import User
    from indico.modules.users.operations import create_user
    from indico.modules.categories import Category
    from indico.modules.events.models.events import EventType
    from indico.modules.events.operations import create_event
    from indico.modules.events.registration.models.forms import RegistrationForm
    from indico.modules.events.registration.util import create_personal_data_fields
    from indico.modules.events.features.util import set_feature_enabled
    from flask import session, g
    accounts, password = json.loads(sys.argv[1]), sys.argv[2]
    users = {}
    for username, first, last, email, role in accounts:
        identity = Identity(provider='indico', identifier=username, password=password)
        u = create_user(email, {'first_name': first, 'last_name': last, 'affiliation': 'Bench'}, identity)
        db.session.add(u)
        users[username] = u
    db.session.flush()
    users['admin'].is_admin = True
    root = Category.get_root()
    cat = Category(title='Conferences', parent=root)
    db.session.add(cat)
    db.session.flush()
    from indico.modules.events import Event
    start = (now_utc() + timedelta(days=60)).replace(hour=8, minute=0, second=0, microsecond=0)
    event = Event(creator=users['manager'], category=cat, title='Bench Conference 2027', start_dt=start,
                  end_dt=start + timedelta(days=2), timezone='UTC', type_=EventType.conference, acl_entries=set())
    db.session.flush()
    event.update_principal(users['manager'], full_access=True)
    set_feature_enabled(event, 'registration', True)
    form = RegistrationForm(event=event, title='Participants', currency='EUR')
    create_personal_data_fields(form)
    form.start_dt = now_utc() - timedelta(days=1)
    form.end_dt = start
    db.session.add(form)
    db.session.commit()
    print(json.dumps({'event_id': event.id, 'category_id': cat.id, 'regform_id': form.id}))
'''


def _venv(ws, *args, env=None, check=True, timeout=900):
    p = subprocess.run([str(Path(ws) / '.venv/bin/' / args[0]), *args[1:]], cwd=ws, env=env, capture_output=True, text=True,
                       timeout=timeout)
    if check and p.returncode != 0:
        raise RuntimeError(f'{args[0]} {args[1] if len(args) > 1 and len(args[1]) < 40 else ""} failed: {p.stderr[-2500:]}')
    return p


def build_assets(ws, node_modules_cache):
    """Web assets of the workspace (webpack). node_modules come from a cache keyed by package-lock.json."""
    ws = Path(ws)
    nm = ws / 'node_modules'
    if not nm.exists():
        shutil.copytree(node_modules_cache, nm, symlinks=True, copy_function=os.link)
    env = {**os.environ, 'VIRTUAL_ENV': str(ws / '.venv'), 'PATH': f'{ws / ".venv/bin"}:{os.environ["PATH"]}'}
    t0 = time.time()
    p = subprocess.run([str(ws / '.venv/bin/python'), 'bin/maintenance/build-assets.py', 'indico', '--dev'], cwd=ws, env=env,
                       capture_output=True, text=True, timeout=1800)
    return {'ok': p.returncode == 0, 'seconds': round(time.time() - t0, 1), 'tail': (p.stdout + p.stderr)[-3000:]}


def node_modules_cache(ws):
    """npm ci once per package-lock.json (done by the bench, with network), reused by hard links."""
    import hashlib
    files = [f for f in ('package.json', 'package-lock.json', '.npmrc') if (Path(ws) / f).exists()]
    key = hashlib.sha256(b''.join((Path(ws) / f).read_bytes() for f in files)).hexdigest()[:16]
    cache = DATA / 'node_modules' / key
    if not (cache / 'node_modules').exists():
        tmp = cache / 'tmp'
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        for f in files:  # .npmrc holds legacy-peer-deps, without which npm ci refuses Indico's lock file
            shutil.copy(Path(ws) / f, tmp / f)
        subprocess.run(['npm', 'ci', '--no-audit', '--no-fund', '--ignore-scripts'], cwd=tmp, check=True, capture_output=True, timeout=1800)
        (tmp / 'node_modules').rename(cache / 'node_modules')
        shutil.rmtree(tmp, ignore_errors=True)
    return cache / 'node_modules'


class Deployment:
    # The QA's Bash runs in a sandbox with its own network; it reaches the deployment through the sandbox's proxy,
    # which runs on the host. So the deployment is addressed by a host name (in the host's /etc/hosts), the only domain
    # the QA's sandbox allows.
    # The sandbox proxy refuses names that resolve to a loopback address, so the name points at the Docker bridge
    # address (172.17.0.1 in /etc/hosts) and the server listens there.
    HOST = 'indico-qa.test'
    LISTEN = '172.17.0.1'

    def __init__(self, ws, name, port, smtp_port, extra_conf=None, clock=None):
        self.ws, self.name, self.port, self.smtp_port = Path(ws), name, port, smtp_port
        # Settings of indico.conf the QA instance runs with, when the ticket's feature is switched on by one
        # (a tester cannot change indico.conf through the application). The QA is told about them.
        self.extra_conf = dict(extra_conf or {})
        # Clock control for time-dependent tickets (see bench/qa_clock.py), served on port + 2000.
        self.clock = clock
        self.clock_port = port + 2000
        self.dir = DATA / 'deploy' / name
        self.url = f'http://{self.HOST}:{port}'
        self.procs = []
        self.seed = None

    def write_config(self):
        d = self.dir
        for sub in ('cache', 'log', 'tmp', 'archive', 'mailbox'):
            (d / sub).mkdir(parents=True, exist_ok=True)
        uri = services.create_db(f'dep_{self.name}'.replace('-', '_').lower())
        shutil.copy(self.ws / 'indico/logging.yaml.sample', d / 'logging.yaml')
        conf = f'''SQLALCHEMY_DATABASE_URI = {uri!r}
SECRET_KEY = {os.urandom(24).hex()!r}
BASE_URL = {self.url!r}
USE_PROXY = False
DEBUG = False
CACHE_DIR = {str(d / 'cache')!r}
LOG_DIR = {str(d / 'log')!r}
TEMP_DIR = {str(d / 'tmp')!r}
STORAGE_BACKENDS = {{'default': 'fs:{d / 'archive'}'}}
ATTACHMENT_STORAGE = 'default'
REDIS_CACHE_URL = 'redis://127.0.0.1:56379/{self.port % 16}'
CELERY_BROKER = 'redis://127.0.0.1:56379/{self.port % 16}'
DISABLE_CELERY_CHECK = True
SMTP_SERVER = ('127.0.0.1', {self.smtp_port})
SMTP_USE_TLS = False
NO_REPLY_EMAIL = 'noreply@example.org'
SUPPORT_EMAIL = 'support@example.org'
DEFAULT_TIMEZONE = 'UTC'
DEFAULT_LOCALE = 'en_GB'
ENABLE_ROOMBOOKING = True
SIGNUP_CAPTCHA = False
LOCAL_MODERATION = False
''' + ''.join(f'{k} = {v!r}\n' for k, v in self.extra_conf.items())
        (d / 'indico.conf').write_text(conf)
        return {**os.environ, 'INDICO_CONFIG': str(d / 'indico.conf'), 'PATH': f'{self.ws / ".venv/bin"}:{os.environ["PATH"]}'}

    def start(self):
        env = self.write_config()
        # A fresh Redis database too: Celery tasks queued by an earlier deployment would point to objects of another
        # database (the compose Redis is shared; each deployment uses database port % 16).
        subprocess.run(['docker', 'exec', 'indico-bench-redis-1', 'redis-cli', '-n', str(self.port % 16), 'FLUSHDB'], capture_output=True)
        if not any((self.ws / 'indico/translations').glob('*/LC_MESSAGES/messages.mo')):
            # The command changed over Indico's history (2023 commits: `compile-catalog`, a distutils wrapper).
            for cmd in (('indico', 'i18n', 'compile', 'indico'), ('indico', 'i18n', 'compile-catalog'),
                        ('pybabel', 'compile', '-d', 'indico/translations')):
                if _venv(self.ws, *cmd, env=env, check=False, timeout=1800).returncode == 0:
                    break
            else:
                raise RuntimeError('translations could not be compiled')
        _venv(self.ws, 'indico', 'db', 'prepare', env=env)
        out = _venv(self.ws, 'python', '-c', SEED, json.dumps(ACCOUNTS), PASSWORD, env=env).stdout
        self.seed = json.loads(out.strip().splitlines()[-1])
        logf = (self.dir / 'log' / 'smtp.log').open('w')
        self.procs.append(subprocess.Popen([str(TOOLS), '-m', 'aiosmtpd', '-n', '-l', f'127.0.0.1:{self.smtp_port}', '-c',
                                            'aiosmtpd.handlers.Mailbox', str(self.dir / 'mailbox' / 'maildir')],
                                           stdout=logf, stderr=subprocess.STDOUT, start_new_session=True))
        # Emails (and other background jobs) go through Celery: one worker, so that notifications reach the mailbox.
        # C_FORCE_ROOT: the bench runs as root in a throwaway container.
        logc = (self.dir / 'log' / 'celery.log').open('w')
        self.procs.append(subprocess.Popen([str(self.ws / '.venv/bin/indico'), 'celery', 'worker', '--concurrency', '1', '-l', 'warning'],
                                           cwd=self.ws, env={**env, 'C_FORCE_ROOT': '1'}, stdout=logc, stderr=subprocess.STDOUT, start_new_session=True))
        logw = (self.dir / 'log' / 'server.log').open('w')
        self.procs.append(subprocess.Popen([str(self.ws / '.venv/bin/indico'), 'run', '-h', self.LISTEN, '-p', str(self.port), '--url', self.url, '-q'],
                                           cwd=self.ws, env=env, stdout=logw, stderr=subprocess.STDOUT, start_new_session=True))
        if self.clock:
            logk = (self.dir / 'log' / 'clock.log').open('w')
            self.procs.append(subprocess.Popen([str(TOOLS), '-m', 'bench.qa_clock', str(self.ws / '.venv/bin/python'), env['INDICO_CONFIG'],
                                                self.LISTEN, str(self.clock_port), json.dumps(self.clock), str(self.dir / 'log' / 'clock-runs.log')],
                                               cwd=Path(__file__).resolve().parent.parent, stdout=logk, stderr=subprocess.STDOUT, start_new_session=True))
        for _ in range(120):
            try:
                req = urllib.request.Request(f'http://{self.LISTEN}:{self.port}/', headers={'Host': f'{self.HOST}:{self.port}'})
                with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=5) as r:
                    if r.status == 200:
                        return self.info()
            except Exception:  # noqa: BLE001 - server not up yet
                time.sleep(1)
        raise RuntimeError(f'Indico did not start: {(self.dir / "log" / "server.log").read_text()[-2000:]}')

    def attach_mailbox(self, target):
        """Expose the SMTP catcher's messages to the QA as plain files in `target`: a symlink-free copy kept in sync
        by a background thread (the QA's sandbox cannot read the deployment's own directory)."""
        import threading
        target = Path(target)
        target.mkdir(parents=True, exist_ok=True)
        src = self.dir / 'mailbox' / 'maildir'

        def sync():
            while not self._stop_sync.is_set():
                for sub in ('new', 'cur'):
                    for f in (src / sub).glob('*') if (src / sub).exists() else []:
                        dest = target / (f.name.split(':')[0] + '.eml')
                        if not dest.exists():
                            shutil.copy(f, dest)
                self._stop_sync.wait(2)

        self._stop_sync = threading.Event()
        threading.Thread(target=sync, daemon=True).start()

    def info(self):
        return {'url': self.url, 'password': PASSWORD, 'accounts': [dict(zip(('username', 'first_name', 'last_name', 'email', 'role'), a, strict=True)) for a in ACCOUNTS],
                'mailbox': str(self.dir / 'mailbox' / 'maildir'), 'config': self.extra_conf,
                'clock_url': f'http://{self.HOST}:{self.clock_port}/advance-clock' if self.clock else None, **(self.seed or {})}

    def stop(self):
        if getattr(self, '_stop_sync', None):
            self._stop_sync.set()
        for p in self.procs:
            try:
                os.killpg(p.pid, signal.SIGTERM)
                p.wait(timeout=20)
            except Exception:  # noqa: BLE001
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except Exception:  # noqa: BLE001
                    pass
        services.drop_db(f'dep_{self.name}'.replace('-', '_').lower())


if __name__ == '__main__':
    ws, name, port = sys.argv[1], sys.argv[2], int(sys.argv[3])
    t0 = time.time()
    dep = Deployment(ws, name, port, port + 1000)
    print(json.dumps(dep.start(), indent=1), round(time.time() - t0, 1), 's')
    input('running; press enter to stop') if sys.stdin.isatty() else time.sleep(5)
    dep.stop()
