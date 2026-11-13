"""Persistent storage for API-added mocks and template sets.

Layout (both backends use the same logical keys):
  __hmock_internal:templates            JSON list of base API-added mocks
  __hmock_internal:template_sets:<set>  JSON list of the mocks in <set>

With an external Redis (HM_REDIS_TYPE=redis) the keys live in Redis.  With the
embedded memory backend they are kept in a JSON file so they survive restarts.
"""
import json
import os
import tempfile
import threading

RESERVED_PREFIX = '__hmock_internal'
INTERNAL_PREFIX = '__hmock_internal:'
TEMPLATES_KEY = INTERNAL_PREFIX + 'templates'
SETS_PREFIX = INTERNAL_PREFIX + 'template_sets:'


def _dumps(v):
    return json.dumps(v, default=str, ensure_ascii=False, sort_keys=False)


class FileKV(object):
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()

    def _read(self):
        try:
            with open(self.path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write(self, data):
        d = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix='.hmock_store', dir=d)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                f.write(_dumps(data))
            os.replace(tmp, self.path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def get(self, key):
        with self.lock:
            return self._read().get(key)

    def set(self, key, value):
        with self.lock:
            data = self._read()
            data[key] = value
            self._write(data)

    def delete(self, key):
        with self.lock:
            data = self._read()
            if key in data:
                del data[key]
                self._write(data)

    def keys(self, prefix):
        with self.lock:
            return sorted(k for k in self._read() if k.startswith(prefix))


class RedisKV(object):
    def __init__(self, backend):
        self.r = backend

    def get(self, key):
        return self.r.do('GET', key)

    def set(self, key, value):
        self.r.do('SET', key, value)

    def delete(self, key):
        self.r.do('DEL', key)

    def keys(self, prefix):
        pat = ''.join('\\' + c if c in '*?[]\\' else c for c in prefix) + '*'
        return sorted(self.r.do('KEYS', pat) or [])


class MockStore(object):
    def __init__(self, kv):
        self.kv = kv
        self.lock = threading.RLock()

    def _load_list(self, key):
        raw = self.kv.get(key)
        if not raw:
            return []
        try:
            v = json.loads(raw)
        except ValueError:
            return []
        return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []

    def _save_list(self, key, items):
        self.kv.set(key, _dumps(items))

    # base templates ---------------------------------------------------------
    def templates(self):
        return self._load_list(TEMPLATES_KEY)

    def upsert_templates(self, items):
        with self.lock:
            cur = self.templates()
            idx = dict((m.get('key'), i) for i, m in enumerate(cur))
            for m in items:
                k = m.get('key')
                if k in idx:
                    cur[idx[k]] = m
                else:
                    idx[k] = len(cur)
                    cur.append(m)
            self._save_list(TEMPLATES_KEY, cur)

    def delete_template(self, key):
        with self.lock:
            cur = self.templates()
            new = [m for m in cur if m.get('key') != key]
            if len(new) == len(cur):
                return False
            if new:
                self._save_list(TEMPLATES_KEY, new)
            else:
                self.kv.delete(TEMPLATES_KEY)
            return True

    def delete_templates(self):
        with self.lock:
            self.kv.delete(TEMPLATES_KEY)

    # template sets ----------------------------------------------------------
    def sets(self):
        out = []
        for k in self.kv.keys(SETS_PREFIX):
            out.append((k[len(SETS_PREFIX):], self._load_list(k)))
        return out

    def put_set(self, set_key, items):
        with self.lock:
            # de-duplicate within the set (last wins) while keeping order
            dedup = []
            done = set()
            for m in reversed(items):
                k = m.get('key')
                if k not in done:
                    done.add(k)
                    dedup.append(m)
            dedup.reverse()
            self._save_list(SETS_PREFIX + set_key, dedup)

    def delete_set(self, set_key):
        with self.lock:
            self.kv.delete(SETS_PREFIX + set_key)

    def snapshot(self):
        """Return (base_templates, [(set_key, items)]) for change detection."""
        return self.templates(), self.sets()
