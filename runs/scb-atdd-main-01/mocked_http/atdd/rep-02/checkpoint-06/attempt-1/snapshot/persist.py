"""Persistent storage for API-added mocks and template sets."""

import json
import os
import tempfile
import threading

INTERNAL_PREFIX = "__hmock_internal:"
TEMPLATES_KEY = INTERNAL_PREFIX + "templates"
SET_PREFIX = INTERNAL_PREFIX + "template_sets:"


def _dumps(v):
    return json.dumps(v, default=str)


class FileStore:
    """JSON-file backed store (used with the in-memory Redis backend)."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.data = {"templates": {}, "template_sets": {}}
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict):
                if isinstance(d.get("templates"), dict):
                    self.data["templates"] = d["templates"]
                if isinstance(d.get("template_sets"), dict):
                    self.data["template_sets"] = d["template_sets"]
        except (OSError, ValueError):
            pass

    def _save(self):
        d = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".hmock_store.")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(_dumps(self.data))
        os.replace(tmp, self.path)

    def base(self):
        with self.lock:
            return list(self.data["templates"].values())

    def sets(self):
        with self.lock:
            return {k: list(v) for k, v in sorted(self.data["template_sets"].items())}

    def upsert_base(self, mocks):
        with self.lock:
            t = self.data["templates"]
            for m in mocks:
                t.pop(m["key"], None)
                t[m["key"]] = m
            self._save()

    def delete_base(self, key):
        with self.lock:
            if key not in self.data["templates"]:
                return False
            del self.data["templates"][key]
            self._save()
            return True

    def clear_base(self):
        with self.lock:
            self.data["templates"] = {}
            self._save()

    def put_set(self, name, mocks):
        with self.lock:
            self.data["template_sets"][name] = list(mocks)
            self._save()

    def delete_set(self, name):
        with self.lock:
            existed = self.data["template_sets"].pop(name, None) is not None
            self._save()
            return existed


class RedisStore:
    """Store backed by a real Redis server under the reserved internal keyspace."""

    def __init__(self, client):
        self.c = client

    def base(self):
        flat = self.c.do("HGETALL", TEMPLATES_KEY) or []
        out = []
        for i in range(0, len(flat) - 1, 2):
            try:
                out.append(json.loads(flat[i + 1]))
            except ValueError:
                pass
        return out

    def sets(self):
        out = {}
        for k in sorted(self.c.do("KEYS", SET_PREFIX + "*") or []):
            raw = self.c.do("HGET", k, "mocks")
            try:
                v = json.loads(raw) if raw else []
            except ValueError:
                v = []
            if isinstance(v, list):
                out[k[len(SET_PREFIX):]] = v
        return out

    def upsert_base(self, mocks):
        args = []
        for m in mocks:
            args.extend([m["key"], _dumps(m)])
        if args:
            self.c.do("HSET", TEMPLATES_KEY, *args)

    def delete_base(self, key):
        return bool(self.c.do("HDEL", TEMPLATES_KEY, key))

    def clear_base(self):
        self.c.do("DEL", TEMPLATES_KEY)

    def put_set(self, name, mocks):
        self.c.do("HSET", SET_PREFIX + name, "mocks", _dumps(list(mocks)))

    def delete_set(self, name):
        return bool(self.c.do("DEL", SET_PREFIX + name))


def make_store(redis_kind, redis_client):
    if redis_kind == "redis":
        return RedisStore(redis_client)
    path = os.environ.get("HM_STORE_FILE") or os.path.join(os.getcwd(), ".hmock_store.json")
    return FileStore(path)
