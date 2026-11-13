"""Admin HTTP API, persistent storage of API-added mocks and template sets."""

import json
import os
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import yaml

import redisstore

TEMPLATES_KEY = redisstore.INTERNAL_PREFIX + "templates"
SETS_PREFIX = redisstore.INTERNAL_PREFIX + "template_sets:"


def env_bool(name, default):
    v = os.environ.get(name)
    if v is None or v.strip() == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "on", "t", "y")


def _dumps(v):
    return json.dumps(v, ensure_ascii=False, default=str)


class StoreError(Exception):
    pass


class Store:
    """Persists base API mocks (a hash) and template sets (one key per set)."""

    def __init__(self):
        self.client = redisstore.get_client()

    def _do(self, *args):
        try:
            return self.client.do(*args)
        except redisstore.RedisError as e:
            raise StoreError(str(e))

    def snapshot(self):
        flat = self._do("HGETALL", TEMPLATES_KEY) or []
        base = []
        for i in range(0, len(flat) - 1, 2):
            try:
                base.append(json.loads(flat[i + 1]))
            except ValueError:
                continue
        sets = {}
        for k in sorted(self._do("KEYS", SETS_PREFIX + "*") or []):
            raw = self._do("GET", k)
            if raw is None:
                continue
            try:
                items = json.loads(raw)
            except ValueError:
                continue
            if isinstance(items, list):
                sets[k[len(SETS_PREFIX):]] = items
        return base, sets

    def put_base(self, mocks):
        args = ["HSET", TEMPLATES_KEY]
        for m in mocks:
            args += [m["key"], _dumps(m)]
        if len(args) > 2:
            self._do(*args)

    def has_base(self, key):
        return self._do("HGET", TEMPLATES_KEY, key) is not None

    def delete_base(self, key):
        return int(self._do("HDEL", TEMPLATES_KEY, key) or 0)

    def delete_all_base(self):
        self._do("DEL", TEMPLATES_KEY)

    def put_set(self, name, mocks):
        self._do("SET", SETS_PREFIX + name, _dumps(mocks))

    def delete_set(self, name):
        return int(self._do("DEL", SETS_PREFIX + name) or 0)


class MockManager:
    def __init__(self, core, fs_raws, directory, handler_cls, interval=None):
        self.core = core
        self.log = core.log
        self.fs_raws = list(fs_raws)
        self.directory = directory
        self.handler_cls = handler_cls
        self.store = Store()
        self.lock = threading.RLock()
        self.signature = None
        self.active = [r for r in core.dedupe_raws(self.fs_raws)]
        if interval is None:
            try:
                interval = float(os.environ.get("HM_ADMIN_RELOAD_INTERVAL", "2"))
            except ValueError:
                interval = 2.0
        self.interval = max(interval, 0.1)

    # -- building ---------------------------------------------------------
    def _all_raws(self, base, sets):
        raws = list(self.fs_raws)
        raws += [(m, "api") for m in base]
        for name in sorted(sets):
            raws += [(m, "template_set:" + name) for m in sets[name]]
        return raws

    def _apply(self, base, sets):
        raws = self._all_raws(base, sets)
        behaviors = self.core.build_behaviors(raws, self.directory)
        self.handler_cls.behaviors = [b for b in behaviors if b.is_http()]
        setter = getattr(self.core, "set_message_behaviors", None)
        if setter is not None:
            setter(behaviors)
        self.active = self.core.dedupe_raws(raws)

    def validate(self, base, sets):
        raws = self._all_raws(base, sets)
        self.core.build_behaviors(raws, self.directory, apply=False, quiet=True)

    def reload(self, force=False):
        with self.lock:
            try:
                base, sets = self.store.snapshot()
            except StoreError as e:
                self.log.error("cannot read persisted mocks", error=str(e))
                if force and self.signature is None:
                    self._apply_fs_only()
                return
            sig = _dumps([base, sets])
            if not force and sig == self.signature:
                return
            try:
                self._apply(base, sets)
            except Exception as e:  # invalid persisted data must not kill the server
                self.log.error("invalid persisted mock definitions", error=str(e))
                if self.signature is None:
                    self._apply_fs_only()
            self.signature = sig

    def set_fs_raws(self, fs_raws):
        """Replace the filesystem definitions (hot reload) and re-apply."""
        with self.lock:
            old = self.fs_raws
            self.fs_raws = list(fs_raws)
            try:
                self.reload(force=True)
            except Exception:
                self.fs_raws = old
                raise

    def _apply_fs_only(self):
        self._apply([], {})

    def start_background_reload(self):
        def loop():
            ev = threading.Event()
            while True:
                ev.wait(self.interval)
                try:
                    self.reload()
                except Exception as e:  # pragma: no cover
                    self.log.error("background reload failed", error=str(e))

        threading.Thread(target=loop, daemon=True, name="hmock-reload").start()

    # -- mutations --------------------------------------------------------
    def add_base(self, mocks):
        with self.lock:
            base, sets = self.store.snapshot()
            idx = {m.get("key"): i for i, m in enumerate(base) if isinstance(m, dict)}
            new_base = list(base)
            for m in mocks:
                if m["key"] in idx:
                    new_base[idx[m["key"]]] = m
                else:
                    idx[m["key"]] = len(new_base)
                    new_base.append(m)
            self.validate(new_base, sets)
            self.store.put_base(mocks)
            self.reload(force=True)

    def set_set(self, name, mocks):
        with self.lock:
            base, sets = self.store.snapshot()
            new_sets = dict(sets)
            new_sets[name] = mocks
            self.validate(base, new_sets)
            self.store.put_set(name, mocks)
            self.reload(force=True)

    def delete_base(self, key):
        with self.lock:
            if not self.store.has_base(key):
                return False
            self.store.delete_base(key)
            self.reload(force=True)
            return True

    def delete_all_base(self):
        with self.lock:
            self.store.delete_all_base()
            self.reload(force=True)

    def delete_set(self, name):
        with self.lock:
            self.store.delete_set(name)
            self.reload(force=True)


class BadRequest(Exception):
    pass


def parse_payload(body, core):
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError as e:
        raise BadRequest("invalid body encoding: %s" % e)
    if text.strip() == "":
        raise BadRequest("empty request body")
    try:
        data = json.loads(text)
    except ValueError as je:
        # Fall back to YAML (possibly multi-document), as sent by omctl.
        try:
            docs = list(yaml.load_all(text, Loader=core._Loader))
        except yaml.YAMLError:
            raise BadRequest("invalid JSON body: %s" % je)
        data = []
        for doc in docs:
            if doc is None:
                continue
            if isinstance(doc, list):
                data.extend(doc)
            else:
                data.append(doc)
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise BadRequest("body must be a mock object or an array of mocks")
    for i, m in enumerate(data):
        try:
            core._validate_raw(m, "request[%d]" % i)
        except core.ConfigError as e:
            raise BadRequest(str(e))
    return data


def make_handler(manager):
    core = manager.core

    class AdminHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "hmock-admin"
        sys_version = ""

        def version_string(self):
            return self.server_version

        def log_message(self, format, *args):
            pass

        def _body(self):
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            return self.rfile.read(n) if n > 0 else b""

        def _send(self, status, obj=None):
            data = b"" if status == 204 else _dumps(obj).encode("utf-8")
            try:
                self.send_response(status)
                if status != 204:
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if data and self.command != "HEAD":
                    self.wfile.write(data)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True

        def _route(self):
            path = urllib.parse.urlsplit(self.path).path
            body = self._body()
            m = self.command.upper()
            parts = [urllib.parse.unquote(p) for p in path.strip("/").split("/")]
            if parts[:2] != ["api", "v1"] or len(parts) < 3:
                return self._send(404, {"error": "not found"})
            res, rest = parts[2], parts[3:]
            if res == "health" and not rest and m in ("GET", "HEAD"):
                return self._send(200, {"status": "OK"})
            if res == "evaluate" and not rest and m == "POST":
                import evaluate
                try:
                    payload = json.loads(body.decode("utf-8"))
                except (UnicodeDecodeError, ValueError) as e:
                    raise BadRequest("invalid JSON body: %s" % e)
                try:
                    result = evaluate.evaluate(core, payload, manager.directory)
                except evaluate.EvalError as e:
                    raise BadRequest(str(e))
                return self._send(200, result)
            if res == "templates" and not rest:
                if m == "GET":
                    with manager.lock:
                        active = list(manager.active)
                    return self._send(200, active)
                if m == "POST":
                    mocks = parse_payload(body, core)
                    manager.add_base(mocks)
                    return self._send(200, mocks)
                if m == "DELETE":
                    manager.delete_all_base()
                    return self._send(204)
            if res == "templates" and len(rest) == 1 and rest[0] and m == "DELETE":
                if manager.delete_base(rest[0]):
                    return self._send(204)
                return self._send(404, {"error": "template %r not found" % rest[0]})
            if res == "template_sets" and len(rest) == 1 and rest[0]:
                if m == "POST":
                    mocks = parse_payload(body, core)
                    manager.set_set(rest[0], mocks)
                    return self._send(200, mocks)
                if m == "DELETE":
                    manager.delete_set(rest[0])
                    return self._send(204)
            return self._send(404, {"error": "not found"})

        def handle_one(self):
            try:
                self._route()
            except BadRequest as e:
                self._send(400, {"error": str(e)})
            except core.ConfigError as e:
                self._send(400, {"error": str(e)})
            except StoreError as e:
                manager.log.error("admin storage error", error=str(e))
                self._send(500, {"error": str(e)})
            except Exception as e:
                manager.log.error("admin request failed", error=repr(e))
                self._send(400, {"error": str(e) or repr(e)})

        do_GET = do_POST = do_DELETE = do_PUT = do_PATCH = do_HEAD = handle_one

    return AdminHandler


class AdminServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def start_admin_server(host, port, manager):
    srv = AdminServer((host, port), make_handler(manager))
    threading.Thread(target=srv.serve_forever, daemon=True, name="hmock-admin").start()
    return srv
