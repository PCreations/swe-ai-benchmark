"""Versioned JSON configuration service.

Single-process HTTP/JSON server storing immutable config versions per
(name, scope), with activation/rollback and include-based inheritance.
"""
import argparse
import json
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

MAX_BODY = 1024 * 1024
MAX_INCLUDE_DEPTH = 64
MAX_VERSIONS = 10000


# --------------------------------------------------------------------------
# Errors & canonical JSON
# --------------------------------------------------------------------------

class ApiError(Exception):
    def __init__(self, status, code, message, details=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


def invalid(msg, **details):
    return ApiError(400, "invalid_input", msg, details)


def unprocessable(msg, **details):
    return ApiError(422, "unprocessable", msg, details)


def not_found(msg, **details):
    return ApiError(404, "not_found", msg, details)


def conflict(msg, **details):
    return ApiError(409, "conflict", msg, details)


def _normalize_numbers(value):
    if isinstance(value, dict):
        return {k: _normalize_numbers(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_numbers(v) for v in value]
    if isinstance(value, float) and value.is_integer() and abs(value) < 2 ** 63:
        return int(value)
    return value


def canonical_json(value):
    return (json.dumps(_normalize_numbers(value), sort_keys=True, ensure_ascii=False,
                       separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")


def _reject_constant(name):
    raise ValueError("invalid JSON constant %s" % name)


def parse_body(raw):
    if not raw:
        raise invalid("request body must be a JSON object")
    try:
        text = raw.decode("utf-8")
        if text.startswith("﻿"):
            raise ValueError("BOM not allowed")
        body = json.loads(text, parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError) as exc:
        raise invalid("malformed JSON body: %s" % exc)
    if not isinstance(body, dict):
        raise invalid("request body must be a JSON object")
    return body


# --------------------------------------------------------------------------
# Validation helpers
# --------------------------------------------------------------------------

def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def validate_scope(scope, field="scope", error=invalid):
    if not isinstance(scope, dict):
        raise error("%s must be an object of string to string" % field, field=field)
    for k, v in scope.items():
        if not isinstance(v, str):
            raise error("%s values must be strings" % field, field="%s.%s" % (field, k))
    return scope


def require_scope(body):
    if "scope" not in body:
        raise invalid("scope is required", field="scope")
    return validate_scope(body["scope"])


def scope_key(scope):
    return json.dumps(scope, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def validate_includes(includes):
    if not isinstance(includes, list):
        raise invalid("includes must be a list", field="includes")
    out = []
    for i, ref in enumerate(includes):
        field = "includes[%d]" % i
        if not isinstance(ref, dict):
            raise unprocessable("include reference must be an object", field=field)
        name = ref.get("name")
        if not isinstance(name, str) or not name:
            raise unprocessable("include reference name must be a non-empty string",
                                field=field + ".name")
        if "scope" not in ref:
            raise unprocessable("include reference scope is required", field=field + ".scope")
        validate_scope(ref["scope"], field + ".scope", unprocessable)
        if "version" in ref and ref["version"] is not None:
            v = ref["version"]
            if not is_int(v) or v < 1:
                raise unprocessable("include reference version must be a positive integer or null",
                                    field=field + ".version")
        extra = set(ref) - {"name", "scope", "version"}
        if extra:
            raise unprocessable("unknown include reference fields", field=field,
                                fields=sorted(extra))
        out.append(ref)
    return out


def parse_version(v, field="version"):
    if not is_int(v) or v < 1:
        raise invalid("%s must be a positive integer" % field, field=field)
    return v


# --------------------------------------------------------------------------
# Store
# --------------------------------------------------------------------------

class Pair:
    __slots__ = ("versions", "active")

    def __init__(self):
        self.versions = []  # list of {"config": ..., "includes": ...}
        self.active = None


class Store:
    def __init__(self):
        self.lock = threading.RLock()
        self.pairs = {}        # (name, scope_key) -> Pair
        self.idempotency = {}  # (name, raw body bytes) -> (scope_key, version)

    def get_pair(self, name, scope):
        pair = self.pairs.get((name, scope_key(scope)))
        if pair is None or not pair.versions:
            raise not_found("config not found", name=name, scope=scope)
        return pair

    @staticmethod
    def get_version(pair, name, scope, version):
        if version < 1 or version > len(pair.versions):
            raise not_found("version not found", name=name, scope=scope, version=version)
        return pair.versions[version - 1]

    # -- operations ------------------------------------------------------

    def create(self, name, raw, body):
        scope = require_scope(body)
        inherits = body.get("inherits_active", False)
        if inherits is None:
            inherits = False
        if not isinstance(inherits, bool):
            raise invalid("inherits_active must be a boolean", field="inherits_active")
        has_config = body.get("config") is not None
        has_includes = body.get("includes") is not None
        config = body.get("config")
        if has_config and not isinstance(config, dict):
            raise invalid("config must be a JSON object", field="config")
        includes = validate_includes(body["includes"]) if has_includes else None
        if not has_config and not inherits:
            raise invalid("config is required", field="config")

        with self.lock:
            idem_key = (name, raw)
            if idem_key in self.idempotency:
                skey, version = self.idempotency[idem_key]
                pair = self.pairs[(name, skey)]
                return {"name": name, "scope": scope, "version": version,
                        "active": pair.active == version}

            key = (name, scope_key(scope))
            pair = self.pairs.get(key)
            if inherits and pair is not None and pair.active is not None:
                base = pair.versions[pair.active - 1]
                if not has_config:
                    config = base["config"]
                else:
                    # inherit omitted config keys from the active version
                    config = overlay(base["config"], config)
                if not has_includes:
                    includes = base["includes"]
            if config is None:
                config = {}
            if includes is None:
                includes = []
            if pair is None:
                pair = Pair()
                self.pairs[key] = pair
            if len(pair.versions) >= MAX_VERSIONS:
                raise conflict("maximum number of versions reached",
                               max_versions=MAX_VERSIONS)
            pair.versions.append({"config": config, "includes": includes})
            version = len(pair.versions)
            pair.active = version
            self.idempotency[idem_key] = (key[1], version)
            return {"name": name, "scope": scope, "version": version, "active": True}

    def list_versions(self, name, body):
        scope = require_scope(body)
        with self.lock:
            pair = self.get_pair(name, scope)
            return {"name": name, "scope": scope,
                    "versions": [{"version": i + 1, "active": pair.active == i + 1}
                                 for i in range(len(pair.versions))]}

    def raw_version(self, name, version, body):
        scope = require_scope(body)
        with self.lock:
            pair = self.get_pair(name, scope)
            v = self.get_version(pair, name, scope, version)
            return {"name": name, "scope": scope, "version": version,
                    "active": pair.active == version,
                    "config": v["config"], "includes": v["includes"]}

    def active(self, name, body):
        scope = require_scope(body)
        with self.lock:
            pair = self.get_pair(name, scope)
            if pair.active is None:
                raise not_found("no active version", name=name, scope=scope)
            return self.raw_version(name, pair.active, body)

    def activate(self, name, version, body):
        scope = require_scope(body)
        with self.lock:
            pair = self.get_pair(name, scope)
            if version < 1 or version > len(pair.versions):
                raise conflict("version does not exist for this config",
                               name=name, scope=scope, version=version)
            pair.active = version
            return {"name": name, "scope": scope, "version": version, "active": True}

    def rollback(self, name, body):
        scope = require_scope(body)
        if "to_version" not in body:
            raise invalid("to_version is required", field="to_version")
        to_version = parse_version(body["to_version"], "to_version")
        with self.lock:
            pair = self.get_pair(name, scope)
            if to_version < 1 or to_version > len(pair.versions):
                raise conflict("rollback target version does not exist",
                               name=name, scope=scope, to_version=to_version)
            if pair.active is not None and to_version > pair.active:
                raise conflict("rollback target must not be newer than the active version",
                               active_version=pair.active, to_version=to_version)
            pair.active = to_version
            return {"name": name, "scope": scope, "version": to_version, "active": True}

    def resolve(self, name, body):
        scope = require_scope(body)
        version = body.get("version")
        if version is not None:
            version = parse_version(version)
        dry_run = body.get("dry_run", False)
        if dry_run is None:
            dry_run = False
        if not isinstance(dry_run, bool):
            raise invalid("dry_run must be a boolean", field="dry_run")
        with self.lock:
            resolver = Resolver(self)
            if dry_run and ("config" in body or "includes" in body):
                # Resolve a candidate (not stored) version on top of current state.
                config = body.get("config") or {}
                if not isinstance(config, dict):
                    raise invalid("config must be a JSON object", field="config")
                includes = validate_includes(body.get("includes") or [])
                result = resolver.resolve_candidate(name, scope, config, includes)
                version_used = None
            else:
                pair = self.get_pair(name, scope)
                if version is None:
                    if pair.active is None:
                        raise not_found("no active version", name=name, scope=scope)
                    version = pair.active
                self.get_version(pair, name, scope, version)
                result = resolver.resolve_root(name, scope, version)
                version_used = version
            return {"name": name, "scope": scope, "version_used": version_used,
                    "resolved_config": result,
                    "resolution_graph": [
                        {"name": n, "scope": s, "version_used": v}
                        for (n, _sk, v, s) in resolver.graph]}


# --------------------------------------------------------------------------
# Resolution
# --------------------------------------------------------------------------

def _pointer(path):
    return "".join("/" + p.replace("~", "~0").replace("/", "~1") for p in path)


def overlay(left, right):
    """Lenient deep merge used for inherits_active: right wins, objects merge."""
    out = dict(left)
    for k, rv in right.items():
        lv = out.get(k)
        if isinstance(lv, dict) and isinstance(rv, dict):
            out[k] = overlay(lv, rv)
        else:
            out[k] = rv
    return out


def deep_merge(left, right, path=()):
    """Merge right into a copy of left. Both are dicts."""
    out = dict(left)
    for k, rv in right.items():
        if k in out:
            lv = out[k]
            l_obj, r_obj = isinstance(lv, dict), isinstance(rv, dict)
            if l_obj and r_obj:
                out[k] = deep_merge(lv, rv, path + (k,))
                continue
            if l_obj != r_obj:
                raise unprocessable("incompatible types during merge",
                                    path=_pointer(path + (k,)))
        out[k] = rv
    return out


class Resolver:
    def __init__(self, store):
        self.store = store
        self.graph = []     # ordered unique (name, scope_key, version, scope)
        self.seen = set()
        self.cache = {}     # triplet -> (resolved, subgraph list)
        self.stack = []

    def _lookup(self, ref):
        name, scope = ref["name"], ref["scope"]
        pair = self.store.pairs.get((name, scope_key(scope)))
        if pair is None or not pair.versions:
            raise not_found("included config not found", name=name, scope=scope)
        version = ref.get("version")
        if version is None:
            if pair.active is None:
                raise not_found("included config has no active version",
                                name=name, scope=scope)
            version = pair.active
        self.store.get_version(pair, name, scope, version)
        return name, scope, version

    def _record(self, entries):
        for e in entries:
            key = e[:3]
            if key not in self.seen:
                self.seen.add(key)
                self.graph.append(e)

    def _resolve(self, name, scope, version, config, includes):
        """Returns (resolved, ordered subgraph entries)."""
        trip = (name, scope_key(scope), version)
        if trip in self.cache:
            return self.cache[trip]
        if version is not None and trip in self.stack:
            raise ApiError(409, "cycle_detected", "include cycle detected",
                           {"cycle": [{"name": n, "scope": json.loads(sk), "version": v}
                                      for (n, sk, v) in self.stack[self.stack.index(trip):]
                                      + [trip]]})
        if len(self.stack) > MAX_INCLUDE_DEPTH:
            raise unprocessable("include chain too deep", reason="max_depth",
                                max_depth=MAX_INCLUDE_DEPTH)
        self.stack.append(trip)
        acc = {}
        sub = []
        sub_seen = set()
        for ref in includes:
            n, s, v = self._lookup(ref)
            stored = self.store.pairs[(n, scope_key(s))].versions[v - 1]
            resolved, entries = self._resolve(n, s, v, stored["config"], stored["includes"])
            acc = deep_merge(acc, resolved)
            for e in entries:
                if e[:3] not in sub_seen:
                    sub_seen.add(e[:3])
                    sub.append(e)
        acc = deep_merge(acc, config)
        if trip not in sub_seen:
            sub.append((name, trip[1], version, scope))
        self.stack.pop()
        result = (acc, sub)
        if version is not None:
            self.cache[trip] = result
        return result

    def resolve_root(self, name, scope, version):
        stored = self.store.pairs[(name, scope_key(scope))].versions[version - 1]
        resolved, entries = self._resolve(name, scope, version,
                                          stored["config"], stored["includes"])
        self._record(entries)
        return resolved

    def resolve_candidate(self, name, scope, config, includes):
        resolved, entries = self._resolve(name, scope, None, config, includes)
        self._record(entries)
        return resolved


# --------------------------------------------------------------------------
# HTTP layer
# --------------------------------------------------------------------------

STORE = Store()

ROUTE_SIMPLE = re.compile(r"^/v1/configs/([^/]+?)(?::(versions|active|rollback|resolve))?$")
ROUTE_VERSION = re.compile(r"^/v1/configs/([^/]+)/([^/:]+)(:activate)?$")


def _name(seg):
    name = unquote(seg)
    if not name:
        raise invalid("name must be a non-empty string", field="name")
    return name


def _path_version(seg):
    try:
        v = int(seg)
    except ValueError:
        raise invalid("version must be a positive integer", field="version")
    if v < 1:
        raise invalid("version must be a positive integer", field="version")
    return v


def dispatch(method, path, raw):
    if path == "/healthz":
        if method != "GET":
            raise ApiError(405, "method_not_allowed", "method not allowed")
        return 200, {"ok": True}
    if not path.startswith("/v1/configs/"):
        raise not_found("route not found", path=path)
    if method != "POST":
        raise ApiError(405, "method_not_allowed", "method not allowed")

    m = ROUTE_VERSION.match(path)
    if m:
        name, version = _name(m.group(1)), _path_version(m.group(2))
        body = parse_body(raw)
        if m.group(3):
            return 200, STORE.activate(name, version, body)
        return 200, STORE.raw_version(name, version, body)

    m = ROUTE_SIMPLE.match(path)
    if m:
        name, action = _name(m.group(1)), m.group(2)
        body = parse_body(raw)
        if action is None:
            return 201, STORE.create(name, raw, body)
        if action == "versions":
            return 200, STORE.list_versions(name, body)
        if action == "active":
            return 200, STORE.active(name, body)
        if action == "rollback":
            return 200, STORE.rollback(name, body)
        if action == "resolve":
            return 200, STORE.resolve(name, body)
    raise not_found("route not found", path=path)


class Handler(BaseHTTPRequestHandler):
    server_version = "ConfigServer/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # keep stdout/stderr quiet
        pass

    def _send(self, status, payload, close=False):
        data = canonical_json(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        if close:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(data)

    def _send_error(self, err, close=False):
        self._send(err.status, {"error": {"code": err.code, "message": err.message,
                                          "details": err.details}}, close)

    def _read_body(self):
        length = self.headers.get("Content-Length")
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            raise ApiError(400, "invalid_input", "chunked bodies are not supported")
        if length is None:
            return b""
        try:
            length = int(length)
        except ValueError:
            raise invalid("invalid Content-Length")
        if length < 0:
            raise invalid("invalid Content-Length")
        if length > MAX_BODY:
            # drain (bounded) so the client sees the response rather than a reset
            remaining = length
            while remaining > 0:
                chunk = self.rfile.read(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
            raise ApiError(413, "too_large", "request body exceeds 1 MiB",
                           {"max_bytes": MAX_BODY})
        return self.rfile.read(length)

    def _handle(self, method):
        close = False
        try:
            path = self.path.split("?", 1)[0]
            try:
                raw = self._read_body()
            except ApiError:
                close = True
                raise
            status, payload = dispatch(method, path, raw)
            self._send(status, payload)
        except ApiError as err:
            self._send_error(err, close)
        except Exception as exc:  # pragma: no cover
            self._send_error(ApiError(500, "internal", "internal error",
                                      {"type": type(exc).__name__}), True)

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PUT(self):
        self._handle("PUT")

    def do_DELETE(self):
        self._handle("DELETE")

    def do_PATCH(self):
        self._handle("PATCH")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Versioned JSON config service")
    parser.add_argument("--address", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args(argv)
    sys.setrecursionlimit(10000)
    server = ThreadingHTTPServer((args.address, args.port), Handler)
    server.daemon_threads = True
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
