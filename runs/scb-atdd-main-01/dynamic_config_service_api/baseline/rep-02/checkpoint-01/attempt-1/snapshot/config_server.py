#!/usr/bin/env python3
"""Versioned JSON configuration service.

Stores JSON configuration objects keyed by (name, scope) with immutable,
monotonically numbered versions, activation/rollback, and include-based
inheritance resolved with a deterministic deep merge.

Standard library only.
"""

import argparse
import json
import math
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

MAX_BODY_BYTES = 1024 * 1024
MAX_INCLUDE_NODES = 64
MAX_VERSIONS = 10000


# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------

class ApiError(Exception):
    STATUS = {
        "invalid_input": 400,
        "not_found": 404,
        "method_not_allowed": 405,
        "conflict": 409,
        "cycle_detected": 409,
        "too_large": 413,
        "unprocessable": 422,
        "rate_limited": 429,
        "internal": 500,
    }

    def __init__(self, code, message, details=None, status=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}
        self.status = status or self.STATUS.get(code, 500)

    def body(self):
        return {"error": {"code": self.code, "message": self.message,
                          "details": self.details}}


def invalid(message, **details):
    return ApiError("invalid_input", message, details)


# --------------------------------------------------------------------------
# Canonical JSON
# --------------------------------------------------------------------------

def _normalize(value):
    if isinstance(value, dict):
        return {k: _normalize(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize(v) for v in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def canonical_json(value):
    return json.dumps(_normalize(value), sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False) + "\n"


def _reject_constant(name):
    raise ValueError("invalid JSON constant %s" % name)


def _parse_float(text):
    f = float(text)
    if math.isinf(f) or math.isnan(f):
        raise ValueError("number out of range")
    return f


def parse_json(raw):
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise invalid("request body is not valid UTF-8")
    if text.startswith("﻿"):
        text = text[1:]
    if not text.strip():
        raise invalid("request body must be a JSON object")
    try:
        return json.loads(text, parse_constant=_reject_constant,
                          parse_float=_parse_float)
    except (ValueError, RecursionError) as exc:
        raise invalid("malformed JSON: %s" % exc)


def scope_key(scope):
    return json.dumps(scope, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def validate_scope(scope, field="scope", code="invalid_input"):
    if not isinstance(scope, dict):
        raise ApiError(code, "%s must be an object of string to string" % field,
                       {"field": field})
    for k, v in scope.items():
        if not isinstance(v, str):
            raise ApiError(code, "%s values must be strings" % field,
                           {"field": field, "key": k})
    return scope


def require_scope(body):
    if "scope" not in body:
        raise invalid("scope is required", field="scope")
    return validate_scope(body["scope"])


def validate_name(name):
    if not isinstance(name, str) or name == "":
        raise invalid("name must be a non-empty string", field="name")
    return name


def validate_includes(includes):
    if not isinstance(includes, list):
        raise invalid("includes must be an array", field="includes")
    out = []
    for i, ref in enumerate(includes):
        field = "includes/%d" % i
        if not isinstance(ref, dict):
            raise ApiError("unprocessable", "include reference must be an object",
                           {"field": field})
        allowed = {"name", "scope", "version"}
        extra = sorted(set(ref) - allowed)
        if extra:
            raise ApiError("unprocessable", "unknown include reference fields",
                           {"field": field, "unknown": extra})
        name = ref.get("name")
        if not isinstance(name, str) or name == "":
            raise ApiError("unprocessable",
                           "include reference name must be a non-empty string",
                           {"field": field + "/name"})
        if "scope" not in ref:
            raise ApiError("unprocessable", "include reference scope is required",
                           {"field": field + "/scope"})
        validate_scope(ref["scope"], field + "/scope", code="unprocessable")
        version = ref.get("version")
        if version is not None and (not is_int(version) or version < 1):
            raise ApiError("unprocessable",
                           "include reference version must be a positive integer or null",
                           {"field": field + "/version"})
        out.append(ref)
    return out


def parse_version_segment(seg):
    if not seg.isdigit() or not seg.isascii():
        raise invalid("version must be a positive integer", field="version")
    v = int(seg)
    if v < 1:
        raise invalid("version must be a positive integer", field="version")
    return v


# --------------------------------------------------------------------------
# Store
# --------------------------------------------------------------------------

class ConfigPair:
    __slots__ = ("name", "scope", "versions", "active", "body_index")

    def __init__(self, name, scope):
        self.name = name
        self.scope = scope
        self.versions = []  # list of (config, includes); index = version - 1
        self.active = None
        self.body_index = {}  # raw body bytes -> version


class Store:
    def __init__(self):
        self.lock = threading.RLock()
        self.pairs = {}

    def get(self, name, scope):
        return self.pairs.get((name, scope_key(scope)))

    def must_get(self, name, scope):
        pair = self.get(name, scope)
        if pair is None or not pair.versions:
            raise ApiError("not_found", "config not found",
                           {"name": name, "scope": scope})
        return pair


# --------------------------------------------------------------------------
# Merge & resolve
# --------------------------------------------------------------------------

def _ptr_escape(key):
    return key.replace("~", "~0").replace("/", "~1")


def deep_merge(left, right, path=""):
    """Merge right into a copy of left (both dicts)."""
    result = dict(left)
    for key, rv in right.items():
        sub = path + "/" + _ptr_escape(key)
        if key in result:
            lv = result[key]
            l_obj, r_obj = isinstance(lv, dict), isinstance(rv, dict)
            if l_obj and r_obj:
                result[key] = deep_merge(lv, rv, sub)
                continue
            if l_obj != r_obj:
                raise ApiError("unprocessable",
                               "type conflict while merging at %s" % sub,
                               {"path": sub,
                                "reason": "type_conflict"})
        result[key] = rv
    return result


class Resolver:
    def __init__(self, store):
        self.store = store
        self.graph = []
        self.seen = set()
        self.stack = []
        self.stack_set = set()

    def _record(self, name, scope, version):
        key = (name, scope_key(scope), version)
        if key not in self.seen:
            self.seen.add(key)
            if len(self.seen) > MAX_INCLUDE_NODES:
                raise ApiError("unprocessable", "include chain too long",
                               {"reason": "max_depth",
                                "limit": MAX_INCLUDE_NODES})
            self.graph.append({"name": name, "scope": scope,
                               "version_used": version})

    def _lookup(self, name, scope, version):
        pair = self.store.get(name, scope)
        if pair is None or not pair.versions:
            raise ApiError("not_found", "referenced config not found",
                           {"name": name, "scope": scope})
        if version is None:
            version = pair.active
            if version is None:
                raise ApiError("not_found", "referenced config has no active version",
                               {"name": name, "scope": scope})
        if version < 1 or version > len(pair.versions):
            raise ApiError("not_found", "referenced config version not found",
                           {"name": name, "scope": scope, "version": version})
        config, includes = pair.versions[version - 1]
        return version, config, includes

    def resolve_node(self, name, scope, version, config, includes):
        key = (name, scope_key(scope), version)
        if key in self.stack_set:
            chain = [{"name": n, "scope": s, "version": v}
                     for (n, s, v) in self.stack] + \
                    [{"name": name, "scope": scope, "version": version}]
            raise ApiError("cycle_detected", "include cycle detected",
                           {"cycle": chain})
        if len(self.stack) >= MAX_INCLUDE_NODES:
            raise ApiError("unprocessable", "include chain too deep",
                           {"reason": "max_depth", "limit": MAX_INCLUDE_NODES})
        self.stack.append((name, scope, version))
        self.stack_set.add(key)
        try:
            acc = {}
            for ref in includes:
                rname, rscope = ref["name"], ref["scope"]
                rver, rconf, rincl = self._lookup(rname, rscope, ref.get("version"))
                resolved = self.resolve_node(rname, rscope, rver, rconf, rincl)
                acc = deep_merge(acc, resolved)
            acc = deep_merge(acc, config)
        finally:
            self.stack.pop()
            self.stack_set.discard(key)
        self._record(name, scope, version)
        return acc


# --------------------------------------------------------------------------
# Handlers
# --------------------------------------------------------------------------

class Service:
    def __init__(self):
        self.store = Store()

    # POST /v1/configs/{name}
    def create(self, name, body, raw):
        validate_name(name)
        scope = require_scope(body)
        inherits = body.get("inherits_active", False)
        if not isinstance(inherits, bool):
            raise invalid("inherits_active must be a boolean", field="inherits_active")
        has_config = "config" in body
        has_includes = "includes" in body and body["includes"] is not None
        if has_config and not isinstance(body["config"], dict):
            raise invalid("config must be a JSON object", field="config")
        if has_includes:
            includes = validate_includes(body["includes"])
        with self.store.lock:
            key = (name, scope_key(scope))
            pair = self.store.pairs.get(key)
            if pair is not None and raw in pair.body_index:
                v = pair.body_index[raw]
                return 201, self._summary(pair, v)
            active = None
            if pair is not None and pair.active is not None:
                active = pair.versions[pair.active - 1]
            if has_config:
                config = body["config"]
            elif inherits and active is not None:
                config = active[0]
            elif inherits:
                config = {}
            else:
                raise invalid("config is required", field="config")
            if not has_includes:
                includes = list(active[1]) if (inherits and active is not None) else []
            if pair is None:
                pair = ConfigPair(name, scope)
                self.store.pairs[key] = pair
            if len(pair.versions) >= MAX_VERSIONS:
                raise ApiError("conflict", "maximum number of versions reached",
                               {"limit": MAX_VERSIONS})
            pair.versions.append((config, includes))
            v = len(pair.versions)
            pair.active = v
            pair.body_index[raw] = v
            return 201, self._summary(pair, v)

    @staticmethod
    def _summary(pair, v):
        return {"name": pair.name, "scope": pair.scope, "version": v,
                "active": pair.active == v}

    def _full(self, pair, v):
        config, includes = pair.versions[v - 1]
        out = self._summary(pair, v)
        out["config"] = config
        out["includes"] = includes
        return out

    def versions(self, name, body):
        scope = require_scope(body)
        with self.store.lock:
            pair = self.store.must_get(name, scope)
            return 200, {"name": name, "scope": pair.scope,
                         "versions": [{"version": i + 1,
                                       "active": pair.active == i + 1}
                                      for i in range(len(pair.versions))]}

    def get_version(self, name, version, body):
        scope = require_scope(body)
        with self.store.lock:
            pair = self.store.must_get(name, scope)
            if version > len(pair.versions):
                raise ApiError("not_found", "version not found",
                               {"name": name, "scope": scope, "version": version})
            return 200, self._full(pair, version)

    def get_active(self, name, body):
        scope = require_scope(body)
        with self.store.lock:
            pair = self.store.must_get(name, scope)
            if pair.active is None:
                raise ApiError("not_found", "no active version",
                               {"name": name, "scope": scope})
            return 200, self._full(pair, pair.active)

    def activate(self, name, version, body):
        scope = require_scope(body)
        with self.store.lock:
            pair = self.store.must_get(name, scope)
            if version > len(pair.versions):
                raise ApiError("conflict", "version does not exist for this config",
                               {"name": name, "scope": scope, "version": version})
            pair.active = version
            return 200, self._summary(pair, version)

    def rollback(self, name, body):
        scope = require_scope(body)
        to_version = body.get("to_version")
        if not is_int(to_version) or to_version < 1:
            raise invalid("to_version must be a positive integer", field="to_version")
        with self.store.lock:
            pair = self.store.must_get(name, scope)
            if to_version > len(pair.versions):
                raise ApiError("conflict", "version does not exist for this config",
                               {"name": name, "scope": scope,
                                "to_version": to_version})
            current = pair.active
            if current is not None and to_version > current:
                raise ApiError("conflict",
                               "rollback target must not be newer than the active version",
                               {"active_version": current, "to_version": to_version})
            pair.active = to_version
            return 200, self._summary(pair, to_version)

    def resolve(self, name, body):
        scope = require_scope(body)
        version = body.get("version")
        if version is not None and (not is_int(version) or version < 1):
            raise invalid("version must be a positive integer", field="version")
        dry_run = body.get("dry_run", False)
        if not isinstance(dry_run, bool):
            raise invalid("dry_run must be a boolean", field="dry_run")
        virtual_config = virtual_includes = None
        if dry_run and ("config" in body or "includes" in body):
            virtual_config = body.get("config", {})
            if not isinstance(virtual_config, dict):
                raise invalid("config must be a JSON object", field="config")
            inc = body.get("includes")
            virtual_includes = validate_includes(inc) if inc is not None else []
        with self.store.lock:
            resolver = Resolver(self.store)
            if virtual_config is not None:
                resolved = resolver.resolve_node(name, scope, None,
                                                 virtual_config, virtual_includes)
                return 200, {"name": name, "scope": scope, "version_used": None,
                             "resolved_config": resolved,
                             "resolution_graph": resolver.graph}
            pair = self.store.get(name, scope)
            if pair is None or not pair.versions or (
                    version is None and pair.active is None):
                if dry_run:
                    return 200, {"name": name, "scope": scope, "version_used": None,
                                 "resolved_config": {}, "resolution_graph": []}
                raise ApiError("not_found", "config not found",
                               {"name": name, "scope": scope})
            v = pair.active if version is None else version
            if v > len(pair.versions):
                raise ApiError("not_found", "version not found",
                               {"name": name, "scope": scope, "version": v})
            config, includes = pair.versions[v - 1]
            resolved = resolver.resolve_node(name, scope, v, config, includes)
            return 200, {"name": name, "scope": pair.scope, "version_used": v,
                         "resolved_config": resolved,
                         "resolution_graph": resolver.graph}


ACTIONS = ("versions", "active", "rollback", "resolve")


def route(service, method, path, body_fn):
    """Return (status, payload). body_fn() returns (parsed_body, raw)."""
    if path == "/healthz":
        if method not in ("GET", "HEAD"):
            raise ApiError("method_not_allowed", "method not allowed")
        return 200, {"ok": True}
    prefix = "/v1/configs/"
    if not path.startswith(prefix):
        raise ApiError("not_found", "route not found", {"path": path})
    rest = path[len(prefix):]
    if method != "POST":
        raise ApiError("method_not_allowed", "method not allowed",
                       {"method": method})

    def body():
        parsed, raw = body_fn()
        if not isinstance(parsed, dict):
            raise invalid("request body must be a JSON object")
        return parsed, raw

    if "/" in rest:
        raw_name, tail = rest.rsplit("/", 1)
        name = unquote(raw_name)
        validate_name(name)
        if tail.endswith(":activate"):
            version = parse_version_segment(unquote(tail[:-len(":activate")]))
            return service.activate(name, version, body()[0])
        version = parse_version_segment(unquote(tail))
        return service.get_version(name, version, body()[0])

    if ":" in rest:
        raw_name, action = rest.rsplit(":", 1)
        if action in ACTIONS:
            name = unquote(raw_name)
            validate_name(name)
            b = body()[0]
            if action == "versions":
                return service.versions(name, b)
            if action == "active":
                return service.get_active(name, b)
            if action == "rollback":
                return service.rollback(name, b)
            return service.resolve(name, b)
    name = unquote(rest)
    validate_name(name)
    parsed, raw = body()
    return service.create(name, parsed, raw)


# --------------------------------------------------------------------------
# HTTP layer
# --------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ConfigServer/1.0"
    service = None  # set at startup

    def log_message(self, fmt, *args):  # quiet
        pass

    def _send(self, status, payload, close=False):
        data = canonical_json(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        if close:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _read_body(self):
        length = self.headers.get("Content-Length")
        if length is None:
            if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
                return self._read_chunked()
            return b""
        try:
            n = int(length)
        except ValueError:
            raise invalid("invalid Content-Length")
        if n < 0:
            raise invalid("invalid Content-Length")
        if n > MAX_BODY_BYTES:
            self.close_connection = True
            raise ApiError("too_large", "request body exceeds 1 MiB",
                           {"limit": MAX_BODY_BYTES})
        return self.rfile.read(n)

    def _read_chunked(self):
        chunks, total = [], 0
        while True:
            line = self.rfile.readline(65537)
            size = int(line.split(b";", 1)[0].strip() or b"0", 16)
            if size == 0:
                while self.rfile.readline(65537) not in (b"\r\n", b"\n", b""):
                    pass
                break
            total += size
            if total > MAX_BODY_BYTES:
                self.close_connection = True
                raise ApiError("too_large", "request body exceeds 1 MiB",
                               {"limit": MAX_BODY_BYTES})
            chunks.append(self.rfile.read(size))
            self.rfile.readline(65537)
        return b"".join(chunks)

    def _handle(self):
        try:
            raw = self._read_body()
        except ApiError as e:
            self._send(e.status, e.body(), close=self.close_connection)
            return
        path = urlsplit(self.path).path

        def body_fn():
            if raw == b"":
                return {}, raw
            return parse_json(raw), raw

        try:
            status, payload = route(self.service, self.command, path, body_fn)
            self._send(status, payload)
        except ApiError as e:
            self._send(e.status, e.body())
        except RecursionError:
            e = ApiError("unprocessable", "document nesting too deep",
                         {"reason": "max_depth"})
            self._send(e.status, e.body())
        except Exception as exc:  # pragma: no cover
            e = ApiError("internal", "internal server error",
                         {"type": type(exc).__name__})
            self._send(e.status, e.body())

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = _handle


def main(argv=None):
    parser = argparse.ArgumentParser(description="Versioned config service")
    parser.add_argument("--address", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args(argv)
    sys.setrecursionlimit(10000)
    Handler.service = Service()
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
