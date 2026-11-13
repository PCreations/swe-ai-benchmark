#!/usr/bin/env python3
"""Versioned, scoped JSON configuration service.

Single-process HTTP/JSON server (stdlib only). Stores immutable versions of
JSON config objects per (name, scope) pair, supports activation/rollback and
resolution of transitive includes with deterministic deep-merge.
"""

import argparse
import json
import math
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

MAX_BODY = 1024 * 1024
MAX_DEPTH = 64
MAX_VERSIONS = 10_000
ACTIONS = ("versions", "active", "rollback", "resolve")


# --------------------------------------------------------------------------- errors


class ApiError(Exception):
    STATUS = {
        "invalid_input": 400,
        "not_found": 404,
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
        return {"error": {"code": self.code, "message": self.message, "details": self.details}}


def invalid(message, **details):
    return ApiError("invalid_input", message, details)


# --------------------------------------------------------------------------- JSON helpers


def _normalize_numbers(value):
    """Render integral floats as integers (canonical JSON)."""
    if isinstance(value, float):
        if value.is_integer() and abs(value) < 2**63:
            return int(value)
        return value
    if isinstance(value, dict):
        return {k: _normalize_numbers(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_numbers(v) for v in value]
    return value


def canonical_dumps(value):
    text = json.dumps(
        _normalize_numbers(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return (text + "\n").encode("utf-8")


def _reject_constant(name):
    raise ValueError(f"invalid JSON constant {name}")


def parse_body(raw):
    if not raw.strip():
        return {}
    if raw.startswith(b"\xef\xbb\xbf"):
        raise invalid("request body must not start with a BOM")
    try:
        text = raw.decode("utf-8")
        data = json.loads(text, parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError) as e:
        raise invalid("malformed JSON body", reason=str(e))
    if not isinstance(data, dict):
        raise invalid("request body must be a JSON object")
    return data


def json_pointer(parts):
    return "".join("/" + p.replace("~", "~0").replace("/", "~1") for p in parts)


# --------------------------------------------------------------------------- validation


def validate_scope(value, field="scope"):
    if not isinstance(value, dict):
        raise invalid(f"{field} must be an object of string to string", field=field)
    for k, v in value.items():
        if not isinstance(v, str):
            raise invalid(f"{field} values must be strings", field=f"{field}.{k}")
    return dict(value)


def get_scope(body):
    if "scope" not in body:
        return {}
    return validate_scope(body["scope"])


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def validate_version_value(v, field):
    if not is_int(v) or v < 1:
        raise invalid(f"{field} must be a positive integer", field=field)
    return v


def validate_includes(value):
    if not isinstance(value, list):
        raise invalid("includes must be a list", field="includes")
    for i, ref in enumerate(value):
        field = f"includes[{i}]"
        if not isinstance(ref, dict):
            raise invalid("include reference must be an object", field=field)
        unknown = set(ref) - {"name", "scope", "version"}
        if unknown:
            raise invalid("unknown fields in include reference", field=field, fields=sorted(unknown))
        name = ref.get("name")
        if not isinstance(name, str) or not name:
            raise invalid("include name must be a non-empty string", field=f"{field}.name")
        validate_scope(ref.get("scope", {}), field=f"{field}.scope")
        v = ref.get("version")
        if v is not None:
            validate_version_value(v, f"{field}.version")
    return value


def scope_key(scope):
    return tuple(sorted(scope.items()))


# --------------------------------------------------------------------------- store


class Version:
    __slots__ = ("number", "config", "includes")

    def __init__(self, number, config, includes):
        self.number = number
        self.config = config
        self.includes = includes


class Pair:
    def __init__(self, name, scope):
        self.name = name
        self.scope = scope
        self.versions = []  # index i -> version i+1
        self.active = None
        self.request_index = {}  # raw body bytes -> version number

    def get(self, number):
        if is_int(number) and 1 <= number <= len(self.versions):
            return self.versions[number - 1]
        return None


class Store:
    def __init__(self):
        self.lock = threading.RLock()
        self.pairs = {}

    def pair(self, name, scope):
        return self.pairs.get((name, scope_key(scope)))

    def require_pair(self, name, scope):
        p = self.pair(name, scope)
        if p is None or not p.versions:
            raise ApiError("not_found", "config not found", {"name": name, "scope": scope})
        return p


STORE = Store()


# --------------------------------------------------------------------------- merge / resolve


def deep_merge(left, right, path):
    """Merge right onto left (both dicts), returning a new dict."""
    out = dict(left)
    for k, rv in right.items():
        if k in out:
            lv = out[k]
            l_obj, r_obj = isinstance(lv, dict), isinstance(rv, dict)
            if l_obj and r_obj:
                out[k] = deep_merge(lv, rv, path + [k])
                continue
            if l_obj != r_obj:
                ptr = json_pointer(path + [k])
                raise ApiError(
                    "unprocessable",
                    f"incompatible types at {ptr}",
                    {"path": ptr, "reason": "type_conflict"},
                )
        out[k] = rv
    return out


class Resolver:
    def __init__(self, store):
        self.store = store
        self.memo = {}  # triplet -> resolved config
        self.graph = []
        self.stack = []
        self.on_stack = set()

    def resolve_ref(self, name, scope, version):
        p = self.store.pair(name, scope)
        if p is None or not p.versions:
            raise ApiError("not_found", "referenced config not found", {"name": name, "scope": scope})
        if version is None:
            ver = p.get(p.active)
        else:
            ver = p.get(version)
            if ver is None:
                raise ApiError(
                    "not_found",
                    "referenced config version not found",
                    {"name": name, "scope": scope, "version": version},
                )
        return self.resolve_node(name, scope, ver.number, ver.config, ver.includes)

    def resolve_node(self, name, scope, number, config, includes):
        triplet = (name, scope_key(scope), number)
        if triplet in self.on_stack:
            chain = [{"name": n, "scope": dict(s), "version": v} for n, s, v in self.stack]
            chain.append({"name": name, "scope": scope, "version": number})
            raise ApiError("cycle_detected", "include cycle detected", {"cycle": chain})
        if number is not None and triplet in self.memo:
            return self.memo[triplet]
        if len(self.stack) + 1 > MAX_DEPTH:
            raise ApiError(
                "unprocessable",
                f"include chain exceeds maximum length of {MAX_DEPTH}",
                {"reason": "max_depth", "max": MAX_DEPTH},
            )
        self.stack.append(triplet)
        self.on_stack.add(triplet)
        try:
            acc = {}
            for ref in includes:
                sub = self.resolve_ref(ref["name"], ref.get("scope", {}), ref.get("version"))
                acc = deep_merge(acc, sub, [])
            acc = deep_merge(acc, config, [])
        finally:
            self.stack.pop()
            self.on_stack.discard(triplet)
        if number is not None:
            self.memo[triplet] = acc
        self.graph.append({"name": name, "scope": scope, "version_used": number})
        return acc


# --------------------------------------------------------------------------- handlers


def handle_create(name, body, raw):
    scope = get_scope(body)
    inherits = body.get("inherits_active", False)
    if not isinstance(inherits, bool):
        raise invalid("inherits_active must be a boolean", field="inherits_active")
    has_config = "config" in body
    has_includes = "includes" in body and body["includes"] is not None
    if has_config and not isinstance(body["config"], dict):
        raise invalid("config must be a JSON object", field="config")
    if has_includes:
        validate_includes(body["includes"])

    with STORE.lock:
        p = STORE.pair(name, scope)
        if p is not None and raw in p.request_index:
            number = p.request_index[raw]
            return 200, {"name": name, "scope": scope, "version": number, "active": p.active == number}

        active = p.get(p.active) if p is not None and p.active else None
        if has_config:
            config = body["config"]
        elif inherits and active is not None:
            config = active.config
        else:
            raise invalid("config is required", field="config")
        if has_includes:
            includes = body["includes"]
        elif inherits and active is not None:
            includes = active.includes
        else:
            includes = []

        if p is None:
            p = Pair(name, scope)
            STORE.pairs[(name, scope_key(scope))] = p
        if len(p.versions) >= MAX_VERSIONS:
            raise ApiError("conflict", "maximum number of versions reached", {"max": MAX_VERSIONS})
        number = len(p.versions) + 1
        # Deep-copy via JSON round trip to guarantee immutability.
        p.versions.append(Version(number, json.loads(json.dumps(config)), json.loads(json.dumps(includes))))
        p.active = number
        p.request_index[raw] = number
        return 201, {"name": name, "scope": scope, "version": number, "active": True}


def handle_versions(name, body):
    scope = get_scope(body)
    with STORE.lock:
        p = STORE.require_pair(name, scope)
        versions = [{"version": v.number, "active": v.number == p.active} for v in p.versions]
        return 200, {"name": name, "scope": scope, "versions": versions}


def raw_view(p, ver):
    return {
        "name": p.name,
        "scope": p.scope,
        "version": ver.number,
        "active": ver.number == p.active,
        "config": ver.config,
        "includes": ver.includes,
    }


def handle_get(name, number, body):
    scope = get_scope(body)
    with STORE.lock:
        p = STORE.require_pair(name, scope)
        ver = p.get(number)
        if ver is None:
            raise ApiError("not_found", "version not found", {"name": name, "scope": scope, "version": number})
        return 200, raw_view(p, ver)


def handle_active(name, body):
    scope = get_scope(body)
    with STORE.lock:
        p = STORE.require_pair(name, scope)
        return 200, raw_view(p, p.get(p.active))


def _activate(name, scope, number):
    p = STORE.require_pair(name, scope)
    if p.get(number) is None:
        raise ApiError(
            "conflict",
            "version does not exist for this config",
            {"name": name, "scope": scope, "version": number},
        )
    p.active = number
    return 200, {"name": name, "scope": scope, "version": number, "active": True}


def handle_activate(name, number, body):
    scope = get_scope(body)
    with STORE.lock:
        return _activate(name, scope, number)


def handle_rollback(name, body):
    scope = get_scope(body)
    if "to_version" not in body:
        raise invalid("to_version is required", field="to_version")
    to_version = validate_version_value(body["to_version"], "to_version")
    with STORE.lock:
        p = STORE.require_pair(name, scope)
        if to_version > p.active:
            raise ApiError(
                "conflict",
                "rollback target must be earlier than or equal to the active version",
                {"active_version": p.active, "to_version": to_version},
            )
        return _activate(name, scope, to_version)


def handle_resolve(name, body):
    scope = get_scope(body)
    version = body.get("version")
    if version is not None:
        validate_version_value(version, "version")
    dry_run = body.get("dry_run", False)
    if not isinstance(dry_run, bool):
        raise invalid("dry_run must be a boolean", field="dry_run")
    inline = dry_run and ("config" in body or "includes" in body)
    if inline:
        config = body.get("config", {})
        if not isinstance(config, dict):
            raise invalid("config must be a JSON object", field="config")
        includes = body.get("includes") or []
        validate_includes(includes)

    with STORE.lock:
        resolver = Resolver(STORE)
        if inline:
            # Resolve a candidate without persisting it.
            resolved = resolver.resolve_node(name, scope, None, config, includes)
            used = None
        else:
            p = STORE.require_pair(name, scope)
            number = p.active if version is None else version
            ver = p.get(number)
            if ver is None:
                raise ApiError("not_found", "version not found", {"name": name, "scope": scope, "version": number})
            resolved = resolver.resolve_node(name, scope, ver.number, ver.config, ver.includes)
            used = ver.number
        return 200, {
            "name": name,
            "scope": scope,
            "version_used": used,
            "resolved_config": resolved,
            "resolution_graph": resolver.graph,
        }


def parse_version_segment(seg):
    if not seg.isdigit() or not seg.isascii():
        raise invalid("version must be a positive integer", field="version")
    n = int(seg)
    if n < 1:
        raise invalid("version must be a positive integer", field="version")
    return n


def route(method, path, raw):
    if path == "/healthz":
        if method != "GET":
            raise ApiError("not_found", "route not found", {"path": path})
        return 200, {"ok": True}
    prefix = "/v1/configs/"
    if method != "POST" or not path.startswith(prefix):
        raise ApiError("not_found", "route not found", {"method": method, "path": path})
    rest = path[len(prefix):]
    if not rest:
        raise ApiError("not_found", "route not found", {"path": path})

    if "/" in rest:
        name_enc, tail = rest.split("/", 1)
        name = unquote(name_enc)
        if not name:
            raise invalid("name must be a non-empty string", field="name")
        if tail.endswith(":activate"):
            number = parse_version_segment(unquote(tail[: -len(":activate")]))
            return handle_activate(name, number, parse_body(raw))
        number = parse_version_segment(unquote(tail))
        return handle_get(name, number, parse_body(raw))

    action = None
    if ":" in rest:
        head, suffix = rest.rsplit(":", 1)
        if suffix in ACTIONS:
            rest, action = head, suffix
    name = unquote(rest)
    if not name:
        raise invalid("name must be a non-empty string", field="name")
    body = parse_body(raw)
    if action is None:
        if not raw.strip():
            raise invalid("request body is required")
        return handle_create(name, body, raw)
    if action == "versions":
        return handle_versions(name, body)
    if action == "active":
        return handle_active(name, body)
    if action == "rollback":
        return handle_rollback(name, body)
    return handle_resolve(name, body)


# --------------------------------------------------------------------------- HTTP


class Handler(BaseHTTPRequestHandler):
    server_version = "ConfigServer/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # quiet
        pass

    def _send(self, status, payload, close=False):
        data = canonical_dumps(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        if close:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(data)

    def _handle(self, method):
        try:
            length_hdr = self.headers.get("Content-Length")
            if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
                raise ApiError("invalid_input", "chunked transfer encoding not supported", status=411)
            try:
                length = int(length_hdr) if length_hdr else 0
                if length < 0:
                    raise ValueError
            except ValueError:
                raise invalid("invalid Content-Length header")
            if length > MAX_BODY:
                # Drain a bounded amount so the client can read our reply.
                remaining = min(length, 16 * MAX_BODY)
                while remaining > 0:
                    chunk = self.rfile.read(min(65536, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                err = ApiError("too_large", "request body exceeds 1 MiB", {"max_bytes": MAX_BODY})
                self._send(err.status, err.body(), close=True)
                return
            raw = self.rfile.read(length) if length else b""
            path = urlsplit(self.path).path
            status, payload = route(method, path, raw)
            self._send(status, payload)
        except ApiError as e:
            self._send(e.status, e.body())
        except Exception as e:  # pragma: no cover - safety net
            err = ApiError("internal", "internal server error", {"type": type(e).__name__})
            try:
                self._send(err.status, err.body(), close=True)
            except Exception:
                pass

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
    parser = argparse.ArgumentParser(description="Versioned JSON configuration service")
    parser.add_argument("--address", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args(argv)
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 10000))
    httpd = ThreadingHTTPServer((args.address, args.port), Handler)
    httpd.daemon_threads = True
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
