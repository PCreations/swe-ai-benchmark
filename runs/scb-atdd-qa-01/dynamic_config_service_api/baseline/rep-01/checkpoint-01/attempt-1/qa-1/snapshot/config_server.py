#!/usr/bin/env python3
"""Versioned JSON configuration service.

Stores JSON configuration objects keyed by (name, scope) with immutable,
monotonically numbered versions, an active-version pointer (activate /
rollback), and include-based inheritance resolved with a deterministic
deep merge.

Standard library only; single process, in-memory, thread-safe.
"""

import argparse
import json
import math
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

MAX_BODY_BYTES = 1024 * 1024
MAX_INCLUDE_DEPTH = 64
MAX_VERSIONS = 10000

ACTIONS = ("versions", "active", "rollback", "resolve")


# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------

class ApiError(Exception):
    def __init__(self, status, code, message, details=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


def invalid(message, **details):
    return ApiError(400, "invalid_input", message, details)


def unprocessable(message, **details):
    return ApiError(422, "unprocessable", message, details)


def not_found(message, **details):
    return ApiError(404, "not_found", message, details)


def conflict(message, **details):
    return ApiError(409, "conflict", message, details)


# --------------------------------------------------------------------------
# JSON helpers
# --------------------------------------------------------------------------

def _reject_constant(name):
    raise ValueError("invalid JSON constant: %s" % name)


def _parse_float(text):
    value = float(text)
    if math.isinf(value) or math.isnan(value):
        raise ValueError("number out of range")
    return value


def parse_json(raw):
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise invalid("request body is not valid UTF-8")
    if text.startswith("﻿"):
        text = text[1:]
    if not text.strip():
        raise invalid("request body is empty")
    try:
        return json.loads(text, parse_constant=_reject_constant,
                          parse_float=_parse_float)
    except ValueError as exc:
        raise invalid("request body is not valid JSON", reason=str(exc))


def _normalize_numbers(value):
    """Render integral floats as integers (no superfluous '.0')."""
    if isinstance(value, float):
        if value.is_integer() and abs(value) < 1e21:
            return int(value)
        return value
    if isinstance(value, dict):
        return {k: _normalize_numbers(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_numbers(v) for v in value]
    return value


def canonical_dumps(value):
    return json.dumps(_normalize_numbers(value), sort_keys=True,
                      separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False) + "\n"


def deep_copy(value):
    if isinstance(value, dict):
        return {k: deep_copy(v) for k, v in value.items()}
    if isinstance(value, list):
        return [deep_copy(v) for v in value]
    return value


def pointer_escape(key):
    return key.replace("~", "~0").replace("/", "~1")


def deep_merge(left, right, path=""):
    """Merge `right` into a copy of `left` (both dicts); right-most wins."""
    result = dict(left)
    for key, rval in right.items():
        sub = path + "/" + pointer_escape(key)
        if key in result:
            lval = result[key]
            l_obj = isinstance(lval, dict)
            r_obj = isinstance(rval, dict)
            if l_obj and r_obj:
                result[key] = deep_merge(lval, rval, sub)
                continue
            if l_obj != r_obj:
                raise unprocessable(
                    "type conflict while merging at %s" % (sub or "/"),
                    path=sub,
                    reason="type_conflict",
                    left_type=json_type(lval),
                    right_type=json_type(rval))
        result[key] = deep_copy(rval)
    return result


def overlay(base, top):
    """Lenient deep merge: objects merge by key, anything else is replaced."""
    result = deep_copy(base)
    for key, tval in top.items():
        bval = result.get(key)
        if isinstance(bval, dict) and isinstance(tval, dict):
            result[key] = overlay(bval, tval)
        else:
            result[key] = deep_copy(tval)
    return result


def json_type(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    return "object"


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def validate_scope(scope, field="scope", error=invalid):
    if not isinstance(scope, dict):
        raise error("%s must be an object of string to string" % field,
                    field=field)
    for key, val in scope.items():
        if not isinstance(val, str):
            raise error("%s values must be strings" % field,
                        field=field, key=key)
    return scope


def require_scope(body):
    if "scope" not in body:
        raise invalid("scope is required", field="scope")
    return validate_scope(body["scope"])


def scope_key(scope):
    return tuple(sorted(scope.items()))


def validate_include(ref, index):
    field = "includes[%d]" % index
    if not isinstance(ref, dict):
        raise unprocessable("include reference must be an object",
                            field=field)
    unknown = set(ref) - {"name", "scope", "version"}
    if unknown:
        raise unprocessable("include reference has unknown fields",
                            field=field, unknown=sorted(unknown))
    name = ref.get("name")
    if not isinstance(name, str) or name == "":
        raise unprocessable("include reference name must be a non-empty "
                            "string", field=field + ".name")
    if "scope" not in ref:
        raise unprocessable("include reference scope is required",
                            field=field + ".scope")
    validate_scope(ref["scope"], field + ".scope", unprocessable)
    version = ref.get("version")
    if version is not None and (not is_int(version) or version < 1):
        raise unprocessable("include reference version must be a positive "
                            "integer or null", field=field + ".version")


def validate_includes(includes):
    if not isinstance(includes, list):
        raise invalid("includes must be an array", field="includes")
    for i, ref in enumerate(includes):
        validate_include(ref, i)
    return includes


# --------------------------------------------------------------------------
# Store
# --------------------------------------------------------------------------

class ConfigSeries(object):
    def __init__(self, name, scope):
        self.name = name
        self.scope = dict(scope)
        self.versions = []  # list of dicts {"config":..., "includes":...}
        self.active = None  # int or None
        self.idempotency = {}  # raw body bytes -> version

    def get(self, version):
        if is_int(version) and 1 <= version <= len(self.versions):
            return self.versions[version - 1]
        return None


class Store(object):
    def __init__(self):
        self.lock = threading.RLock()
        self.series = {}

    def find(self, name, scope):
        return self.series.get((name, scope_key(scope)))

    def find_or_404(self, name, scope):
        s = self.find(name, scope)
        if s is None:
            raise not_found("config not found", name=name, scope=scope)
        return s

    # -- operations ------------------------------------------------------

    def create(self, name, body, raw):
        scope = require_scope(body)
        inherits = body.get("inherits_active", False)
        if inherits is None:
            inherits = False
        if not isinstance(inherits, bool):
            raise invalid("inherits_active must be a boolean",
                          field="inherits_active")
        has_config = "config" in body
        has_includes = "includes" in body and body["includes"] is not None
        if has_config and not isinstance(body["config"], dict):
            raise invalid("config must be a JSON object", field="config")
        if has_includes:
            validate_includes(body["includes"])

        with self.lock:
            series = self.find(name, scope)
            if series is not None and raw in series.idempotency:
                v = series.idempotency[raw]
                return self._summary(series, v)

            active_entry = None
            if inherits and series is not None and series.active is not None:
                active_entry = series.get(series.active)

            if has_config and active_entry is not None:
                # Inherit omitted fields (at every nesting level) from the
                # active version; the submitted config overrides.
                config = overlay(active_entry["config"], body["config"])
            elif has_config:
                config = deep_copy(body["config"])
            elif active_entry is not None:
                config = deep_copy(active_entry["config"])
            elif inherits:
                config = {}
            else:
                raise invalid("config is required", field="config")

            if has_includes:
                includes = deep_copy(body["includes"])
            elif active_entry is not None:
                includes = deep_copy(active_entry["includes"])
            else:
                includes = []

            if series is None:
                series = ConfigSeries(name, scope)
                self.series[(name, scope_key(scope))] = series
            if len(series.versions) >= MAX_VERSIONS:
                raise conflict("maximum number of versions reached",
                               name=name, scope=scope,
                               max_versions=MAX_VERSIONS)
            series.versions.append({"config": config, "includes": includes})
            version = len(series.versions)
            series.active = version
            series.idempotency[raw] = version
            return self._summary(series, version)

    def list_versions(self, name, body):
        scope = require_scope(body)
        with self.lock:
            s = self.find_or_404(name, scope)
            return {
                "name": s.name,
                "scope": s.scope,
                "versions": [{"version": i + 1, "active": s.active == i + 1}
                             for i in range(len(s.versions))],
            }

    def get_version(self, name, version, body):
        scope = require_scope(body)
        with self.lock:
            s = self.find_or_404(name, scope)
            if s.get(version) is None:
                raise not_found("version not found", name=name,
                                scope=scope, version=version)
            return self._full(s, version)

    def get_active(self, name, body):
        scope = require_scope(body)
        with self.lock:
            s = self.find_or_404(name, scope)
            if s.active is None:
                raise not_found("no active version", name=name, scope=scope)
            return self._full(s, s.active)

    def activate(self, name, version, body):
        scope = require_scope(body)
        with self.lock:
            s = self.find_or_404(name, scope)
            if s.get(version) is None:
                raise conflict("version does not exist for this config",
                               name=name, scope=scope, version=version)
            s.active = version
            return self._summary(s, version)

    def rollback(self, name, body):
        scope = require_scope(body)
        if "to_version" not in body:
            raise invalid("to_version is required", field="to_version")
        to_version = body["to_version"]
        if not is_int(to_version):
            raise invalid("to_version must be an integer", field="to_version")
        with self.lock:
            s = self.find_or_404(name, scope)
            if s.get(to_version) is None:
                raise conflict("version does not exist for this config",
                               name=name, scope=scope, to_version=to_version)
            if s.active is not None and to_version > s.active:
                raise conflict("can only roll back to an earlier version",
                               name=name, scope=scope, to_version=to_version,
                               active_version=s.active)
            s.active = to_version
            return self._summary(s, to_version)

    def resolve(self, name, body):
        scope = require_scope(body)
        version = body.get("version")
        if version is not None and not is_int(version):
            raise invalid("version must be an integer", field="version")
        dry_run = body.get("dry_run", False)
        if dry_run is None:
            dry_run = False
        if not isinstance(dry_run, bool):
            raise invalid("dry_run must be a boolean", field="dry_run")

        inline = None
        if dry_run and ("config" in body or "includes" in body):
            config = body.get("config", {})
            if config is None:
                config = {}
            if not isinstance(config, dict):
                raise invalid("config must be a JSON object", field="config")
            includes = body.get("includes")
            if includes is None:
                includes = []
            validate_includes(includes)
            inline = {"config": config, "includes": includes}

        with self.lock:
            resolver = Resolver(self)
            if inline is not None:
                resolved = resolver.resolve_entry(name, scope, None, inline,
                                                  [])
                return {
                    "name": name,
                    "scope": scope,
                    "version_used": None,
                    "resolved_config": resolved,
                    "resolution_graph": resolver.graph,
                }
            s = self.find(name, scope)
            if version is None:
                if s is None or s.active is None:
                    if dry_run:
                        return {
                            "name": name,
                            "scope": scope,
                            "version_used": None,
                            "resolved_config": {},
                            "resolution_graph": [],
                        }
                    raise not_found("config not found", name=name,
                                    scope=scope)
                version = s.active
            else:
                if s is None:
                    raise not_found("config not found", name=name,
                                    scope=scope)
                if s.get(version) is None:
                    raise not_found("version not found", name=name,
                                    scope=scope, version=version)
            resolved = resolver.resolve(name, scope, version, [])
            return {
                "name": s.name,
                "scope": s.scope,
                "version_used": version,
                "resolved_config": resolved,
                "resolution_graph": resolver.graph,
            }

    # -- views -----------------------------------------------------------

    @staticmethod
    def _summary(s, version):
        return {"name": s.name, "scope": s.scope, "version": version,
                "active": s.active == version}

    @staticmethod
    def _full(s, version):
        entry = s.get(version)
        out = Store._summary(s, version)
        out["config"] = entry["config"]
        out["includes"] = entry["includes"]
        return out


class Resolver(object):
    def __init__(self, store):
        self.store = store
        self.graph = []
        self.seen = set()
        self.cache = {}

    def resolve(self, name, scope, version, stack):
        s = self.store.find(name, scope)
        entry = s.get(version) if s is not None else None
        if entry is None:
            raise not_found("referenced config version not found",
                            name=name, scope=scope, version=version)
        return self.resolve_entry(name, scope, version, entry, stack)

    def resolve_entry(self, name, scope, version, entry, stack):
        node = (name, scope_key(scope), version)
        if node in self.cache:
            # Already fully resolved during this request: reuse the result.
            return deep_copy(self.cache[node])
        stack = stack + [{"name": name, "scope": scope,
                          "version": version, "key": node}]
        acc = {}
        for ref in entry["includes"]:
            ref_name = ref["name"]
            ref_scope = ref["scope"]
            ref_version = ref.get("version")
            target = self.store.find(ref_name, ref_scope)
            if target is None:
                raise not_found("included config not found",
                                name=ref_name, scope=ref_scope,
                                included_by={"name": name, "scope": scope,
                                             "version": version})
            if ref_version is None:
                if target.active is None:
                    raise not_found("included config has no active version",
                                    name=ref_name, scope=ref_scope)
                ref_version = target.active
            elif target.get(ref_version) is None:
                raise not_found("included config version not found",
                                name=ref_name, scope=ref_scope,
                                version=ref_version)
            ref_node = (ref_name, scope_key(ref_scope), ref_version)
            for i, frame in enumerate(stack):
                if frame["key"] == ref_node:
                    cycle = [{"name": f["name"], "scope": f["scope"],
                              "version": f["version"]} for f in stack[i:]]
                    cycle.append({"name": ref_name, "scope": ref_scope,
                                  "version": ref_version})
                    raise ApiError(409, "cycle_detected",
                                   "include cycle detected",
                                   {"cycle": cycle})
            if len(stack) > MAX_INCLUDE_DEPTH:
                raise unprocessable("maximum include depth exceeded",
                                    reason="max_depth",
                                    max_depth=MAX_INCLUDE_DEPTH)
            included = self.resolve(ref_name, ref_scope, ref_version, stack)
            acc = deep_merge(acc, included)
        acc = deep_merge(acc, entry["config"])
        self.cache[node] = acc
        if node not in self.seen:
            self.seen.add(node)
            self.graph.append({"name": name, "scope": dict(scope),
                               "version_used": version})
        return deep_copy(acc)


# --------------------------------------------------------------------------
# HTTP layer
# --------------------------------------------------------------------------

STORE = Store()

VERSION_RE = re.compile(r"^-?[0-9]+$")


def parse_version_segment(text):
    if not VERSION_RE.match(text):
        raise invalid("version must be an integer", version=text)
    return int(text)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ConfigServer/1.0"

    def log_message(self, fmt, *args):  # quiet
        pass

    def _send(self, status, payload):
        body = canonical_dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_error(self, err):
        self._send(err.status, {"error": {"code": err.code,
                                          "message": err.message,
                                          "details": err.details}})

    def _read_body(self):
        length = self.headers.get("Content-Length")
        if length is None:
            return b""
        try:
            n = int(length)
        except ValueError:
            raise invalid("invalid Content-Length header")
        if n < 0:
            raise invalid("invalid Content-Length header")
        if n > MAX_BODY_BYTES:
            # Drain (bounded) so the client sees the response cleanly.
            self.close_connection = True
            remaining = min(n, 16 * MAX_BODY_BYTES)
            while remaining > 0:
                chunk = self.rfile.read(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
            raise ApiError(413, "too_large", "request body too large",
                           {"max_bytes": MAX_BODY_BYTES, "size": n})
        return self.rfile.read(n) if n else b""

    def _handle(self, method):
        try:
            path = urlsplit(self.path).path
            if path == "/healthz":
                if method != "GET":
                    raise ApiError(405, "method_not_allowed",
                                   "method not allowed")
                self._send(200, {"ok": True})
                return
            prefix = "/v1/configs/"
            if not path.startswith(prefix):
                raise not_found("route not found", path=path)
            if method != "POST":
                raise ApiError(405, "method_not_allowed",
                               "method not allowed", {"method": method})
            raw = self._read_body()
            body = parse_json(raw)
            if not isinstance(body, dict):
                raise invalid("request body must be a JSON object")
            status, payload = self._dispatch(path[len(prefix):], body, raw)
            self._send(status, payload)
        except ApiError as err:
            self._send_error(err)
        except Exception as exc:  # pragma: no cover - safety net
            self._send_error(ApiError(500, "internal",
                                      "internal server error",
                                      {"reason": str(exc)}))

    def _dispatch(self, rest, body, raw):
        segments = rest.split("/")
        if len(segments) == 1:
            seg = segments[0]
            action = None
            if ":" in seg:
                head, tail = seg.rsplit(":", 1)
                if tail in ACTIONS:
                    seg, action = head, tail
            name = unquote(seg)
            if name == "":
                raise invalid("config name must be non-empty")
            if action is None:
                return 201, STORE.create(name, body, raw)
            if action == "versions":
                return 200, STORE.list_versions(name, body)
            if action == "active":
                return 200, STORE.get_active(name, body)
            if action == "rollback":
                return 200, STORE.rollback(name, body)
            return 200, STORE.resolve(name, body)
        if len(segments) == 2:
            name = unquote(segments[0])
            if name == "":
                raise invalid("config name must be non-empty")
            vseg = segments[1]
            activate = False
            if vseg.endswith(":activate"):
                vseg = vseg[:-len(":activate")]
                activate = True
            version = parse_version_segment(unquote(vseg))
            if activate:
                return 200, STORE.activate(name, version, body)
            return 200, STORE.get_version(name, version, body)
        raise not_found("route not found")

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
    parser = argparse.ArgumentParser(description="Versioned config service")
    parser.add_argument("--address", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args(argv)
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer.allow_reuse_address = True
    server = ThreadingHTTPServer((args.address, args.port), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
