"""Admin API, persistent storage of API-added mocks and template sets."""
import hashlib
import json
import os
import threading
from http.server import BaseHTTPRequestHandler
from urllib.parse import unquote, urlsplit

import yaml

from redisstore import INTERNAL_PREFIX, RedisError

BASE_KEY = INTERNAL_PREFIX + "templates"
SET_PREFIX = INTERNAL_PREFIX + "template_sets:"
RELOAD_INTERVAL = 1.0


class BadRequest(Exception):
    pass


def _pairs(flat):
    flat = list(flat or [])
    return [(_str(flat[i]), _str(flat[i + 1])) for i in range(0, len(flat) - 1, 2)]


def _str(v):
    return v.decode("utf-8", "replace") if isinstance(v, bytes) else str(v)


class Store:
    """Persists mock definitions in the configured Redis backend.

    ``ns`` scopes the keys to one instance identity (used with a shared,
    external Redis; the embedded store is already scoped by its file)."""

    def __init__(self, backend, ns=""):
        self.backend = backend
        self.ns = ns or ""

    def _base_key(self, ns=None):
        ns = self.ns if ns is None else ns
        return (INTERNAL_PREFIX + ns + ":templates") if ns else BASE_KEY

    def _set_prefix(self, ns=None):
        ns = self.ns if ns is None else ns
        return (INTERNAL_PREFIX + ns + ":template_sets:") if ns else SET_PREFIX

    def snapshot(self, ns=None):
        """Return (base, sets): base is [(key, json)], sets is {setKey: [(key, json)]}."""
        base = _pairs(self.backend.do("HGETALL", self._base_key(ns)))
        prefix = self._set_prefix(ns)
        sets = {}
        for k in self.backend.do("KEYS", prefix + "*") or []:
            k = _str(k)
            pairs = _pairs(self.backend.do("HGETALL", k))
            if pairs:
                sets[k[len(prefix):]] = pairs
        return base, sets

    def _write_raw(self, key, pairs):
        self.backend.do("DEL", key)
        args = []
        for k, v in pairs:
            args += [k, v]
        if args:
            self.backend.do("HSET", key, *args)

    def switch_namespace(self, ns, carry=False):
        """Follow a new instance identity; with carry, copy the current state."""
        ns = ns or ""
        if ns == self.ns:
            return
        if carry:
            base, sets = self.snapshot()
            old_sets = set(self.snapshot(ns)[1])
            self._write_raw(self._base_key(ns), base)
            for set_key in old_sets - set(sets):
                self.backend.do("DEL", self._set_prefix(ns) + set_key)
            for set_key, pairs in sets.items():
                self._write_raw(self._set_prefix(ns) + set_key, pairs)
        self.ns = ns

    def put_base(self, items):
        args = []
        for key, raw in items:
            args += [key, json.dumps(raw, default=str)]
        if args:
            self.backend.do("HSET", self._base_key(), *args)

    def delete_base(self, key):
        return int(self.backend.do("HDEL", self._base_key(), key) or 0)

    def clear_base(self):
        self.backend.do("DEL", self._base_key())

    def replace_set(self, set_key, items):
        k = self._set_prefix() + set_key
        self.backend.do("DEL", k)
        args = []
        for key, raw in items:
            args += [key, json.dumps(raw, default=str)]
        if args:
            self.backend.do("HSET", k, *args)

    def delete_set(self, set_key):
        return int(self.backend.do("DEL", self._set_prefix() + set_key) or 0)


def _decode_items(pairs, source, out):
    for _, data in pairs:
        try:
            raw = json.loads(data)
        except ValueError:
            continue
        out.append((raw, source))


def fs_fingerprint(root):
    """Digest of every file (path + content) under root, following symlinks."""
    h = hashlib.sha256()
    seen = set()

    def walk(d, rel):
        try:
            real = os.path.realpath(d)
            if real in seen:
                return
            seen.add(real)
            names = sorted(os.listdir(d))
        except OSError:
            h.update(b"\1missing\0" + rel.encode("utf-8", "replace"))
            return
        for name in names:
            if name.startswith(".hmock_store-"):
                continue  # persisted store file, not a template
            path = os.path.join(d, name)
            r = rel + "/" + name
            if os.path.isdir(path):
                h.update(b"\2dir\0" + r.encode("utf-8", "replace"))
                walk(path, r)
                continue
            try:
                with open(path, "rb") as f:
                    data = f.read()
            except OSError:
                continue
            h.update(b"\3file\0" + r.encode("utf-8", "replace") + b"\0"
                     + hashlib.sha256(data).digest())

    walk(root, "")
    return h.hexdigest()


class Registry:
    """Holds the active behavior list built from filesystem + persisted mocks."""

    def __init__(self, hm, store, root, fs_entries):
        self.hm = hm  # hmock module (build helpers, logger)
        self.store = store
        self.root = root
        self.fs_entries = fs_entries
        self.behaviors = []
        self.definitions = []
        self.lock = threading.RLock()
        self._last_snapshot = None
        self._store_error = None
        self._mutated = False

    def set_initial_snapshot(self, snap):
        self._last_snapshot = snap

    def set_fs_fingerprint(self, fp):
        self._fs_fp = fp

    def reload_fs(self):
        """Re-read the templates directory when its content changed."""
        fp = fs_fingerprint(self.root)
        if fp == getattr(self, "_fs_fp", None):
            return
        self._fs_fp = fp
        try:
            entries = self.hm.load_fs_entries(self.root, reject=self.hm._plain_reject)
            self.hm.build_behaviors(list(entries), self.root, reject=self.hm._plain_reject,
                                    apply=False, quiet=True)
        except self.hm.InvalidMock as e:
            self.hm.log.error("templates directory reload failed, keeping previous mocks",
                              error=str(e))
            return
        with self.lock:
            self.fs_entries = entries
            self._rebind_store()
            self._fs_dirty = True
            self.reload(force=True)

    def _rebind_store(self):
        """The persisted state follows the instance's current filesystem mocks.

        API mutations made by this process are carried over to the store of
        the new filesystem content; state this process merely inherited from
        the previous content (e.g. an unrelated earlier instance) is not."""
        rebind = getattr(self.store.backend, "rebind", None)
        if rebind is None:
            ns_fn = getattr(self.hm, "store_namespace", None)
            if ns_fn is not None and self.store.ns:
                try:
                    self.store.switch_namespace(ns_fn(self.root), carry=self._mutated)
                except Exception as e:  # noqa: BLE001
                    self.hm.log.warn("failed to switch persistent mock store", error=str(e))
            return
        try:
            rebind(self.hm._store_path(self.root), carry=self._mutated)
        except Exception as e:  # noqa: BLE001
            self.hm.log.warn("failed to switch persistent mock store", error=str(e))

    # -- building ---------------------------------------------------------
    def _entries(self, base, sets):
        entries = list(self.fs_entries)
        _decode_items(base, "api:templates", entries)
        for set_key in sorted(sets):
            _decode_items(sets[set_key], "api:template_sets:" + set_key, entries)
        return entries

    def _read_snapshot(self):
        try:
            snap = self.store.snapshot()
            if self._store_error is not None:
                self.hm.log.info("persistent mock store reachable again")
            self._store_error = None
            return snap
        except (RedisError, OSError) as e:
            if self._store_error is None:
                self.hm.log.warn("failed to read persisted mocks", error=str(e))
            self._store_error = str(e)
            return None

    def reload(self, force=False):
        with self.lock:
            snap = self._read_snapshot()
            if snap is None:
                if getattr(self, "_fs_dirty", False) and self._last_snapshot is not None:
                    snap = self._last_snapshot
                elif self._last_snapshot is not None or not force:
                    return
                else:
                    snap = ([], {})
            self._fs_dirty = False
            if not force and snap == self._last_snapshot:
                return
            entries = self._entries(*snap)
            try:
                behaviors, defs = self.hm.build_behaviors(
                    entries, self.root, reject=self.hm._plain_reject, quiet=True)
            except self.hm.InvalidMock as e:
                self.hm.log.error("persisted mocks rejected, keeping filesystem mocks",
                                  error=str(e))
                behaviors, defs = self.hm.build_behaviors(
                    list(self.fs_entries), self.root, reject=self.hm._plain_reject, quiet=True)
            self.behaviors = behaviors
            self.definitions = defs
            self._last_snapshot = snap
            self.hm.log.info("mocks reloaded", count=len(behaviors),
                             persisted=len(snap[0]) + sum(len(v) for v in snap[1].values()))

    def start_watcher(self, interval=RELOAD_INTERVAL, hot_reload=False):
        def loop():
            ev = threading.Event()
            while not ev.wait(interval):
                if hot_reload:
                    try:
                        self.reload_fs()
                    except Exception as e:  # noqa: BLE001
                        self.hm.log.error("templates directory reload failed", error=str(e))
                try:
                    self.reload()
                except Exception as e:  # noqa: BLE001
                    self.hm.log.error("mock reload failed", error=str(e))
        threading.Thread(target=loop, daemon=True, name="hmock-reload").start()

    # -- validation -------------------------------------------------------
    def parse_items(self, body):
        text = body.decode("utf-8-sig", "replace") if isinstance(body, bytes) else body
        if not text.strip():
            raise BadRequest("request body must contain mock definitions")
        try:
            docs = [json.loads(text)]
        except ValueError:
            try:
                docs = list(yaml.safe_load_all(text))
            except yaml.YAMLError as e:
                raise BadRequest("invalid mock definitions: %s" % e)
        items = []
        for doc in docs:
            if doc is None:
                continue
            items.extend(doc if isinstance(doc, list) else [doc])
        out = []
        for raw in items:
            try:
                checked = self.hm._check_entry(raw, "api", self.hm._plain_reject)
            except self.hm.InvalidMock as e:
                raise BadRequest("invalid mock: %s" % e)
            try:
                json.loads(json.dumps(raw, default=str))
            except (TypeError, ValueError) as e:
                raise BadRequest("invalid mock: %s" % e)
            out.append((checked["key"], raw))
        return out

    def validate(self, base, sets):
        try:
            self.hm.build_behaviors(self._entries(base, sets), self.root,
                                    reject=self.hm._plain_reject, apply=False, quiet=True)
        except self.hm.InvalidMock as e:
            raise BadRequest("invalid mock: %s" % e)

    # -- mutations --------------------------------------------------------
    def post_templates(self, body):
        items = self.parse_items(body)
        with self.lock:
            base, sets = self.store.snapshot()
            merged = dict(base)
            for key, raw in items:
                merged[key] = json.dumps(raw, default=str)
            self.validate(list(merged.items()), sets)
            self._mutated = True
            self.store.put_base(items)
            self.reload(force=True)
        return [raw for _, raw in items]

    def post_set(self, set_key, body):
        items = self.parse_items(body)
        with self.lock:
            base, sets = self.store.snapshot()
            sets = dict(sets)
            d = {}
            for key, raw in items:
                d[key] = json.dumps(raw, default=str)
            sets[set_key] = list(d.items())
            self.validate(base, sets)
            self._mutated = True
            self.store.replace_set(set_key, items)
            self.reload(force=True)
        return [raw for _, raw in items]

    def delete_template(self, key):
        with self.lock:
            self._mutated = True
            n = self.store.delete_base(key)
            self.reload(force=True)
        return n

    def delete_all(self):
        with self.lock:
            self._mutated = True
            self.store.clear_base()
            self.reload(force=True)

    def delete_set(self, set_key):
        with self.lock:
            self._mutated = True
            self.store.delete_set(set_key)
            self.reload(force=True)


def make_admin_handler(registry, log):
    class AdminHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "hmock-admin"
        sys_version = ""

        def log_message(self, fmt, *args):
            pass

        def _body(self):
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            return self.rfile.read(n) if n > 0 else b""

        def _send(self, status, obj=None):
            body = b"" if obj is None else json.dumps(obj, default=str).encode("utf-8")
            self.send_response(status)
            if obj is not None:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if body and self.command != "HEAD":
                self.wfile.write(body)
            self.wfile.flush()

        def _route(self):
            path = urlsplit(self.path).path.rstrip("/") or "/"
            method = self.command
            body = self._body()
            parts = path.split("/")
            # ['', 'api', 'v1', resource, (key)]
            if len(parts) < 4 or parts[1] != "api" or parts[2] != "v1":
                return self._send(404, {"error": "not found"})
            resource = parts[3]
            rest = "/".join(parts[4:])
            key = unquote(rest) if rest else None
            if resource == "health" and key is None:
                if method in ("GET", "HEAD"):
                    return self._send(200, {"status": "OK"})
                return self._send(405, {"error": "method not allowed"})
            if resource == "templates":
                if key is None:
                    if method == "GET":
                        return self._send(200, list(registry.definitions))
                    if method == "POST":
                        return self._send(200, registry.post_templates(body))
                    if method == "DELETE":
                        registry.delete_all()
                        return self._send(204)
                    return self._send(405, {"error": "method not allowed"})
                if method == "DELETE":
                    if registry.delete_template(key) == 0:
                        return self._send(404, {"error": "template %s not found" % key})
                    return self._send(204)
                return self._send(405, {"error": "method not allowed"})
            if resource == "evaluate" and key is None:
                if method != "POST":
                    return self._send(405, {"error": "method not allowed"})
                import evaluate
                status, obj = evaluate.evaluate(registry.hm, registry.root, body)
                return self._send(status, obj)
            if resource == "template_sets" and key:
                if method == "POST":
                    return self._send(200, registry.post_set(key, body))
                if method == "DELETE":
                    registry.delete_set(key)
                    return self._send(204)
                return self._send(405, {"error": "method not allowed"})
            return self._send(404, {"error": "not found"})

        def _handle(self):
            try:
                self._route()
            except BadRequest as e:
                self._send(400, {"error": str(e)})
            except (RedisError, OSError) as e:
                log.error("admin request failed", error=str(e))
                self._send(500, {"error": str(e)})
            log.info("admin request", http_method=self.command, http_path=self.path)

        def __getattr__(self, name):
            if name.startswith("do_"):
                return self._handle
            raise AttributeError(name)

    return AdminHandler
