#!/usr/bin/env python3
"""Versioned JSON configuration service.

Stores JSON configuration objects identified by (name, scope) with immutable,
monotonically numbered versions, activation/rollback, and include-based
inheritance resolved by deterministic deep merge.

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
MAX_INCLUDE_CHAIN = 64
MAX_VERSIONS = 10000


# --------------------------------------------------------------------------
# Errors & JSON helpers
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


def not_found(message, **details):
    return ApiError(404, "not_found", message, details)


def conflict(message, **details):
    return ApiError(409, "conflict", message, details)


def unprocessable(message, **details):
    return ApiError(422, "unprocessable", message, details)


def _normalize_numbers(value):
    """Render integral floats as integers for canonical output."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer() and abs(value) < 2 ** 53:
            return int(value)
        return value
    if isinstance(value, dict):
        return {k: _normalize_numbers(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_numbers(v) for v in value]
    return value


def canonical_json(value):
    return json.dumps(
        _normalize_numbers(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def _reject_constant(name):
    raise ValueError("invalid JSON constant: %s" % name)


def parse_json_body(raw):
    if not raw or not raw.strip():
        return {}
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise invalid("request body is not valid UTF-8")
    if text.startswith("﻿"):
        text = text[1:]
    try:
        body = json.loads(text, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        raise invalid("request body is not valid JSON", reason=str(exc))
    if not isinstance(body, dict):
        raise invalid("request body must be a JSON object")
    return body


def json_pointer(parts):
    return "".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in parts)


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def validate_scope(value, field="scope", missing_ok=True):
    if value is None:
        if missing_ok:
            return {}
        raise invalid("%s is required" % field, field=field)
    if not isinstance(value, dict):
        raise invalid("%s must be an object of string to string" % field, field=field)
    for k, v in value.items():
        if not isinstance(v, str):
            raise invalid(
                "%s values must be strings" % field, field=field, key=k
            )
    return dict(value)


def is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def validate_include(ref, index):
    field = "includes[%d]" % index
    if not isinstance(ref, dict):
        raise unprocessable("include reference must be an object", field=field)
    name = ref.get("name")
    if not isinstance(name, str) or name == "":
        raise unprocessable("include reference name must be a non-empty string", field=field + ".name")
    scope = ref.get("scope", {})
    if scope is None:
        scope = {}
    if not isinstance(scope, dict) or any(not isinstance(v, str) for v in scope.values()):
        raise unprocessable("include reference scope must be an object of string to string", field=field + ".scope")
    version = ref.get("version")
    if version is not None and (not is_int(version) or version < 1):
        raise unprocessable("include reference version must be a positive integer or null", field=field + ".version")
    return ref


def scope_key(scope):
    return tuple(sorted(scope.items()))


def include_identity(ref):
    """Normalized form of an include ref used for content comparison."""
    return (ref["name"], scope_key(ref.get("scope") or {}), ref.get("version"))


# --------------------------------------------------------------------------
# Storage
# --------------------------------------------------------------------------

class Version(object):
    __slots__ = ("number", "config", "includes", "fingerprint")

    def __init__(self, number, config, includes):
        self.number = number
        self.config = config
        self.includes = includes
        self.fingerprint = content_fingerprint(config, includes)


def content_fingerprint(config, includes):
    return canonical_json(
        {"config": config, "includes": [list(include_identity(r)) for r in includes]}
    )


class ConfigEntry(object):
    def __init__(self, name, scope):
        self.name = name
        self.scope = scope
        self.versions = []  # index i holds version i+1
        self.active = None  # int or None

    def get(self, number):
        if is_int(number) and 1 <= number <= len(self.versions):
            return self.versions[number - 1]
        return None


class Store(object):
    def __init__(self):
        self.lock = threading.RLock()
        self.entries = {}

    def entry(self, name, scope):
        return self.entries.get((name, scope_key(scope)))

    def require_entry(self, name, scope):
        e = self.entry(name, scope)
        if e is None or not e.versions:
            raise not_found(
                "config not found", name=name, scope=scope
            )
        return e

    # ---- operations ---------------------------------------------------

    def create(self, name, body):
        scope = validate_scope(body.get("scope"))
        inherits = body.get("inherits_active", False)
        if inherits is None:
            inherits = False
        if not isinstance(inherits, bool):
            raise invalid("inherits_active must be a boolean", field="inherits_active")

        has_config = "config" in body and body["config"] is not None
        has_includes = "includes" in body and body["includes"] is not None

        if has_config and not isinstance(body["config"], dict):
            raise invalid("config must be a JSON object", field="config")
        if has_includes:
            if not isinstance(body["includes"], list):
                raise invalid("includes must be a list", field="includes")
            for i, ref in enumerate(body["includes"]):
                validate_include(ref, i)

        with self.lock:
            key = (name, scope_key(scope))
            entry = self.entries.get(key)
            active = None
            if entry is not None and entry.active is not None:
                active = entry.get(entry.active)

            if has_config:
                config = body["config"]
            elif inherits and active is not None:
                config = active.config
            elif inherits:
                config = {}
            else:
                raise invalid("config is required", field="config")

            if has_includes:
                includes = body["includes"]
            elif inherits and active is not None:
                includes = active.includes
            else:
                includes = []

            # Idempotency: identical content to the latest version -> no new version.
            if entry is not None and entry.versions:
                latest = entry.versions[-1]
                if latest.fingerprint == content_fingerprint(config, includes):
                    return entry, latest

            if entry is None:
                entry = ConfigEntry(name, scope)
                self.entries[key] = entry
            if len(entry.versions) >= MAX_VERSIONS:
                raise conflict(
                    "maximum number of versions reached",
                    name=name, scope=scope, max_versions=MAX_VERSIONS,
                )
            version = Version(len(entry.versions) + 1, config, includes)
            entry.versions.append(version)
            entry.active = version.number
            return entry, version

    def activate(self, name, scope, number):
        with self.lock:
            entry = self.require_entry(name, scope)
            version = entry.get(number)
            if version is None:
                raise conflict(
                    "version does not exist for this config",
                    name=name, scope=scope, version=number,
                )
            entry.active = version.number
            return entry, version

    def rollback(self, name, scope, to_version):
        with self.lock:
            entry = self.require_entry(name, scope)
            if entry.active is not None and to_version > entry.active:
                raise conflict(
                    "rollback target must not be newer than the active version",
                    name=name, scope=scope, to_version=to_version,
                    active_version=entry.active,
                )
            return self.activate(name, scope, to_version)

    # ---- resolution ---------------------------------------------------

    def resolve(self, root_name, root_scope, root_config, root_includes, root_version):
        """Resolve a root node. Caller must hold the lock."""
        graph = []
        seen = set()
        memo = {}
        stack = []
        on_stack = set()

        root_id = (root_name, scope_key(root_scope), root_version)

        def resolve_node(node_id, name, scope, config, includes, depth):
            if node_id in memo:
                return memo[node_id]
            if node_id in on_stack:
                cycle = [
                    {"name": n, "scope": dict(s), "version": v} for (n, s, v) in stack
                ] + [{"name": name, "scope": dict(scope_key(scope)), "version": node_id[2]}]
                raise ApiError(409, "cycle_detected", "include cycle detected", {"cycle": cycle})
            stack.append(node_id)
            on_stack.add(node_id)
            acc = {}
            for ref in includes:
                ref_name = ref["name"]
                ref_scope = ref.get("scope") or {}
                ref_version = ref.get("version")
                entry = self.entry(ref_name, ref_scope)
                if entry is None or not entry.versions:
                    raise not_found(
                        "included config not found",
                        name=ref_name, scope=ref_scope,
                    )
                if ref_version is None:
                    if entry.active is None:
                        raise not_found(
                            "included config has no active version",
                            name=ref_name, scope=ref_scope,
                        )
                    ref_version = entry.active
                v = entry.get(ref_version)
                if v is None:
                    raise not_found(
                        "included config version not found",
                        name=ref_name, scope=ref_scope, version=ref_version,
                    )
                child_id = (ref_name, scope_key(ref_scope), v.number)
                child = resolve_node(
                    child_id, entry.name, entry.scope, v.config, v.includes, depth + 1
                )
                acc = deep_merge(acc, child, [])
            acc = deep_merge(acc, config, [])
            stack.pop()
            on_stack.discard(node_id)
            if node_id not in seen:
                seen.add(node_id)
                graph.append({"name": name, "scope": dict(scope), "version_used": node_id[2]})
                if len(graph) > MAX_INCLUDE_CHAIN + 1:
                    raise unprocessable(
                        "include chain too long",
                        reason="max_depth", max=MAX_INCLUDE_CHAIN,
                    )
            memo[node_id] = acc
            return acc

        try:
            resolved = resolve_node(root_id, root_name, root_scope, root_config, root_includes, 0)
        except RecursionError:
            raise unprocessable("include chain too long", reason="max_depth", max=MAX_INCLUDE_CHAIN)
        return resolved, graph


def deep_merge(left, right, path):
    """Return a new object: right deep-merged on top of left (both dicts)."""
    out = dict(left)
    for key, rval in right.items():
        if key in out:
            lval = out[key]
            l_obj = isinstance(lval, dict)
            r_obj = isinstance(rval, dict)
            if l_obj and r_obj:
                out[key] = deep_merge(lval, rval, path + [key])
                continue
            if l_obj != r_obj:
                p = json_pointer(path + [key])
                raise unprocessable(
                    "incompatible types while merging at %s" % p,
                    path=p,
                    left_type=json_type(lval),
                    right_type=json_type(rval),
                )
        out[key] = rval
    return out


def json_type(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    return "object"


STORE = Store()


# --------------------------------------------------------------------------
# Handlers
# --------------------------------------------------------------------------

def summary(entry, version):
    return {
        "name": entry.name,
        "scope": entry.scope,
        "version": version.number,
        "active": entry.active == version.number,
    }


def raw_view(entry, version):
    out = summary(entry, version)
    out["config"] = version.config
    out["includes"] = version.includes
    return out


def h_create(name, body):
    entry, version = STORE.create(name, body)
    with STORE.lock:
        return 201, summary(entry, version)


def h_versions(name, body):
    scope = validate_scope(body.get("scope"))
    with STORE.lock:
        entry = STORE.require_entry(name, scope)
        return 200, {
            "name": entry.name,
            "scope": entry.scope,
            "versions": [
                {"version": v.number, "active": entry.active == v.number}
                for v in entry.versions
            ],
        }


def h_get_version(name, number, body):
    scope = validate_scope(body.get("scope"))
    with STORE.lock:
        entry = STORE.require_entry(name, scope)
        version = entry.get(number)
        if version is None:
            raise not_found("version not found", name=name, scope=scope, version=number)
        return 200, raw_view(entry, version)


def h_active(name, body):
    scope = validate_scope(body.get("scope"))
    with STORE.lock:
        entry = STORE.require_entry(name, scope)
        if entry.active is None:
            raise not_found("no active version", name=name, scope=scope)
        return 200, raw_view(entry, entry.get(entry.active))


def h_activate(name, number, body):
    scope = validate_scope(body.get("scope"))
    with STORE.lock:
        entry, version = STORE.activate(name, scope, number)
        return 200, summary(entry, version)


def h_rollback(name, body):
    scope = validate_scope(body.get("scope"))
    if "to_version" not in body:
        raise invalid("to_version is required", field="to_version")
    to_version = body["to_version"]
    if not is_int(to_version):
        raise invalid("to_version must be an integer", field="to_version")
    if to_version < 1:
        raise invalid("to_version must be >= 1", field="to_version")
    with STORE.lock:
        entry, version = STORE.rollback(name, scope, to_version)
        return 200, summary(entry, version)


def h_resolve(name, body):
    scope = validate_scope(body.get("scope"))
    version_req = body.get("version")
    if version_req is not None and (not is_int(version_req) or version_req < 1):
        raise invalid("version must be a positive integer", field="version")
    dry_run = body.get("dry_run", False)
    if dry_run is None:
        dry_run = False
    if not isinstance(dry_run, bool):
        raise invalid("dry_run must be a boolean", field="dry_run")

    inline_config = body.get("config")
    inline_includes = body.get("includes")
    if inline_config is not None and not isinstance(inline_config, dict):
        raise invalid("config must be a JSON object", field="config")
    if inline_includes is not None:
        if not isinstance(inline_includes, list):
            raise invalid("includes must be a list", field="includes")
        for i, ref in enumerate(inline_includes):
            validate_include(ref, i)

    with STORE.lock:
        entry = STORE.entry(name, scope)
        if dry_run and (inline_config is not None or inline_includes is not None):
            # Resolve a hypothetical version without storing it.
            config = inline_config if inline_config is not None else {}
            includes = inline_includes if inline_includes is not None else []
            number = version_req
            entry_scope = entry.scope if entry is not None else scope
        else:
            if entry is None or not entry.versions:
                raise not_found("config not found", name=name, scope=scope)
            if version_req is not None:
                v = entry.get(version_req)
                if v is None:
                    raise not_found(
                        "version not found", name=name, scope=scope, version=version_req
                    )
            else:
                if entry.active is None:
                    raise not_found("no active version", name=name, scope=scope)
                v = entry.get(entry.active)
            config, includes, number = v.config, v.includes, v.number
            entry_scope = entry.scope
        resolved, graph = STORE.resolve(name, entry_scope, config, includes, number)
        return 200, {
            "name": name,
            "scope": entry_scope,
            "version_used": number,
            "resolved_config": resolved,
            "resolution_graph": graph,
        }


def parse_version_segment(seg):
    if not seg or not seg.isdigit() or not seg.isascii():
        raise invalid("version must be a positive integer", field="version", value=seg)
    return int(seg)


def route(method, raw_path, body_fn):
    path = urlsplit(raw_path).path
    if path == "/healthz":
        if method != "GET":
            raise ApiError(405, "method_not_allowed", "method not allowed")
        return 200, {"ok": True}

    prefix = "/v1/configs/"
    if not path.startswith(prefix):
        raise not_found("route not found", path=path)
    rest = path[len(prefix):]
    if method != "POST":
        raise ApiError(405, "method_not_allowed", "method not allowed")

    if "/" in rest:
        raw_name, _, tail = rest.partition("/")
        name = unquote(raw_name)
        if not name:
            raise invalid("name must be a non-empty string", field="name")
        if "/" in tail:
            raise not_found("route not found", path=path)
        seg, sep, action = tail.partition(":")
        if sep and action != "activate":
            raise not_found("route not found", path=path)
        number = parse_version_segment(unquote(seg))
        body = body_fn()
        if sep:
            return h_activate(name, number, body)
        return h_get_version(name, number, body)

    base, sep, action = rest.rpartition(":")
    actions = {
        "versions": h_versions,
        "active": h_active,
        "rollback": h_rollback,
        "resolve": h_resolve,
    }
    if sep and action in actions:
        name = unquote(base)
        if not name:
            raise invalid("name must be a non-empty string", field="name")
        return actions[action](name, body_fn())
    name = unquote(rest)
    if not name:
        raise invalid("name must be a non-empty string", field="name")
    return h_create(name, body_fn())


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ConfigServer/1.0"

    def log_message(self, fmt, *args):  # keep quiet
        pass

    def _send(self, status, payload):
        data = (canonical_json(payload) + "\n").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _send_error(self, err):
        self._send(err.status, {
            "error": {"code": err.code, "message": err.message, "details": err.details}
        })

    def _read_body(self):
        length = self.headers.get("Content-Length")
        if length is None:
            if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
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
            raise ApiError(413, "too_large", "request body exceeds 1 MiB",
                           {"max_bytes": MAX_BODY_BYTES})
        return self.rfile.read(n)

    def _read_chunked(self):
        chunks = []
        total = 0
        while True:
            line = self.rfile.readline(65537)
            try:
                size = int(line.split(b";")[0].strip(), 16)
            except ValueError:
                raise invalid("invalid chunked encoding")
            if size == 0:
                while self.rfile.readline(65537) not in (b"\r\n", b"\n", b""):
                    pass
                break
            total += size
            if total > MAX_BODY_BYTES:
                self.close_connection = True
                raise ApiError(413, "too_large", "request body exceeds 1 MiB",
                               {"max_bytes": MAX_BODY_BYTES})
            chunks.append(self.rfile.read(size))
            self.rfile.readline(65537)
        return b"".join(chunks)

    def _handle(self):
        body_cache = {}

        def body_fn():
            if "body" not in body_cache:
                body_cache["body"] = parse_json_body(raw)
            return body_cache["body"]

        try:
            raw = self._read_body() if self.command in ("POST", "PUT", "PATCH") else b""
            status, payload = route(self.command, self.path, body_fn)
            self._send(status, payload)
        except ApiError as err:
            self._send_error(err)
        except Exception as exc:  # pragma: no cover - safety net
            self._send_error(ApiError(500, "internal", "internal server error",
                                      {"reason": type(exc).__name__}))

    do_GET = _handle
    do_POST = _handle
    do_PUT = _handle
    do_PATCH = _handle
    do_DELETE = _handle
    do_HEAD = _handle


def main(argv=None):
    parser = argparse.ArgumentParser(description="Versioned JSON configuration service")
    parser.add_argument("--address", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args(argv)
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 10000))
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
