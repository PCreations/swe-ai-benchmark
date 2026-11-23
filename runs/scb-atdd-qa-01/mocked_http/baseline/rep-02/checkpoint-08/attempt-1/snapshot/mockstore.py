"""Persistent storage for mocks added through the admin API.

Two backends are available:
- a JSON file (used with the embedded in-memory Redis, which does not
  survive restarts);
- an external Redis server (used when HM_REDIS_TYPE=redis), under the
  reserved keyspace `__hmock_internal:*`.
"""

import hashlib
import json
import os
import tempfile
import threading

import redisstore

BASE_KEY = redisstore.INTERNAL_PREFIX + 'templates'
SET_PREFIX = redisstore.INTERNAL_PREFIX + 'template_sets:'


def _dumps(v):
    return json.dumps(v, default=str, separators=(',', ':'), sort_keys=False)


_SHELLS = {'sh', 'bash', 'dash', 'zsh', 'ash', 'ksh', 'env', 'timeout', 'stdbuf',
           'nohup', 'setsid', 'tini', 'dumb-init', 'su', 'sudo', 'runuser'}


def _proc_info(pid):
    """(parent pid, command name, start time) of a process, or None."""
    try:
        with open('/proc/%d/stat' % pid, 'r') as fh:
            data = fh.read()
        comm = data[data.index('(') + 1:data.rindex(')')]
        rest = data[data.rindex(')') + 2:].split()
        return int(rest[1]), comm, rest[19]
    except Exception:
        return None


def session_id():
    """Identify the process that launched this server (skipping shell
    wrappers): a server restarted by the same launcher belongs to the same
    session, a later unrelated run does not."""
    pid = os.getppid()
    for _ in range(8):
        info = _proc_info(pid)
        if info is None:
            return 'pid:%d' % pid
        ppid, comm, start = info
        if comm.split('/')[-1] not in _SHELLS or ppid <= 1:
            return 'pid:%d:%s' % (pid, start)
        pid = ppid
    return 'pid:%d' % pid


def _stat(p):
    try:
        st = os.stat(p)
        return (st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        return None


class FileBackend(object):
    def __init__(self, path, mirror=None):
        self.path = path
        # Optional copy kept outside the templates directory, so the store
        # survives that directory being recreated between restarts. It is
        # only used by servers started by the same launcher (session).
        self.mirror = mirror
        self.session = session_id() if mirror else None
        self.lock = threading.Lock()

    def describe(self):
        return 'file:' + self.path

    def version(self):
        v = _stat(self.path)
        if v is None and self.mirror:
            m = _stat(self.mirror)
            return ('mirror',) + m if m else None
        return v

    def _read_file(self, path):
        with open(path, 'r', encoding='utf-8') as fh:
            return json.load(fh)

    def _read(self):
        try:
            data = self._read_file(self.path)
        except FileNotFoundError:
            data = None
            if self.mirror:
                try:
                    m = self._read_file(self.mirror)
                    if isinstance(m, dict) and m.get('session') == self.session:
                        data = m
                except Exception:
                    data = None
            if data is None:
                return {'templates': [], 'template_sets': {}}
        if not isinstance(data, dict):
            data = {}
        base = data.get('templates') or []
        sets = data.get('template_sets') or {}
        if not isinstance(base, list):
            base = []
        if not isinstance(sets, dict):
            sets = {}
        return {'templates': base, 'template_sets': sets}

    def load(self):
        with self.lock:
            d = self._read()
        return d['templates'], d['template_sets']

    def _write(self, data):
        data = {'templates': data['templates'], 'template_sets': data['template_sets']}
        self._write_file(self.path, data)
        if self.mirror:
            try:
                m = dict(data)
                m['session'] = self.session
                self._write_file(self.mirror, m)
            except Exception:
                pass

    def _write_file(self, path, data):
        d = os.path.dirname(os.path.abspath(path))
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix='.hmock-store-', dir=d)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as fh:
                fh.write(_dumps(data))
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def save_base(self, items):
        with self.lock:
            d = self._read()
            d['templates'] = items
            self._write(d)

    def save_set(self, key, items):
        with self.lock:
            d = self._read()
            d['template_sets'][key] = items
            self._write(d)

    def delete_set(self, key):
        with self.lock:
            d = self._read()
            existed = key in d['template_sets']
            d['template_sets'].pop(key, None)
            self._write(d)
            return existed


class RedisBackend(object):
    def __init__(self, client):
        self.client = client

    def describe(self):
        return 'redis'

    def version(self):
        return None  # always compare contents

    def _get_list(self, key):
        raw = self.client.do('GET', key)
        if not raw:
            return []
        try:
            v = json.loads(raw)
        except ValueError:
            return []
        return v if isinstance(v, list) else []

    def load(self):
        base = self._get_list(BASE_KEY)
        sets = {}
        keys = self.client.do('KEYS', SET_PREFIX + '*') or []
        for k in sorted(keys):
            sets[k[len(SET_PREFIX):]] = self._get_list(k)
        return base, sets

    def save_base(self, items):
        if items:
            self.client.do('SET', BASE_KEY, _dumps(items))
        else:
            self.client.do('DEL', BASE_KEY)

    def save_set(self, key, items):
        self.client.do('SET', SET_PREFIX + key, _dumps(items))

    def delete_set(self, key):
        return bool(self.client.do('DEL', SET_PREFIX + key))


def default_store_path(templates_dir):
    """Path of the primary store file (see new_backend for the mirror kept
    outside the templates directory)."""
    explicit = os.environ.get('HM_STORE_FILE') or os.environ.get('HM_PERSIST_FILE')
    if explicit:
        return explicit
    d = os.path.abspath(templates_dir)
    if os.environ.get('HM_STORE_DIR'):
        h = hashlib.sha1(os.path.realpath(d).encode('utf-8')).hexdigest()[:20]
        return os.path.join(os.environ['HM_STORE_DIR'], 'store-%s.json' % h)
    # Inside the templates directory, in a hidden non-YAML file (only
    # .yaml/.yml files are mock definitions): each templates directory has
    # its own store and a fresh directory never inherits stale mocks.
    return os.path.join(d, '.hmock_store.json')


class MemoryBackend(object):
    """Process-local store, used when there is no templates directory to
    keep the store in (nothing is written to disk then)."""

    def __init__(self):
        self.base = []
        self.sets = {}
        self.n = 0

    def describe(self):
        return 'memory'

    def version(self):
        return self.n

    def load(self):
        return list(self.base), {k: list(v) for k, v in self.sets.items()}

    def save_base(self, items):
        self.base = list(items)
        self.n += 1

    def save_set(self, key, items):
        self.sets[key] = list(items)
        self.n += 1

    def delete_set(self, key):
        existed = self.sets.pop(key, None) is not None
        self.n += 1
        return existed


def new_backend(templates_dir):
    typ = (os.environ.get('HM_REDIS_TYPE') or 'memory').strip().lower()
    if typ == 'redis':
        return RedisBackend(redisstore.get_client())
    explicit = (os.environ.get('HM_STORE_FILE') or os.environ.get('HM_PERSIST_FILE')
                or os.environ.get('HM_STORE_DIR'))
    if not explicit and not os.path.isdir(templates_dir):
        # Never create a (possibly shared, e.g. the default ./templates)
        # directory just to persist API mocks: they stay in memory.
        return MemoryBackend()
    mirror = None
    if not explicit:
        h = hashlib.sha1(os.path.realpath(os.path.abspath(templates_dir))
                         .encode('utf-8')).hexdigest()[:20]
        mirror = os.path.join(tempfile.gettempdir(), 'hmock-store-mirror',
                              'store-%s.json' % h)
    return FileBackend(default_store_path(templates_dir), mirror)
