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


class FileBackend(object):
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()

    def describe(self):
        return 'file:' + self.path

    def version(self):
        try:
            st = os.stat(self.path)
            return (st.st_mtime_ns, st.st_size, st.st_ino)
        except OSError:
            return None

    def _read(self):
        try:
            with open(self.path, 'r', encoding='utf-8') as fh:
                data = json.load(fh)
        except FileNotFoundError:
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
        d = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix='.hmock-store-', dir=d)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as fh:
                fh.write(_dumps(data))
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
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
    """The store lives outside the templates directory (so tools that clean
    or rewrite that directory never drop it), in a file keyed by the
    templates directory so each mock set has its own persistent store."""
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


def new_backend(templates_dir):
    typ = (os.environ.get('HM_REDIS_TYPE') or 'memory').strip().lower()
    if typ == 'redis':
        return RedisBackend(redisstore.get_client())
    return FileBackend(default_store_path(templates_dir))
