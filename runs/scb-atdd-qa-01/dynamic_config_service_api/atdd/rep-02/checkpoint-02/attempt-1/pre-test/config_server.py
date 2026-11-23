"""Versioned JSON configuration service.

Single-process HTTP/JSON service storing immutable config versions per
(name, scope) pair, with activation/rollback and include-based resolution.
"""

import argparse
import copy
import json
import math
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

MAX_BODY = 1024 * 1024
MAX_INCLUDE_CHAIN = 64
MAX_VERSIONS = 10000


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


# --------------------------------------------------------------------------- json helpers


def _reject_constant(name):
    raise ValueError("invalid JSON constant: %s" % name)


def parse_json(raw):
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ApiError("invalid_input", "request body is not valid UTF-8")
    if text.startswith("﻿"):
        text = text[1:]
    try:
        return json.loads(text, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        raise ApiError("invalid_input", "request body is not valid JSON", {"reason": str(exc)})


def _normalize_numbers(value):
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
    return (
        json.dumps(
            _normalize_numbers(value),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")


def json_pointer(parts):
    return "".join("/" + p.replace("~", "~0").replace("/", "~1") for p in parts)


# --------------------------------------------------------------------------- validation


def validate_scope(scope, field="scope"):
    if not isinstance(scope, dict):
        raise ApiError("invalid_input", "%s must be an object of string to string" % field, {"field": field})
    for k, v in scope.items():
        if not isinstance(v, str):
            raise ApiError(
                "invalid_input",
                "%s values must be strings" % field,
                {"field": "%s.%s" % (field, k)},
            )
    return dict(scope)


def scope_key(scope):
    return tuple(sorted(scope.items()))


def validate_name(name, field="name"):
    if not isinstance(name, str) or name == "":
        raise ApiError("invalid_input", "%s must be a non-empty string" % field, {"field": field})
    return name


def validate_version_int(v, field):
    if isinstance(v, bool) or not isinstance(v, int):
        raise ApiError("invalid_input", "%s must be an integer" % field, {"field": field})
    if v < 1:
        raise ApiError("invalid_input", "%s must be >= 1" % field, {"field": field})
    return v


def validate_includes(includes):
    if not isinstance(includes, list):
        raise ApiError("invalid_input", "includes must be a list", {"field": "includes"})
    out = []
    for i, ref in enumerate(includes):
        field = "includes[%d]" % i
        if not isinstance(ref, dict):
            raise ApiError("invalid_input", "include reference must be an object", {"field": field})
        unknown = set(ref) - {"name", "scope", "version"}
        if unknown:
            raise ApiError(
                "invalid_input",
                "unknown fields in include reference",
                {"field": field, "unknown": sorted(unknown)},
            )
        if "name" not in ref:
            raise ApiError("invalid_input", "include reference requires name", {"field": field + ".name"})
        validate_name(ref["name"], field + ".name")
        if "scope" in ref:
            validate_scope(ref["scope"], field + ".scope")
        if ref.get("version") is not None:
            validate_version_int(ref["version"], field + ".version")
        out.append(copy.deepcopy(ref))
    return out


def require_object(body):
    if not isinstance(body, dict):
        raise ApiError("invalid_input", "request body must be a JSON object")
    return body


def body_scope(body):
    return validate_scope(body.get("scope", {}))


# --------------------------------------------------------------------------- store


class Pair:
    __slots__ = ("name", "scope", "versions", "active")

    def __init__(self, name, scope):
        self.name = name
        self.scope = scope
        self.versions = []  # list of {"config":..., "includes":...}
        self.active = None


class Store:
    def __init__(self):
        self.lock = threading.RLock()
        self.pairs = {}
        self.idempotency = {}  # (name, raw bytes) -> (scope_key, version)

    def get_pair(self, name, scope):
        pair = self.pairs.get((name, scope_key(scope)))
        if pair is None or not pair.versions:
            raise ApiError(
                "not_found",
                "config not found",
                {"name": name, "scope": scope},
            )
        return pair

    def get_version(self, pair, version):
        if version < 1 or version > len(pair.versions):
            raise ApiError(
                "not_found",
                "version not found",
                {"name": pair.name, "scope": pair.scope, "version": version},
            )
        return pair.versions[version - 1]

    # ---- operations

    def create(self, name, raw, body):
        with self.lock:
            idem = self.idempotency.get((name, raw))
            if idem is not None:
                skey, version = idem
                pair = self.pairs[(name, skey)]
                return pair, version

            body = require_object(body)
            unknown = set(body) - {"scope", "config", "includes", "inherits_active"}
            if unknown:
                raise ApiError("invalid_input", "unknown fields in body", {"unknown": sorted(unknown)})
            if "scope" not in body:
                raise ApiError("invalid_input", "scope is required", {"field": "scope"})
            scope = validate_scope(body["scope"])
            inherits = body.get("inherits_active", False)
            if not isinstance(inherits, bool):
                raise ApiError("invalid_input", "inherits_active must be a boolean", {"field": "inherits_active"})

            key = (name, scope_key(scope))
            pair = self.pairs.get(key)
            active = None
            if inherits and pair is not None and pair.active is not None:
                active = pair.versions[pair.active - 1]

            if "config" in body:
                config = body["config"]
                if not isinstance(config, dict):
                    raise ApiError("invalid_input", "config must be a JSON object", {"field": "config"})
                if active is not None:
                    # inherit keys omitted from the new config (deep, new values win)
                    config = overlay(active["config"], config)
                else:
                    config = copy.deepcopy(config)
            elif active is not None:
                config = copy.deepcopy(active["config"])
            else:
                raise ApiError("invalid_input", "config is required", {"field": "config"})

            if "includes" in body and body["includes"] is not None:
                includes = validate_includes(body["includes"])
            elif active is not None:
                includes = copy.deepcopy(active["includes"])
            else:
                includes = []

            if pair is None:
                pair = Pair(name, scope)
                self.pairs[key] = pair
            if len(pair.versions) >= MAX_VERSIONS:
                raise ApiError(
                    "conflict",
                    "maximum number of versions reached",
                    {"name": name, "scope": scope, "max_versions": MAX_VERSIONS},
                )
            pair.versions.append({"config": config, "includes": includes})
            version = len(pair.versions)
            pair.active = version
            self.idempotency[(name, raw)] = (key[1], version)
            return pair, version

    def activate(self, name, scope, version):
        with self.lock:
            pair = self.get_pair(name, scope)
            if version < 1 or version > len(pair.versions):
                raise ApiError(
                    "conflict",
                    "version does not exist for this config",
                    {"name": name, "scope": scope, "version": version},
                )
            pair.active = version
            return pair

    def rollback(self, name, scope, to_version):
        with self.lock:
            pair = self.get_pair(name, scope)
            if to_version > len(pair.versions):
                raise ApiError(
                    "conflict",
                    "version does not exist for this config",
                    {"name": name, "scope": scope, "to_version": to_version},
                )
            if to_version > pair.active:
                raise ApiError(
                    "conflict",
                    "rollback target must not be newer than the active version",
                    {"active_version": pair.active, "to_version": to_version},
                )
            pair.active = to_version
            return pair

    # ---- resolution

    def resolve(self, name, scope, version, inline=None):
        with self.lock:
            graph = []
            memo = {}
            stack = []
            if inline is not None:
                resolved = self._resolve_content(inline["config"], inline["includes"], graph, memo, stack)
                return None, resolved, graph
            pair = self.get_pair(name, scope)
            if version is None:
                version = pair.active
            self.get_version(pair, version)
            resolved = self._resolve_node(pair, version, graph, memo, stack)
            return version, resolved, graph

    def _resolve_ref(self, ref, graph, memo, stack):
        scope = ref.get("scope", {})
        pair = self.pairs.get((ref["name"], scope_key(scope)))
        if pair is None or not pair.versions:
            raise ApiError(
                "not_found",
                "included config not found",
                {"name": ref["name"], "scope": scope},
            )
        version = ref.get("version")
        if version is None:
            version = pair.active
        self.get_version(pair, version)
        return self._resolve_node(pair, version, graph, memo, stack)

    def _resolve_node(self, pair, version, graph, memo, stack):
        ident = (pair.name, scope_key(pair.scope), version)
        if ident in stack:
            cycle = [
                {"name": n, "scope": dict(s), "version": v}
                for (n, s, v) in stack[stack.index(ident):] + [ident]
            ]
            raise ApiError("cycle_detected", "include cycle detected", {"cycle": cycle})
        if ident in memo:
            return memo[ident]
        if len(stack) >= MAX_INCLUDE_CHAIN:
            raise ApiError(
                "unprocessable",
                "include chain too long",
                {"reason": "max_depth", "max_depth": MAX_INCLUDE_CHAIN},
            )
        stack.append(ident)
        try:
            data = pair.versions[version - 1]
            resolved = self._resolve_content(data["config"], data["includes"], graph, memo, stack)
        finally:
            stack.pop()
        memo[ident] = resolved
        graph.append({"name": pair.name, "scope": dict(pair.scope), "version_used": version})
        if len(graph) > MAX_INCLUDE_CHAIN:
            raise ApiError(
                "unprocessable",
                "include chain too long",
                {"reason": "max_depth", "max_depth": MAX_INCLUDE_CHAIN},
            )
        return resolved

    def _resolve_content(self, config, includes, graph, memo, stack):
        acc = {}
        for ref in includes:
            acc = deep_merge(acc, self._resolve_ref(ref, graph, memo, stack), [])
        return deep_merge(acc, config, [])


def deep_merge(left, right, path):
    out = dict(left)
    for k, rv in right.items():
        if k in out:
            lv = out[k]
            l_obj, r_obj = isinstance(lv, dict), isinstance(rv, dict)
            if l_obj and r_obj:
                out[k] = deep_merge(lv, rv, path + [k])
                continue
            if l_obj != r_obj:
                raise ApiError(
                    "unprocessable",
                    "incompatible types during merge",
                    {"path": json_pointer(path + [k])},
                )
        out[k] = copy.deepcopy(rv)
    return out


def overlay(base, top):
    """Deep-merge `top` over `base` for inheritance; `top` always wins on conflicts."""
    out = copy.deepcopy(base)
    for k, v in top.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = overlay(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


STORE = Store()


# --------------------------------------------------------------------------- handlers


def pair_summary(pair, version):
    return {
        "name": pair.name,
        "scope": pair.scope,
        "version": version,
        "active": pair.active == version,
    }


def raw_version(pair, version):
    data = pair.versions[version - 1]
    out = pair_summary(pair, version)
    out["config"] = data["config"]
    out["includes"] = data["includes"]
    return out


def h_create(name, raw, body):
    pair, version = STORE.create(name, raw, body)
    return 201, pair_summary(pair, version)


def h_versions(name, body):
    scope = body_scope(require_object(body))
    with STORE.lock:
        pair = STORE.get_pair(name, scope)
        return 200, {
            "name": name,
            "scope": pair.scope,
            "versions": [
                {"version": i, "active": pair.active == i} for i in range(1, len(pair.versions) + 1)
            ],
        }


def h_get_version(name, version, body):
    scope = body_scope(require_object(body))
    with STORE.lock:
        pair = STORE.get_pair(name, scope)
        STORE.get_version(pair, version)
        return 200, raw_version(pair, version)


def h_active(name, body):
    scope = body_scope(require_object(body))
    with STORE.lock:
        pair = STORE.get_pair(name, scope)
        return 200, raw_version(pair, pair.active)


def h_activate(name, version, body):
    scope = body_scope(require_object(body))
    pair = STORE.activate(name, scope, version)
    return 200, pair_summary(pair, version)


def h_rollback(name, body):
    body = require_object(body)
    scope = body_scope(body)
    if "to_version" not in body:
        raise ApiError("invalid_input", "to_version is required", {"field": "to_version"})
    to_version = validate_version_int(body["to_version"], "to_version")
    pair = STORE.rollback(name, scope, to_version)
    return 200, pair_summary(pair, to_version)


def h_resolve(name, body):
    body = require_object(body)
    scope = body_scope(body)
    version = body.get("version")
    if version is not None:
        version = validate_version_int(version, "version")
    dry_run = body.get("dry_run", False)
    if not isinstance(dry_run, bool):
        raise ApiError("invalid_input", "dry_run must be a boolean", {"field": "dry_run"})
    inline = None
    if dry_run and ("config" in body or "includes" in body):
        config = body.get("config", {})
        if not isinstance(config, dict):
            raise ApiError("invalid_input", "config must be a JSON object", {"field": "config"})
        includes = validate_includes(body.get("includes") or [])
        inline = {"config": config, "includes": includes}
    version_used, resolved, graph = STORE.resolve(name, scope, version, inline)
    if inline is not None:
        graph = graph + [{"name": name, "scope": scope, "version_used": None}]
    return 200, {
        "name": name,
        "scope": scope,
        "version_used": version_used,
        "resolved_config": resolved,
        "resolution_graph": graph,
    }


SINGLE_ACTIONS = {
    "versions": h_versions,
    "active": h_active,
    "rollback": h_rollback,
    "resolve": h_resolve,
}


def parse_version_segment(seg):
    if not seg.isdigit():
        raise ApiError("invalid_input", "version must be a positive integer", {"version": seg})
    return int(seg)


def route(method, path, raw):
    """Return (status, payload)."""
    if path == "/healthz":
        if method != "GET":
            raise ApiError("not_found", "route not found", {"path": path})
        return 200, {"ok": True}

    prefix = "/v1/configs/"
    if method != "POST" or not path.startswith(prefix):
        raise ApiError("not_found", "route not found", {"path": path})
    segs = path[len(prefix):].split("/")
    segs = [unquote(s) for s in segs]

    def body():
        if not raw.strip():
            return {}
        return parse_json(raw)

    if len(segs) == 1:
        seg = segs[0]
        head, sep, action = seg.rpartition(":")
        if sep and action in SINGLE_ACTIONS and head:
            return SINGLE_ACTIONS[action](validate_name(head), body())
        name = validate_name(seg)
        if not raw.strip():
            raise ApiError("invalid_input", "request body is required")
        return h_create(name, raw, parse_json(raw))
    if len(segs) == 2 and segs[0]:
        name, vseg = segs
        if vseg.endswith(":activate"):
            version = parse_version_segment(vseg[: -len(":activate")])
            return h_activate(name, version, body())
        if ":" in vseg:
            raise ApiError("not_found", "route not found", {"path": path})
        return h_get_version(name, parse_version_segment(vseg), body())
    raise ApiError("not_found", "route not found", {"path": path})


class Handler(BaseHTTPRequestHandler):
    server_version = "ConfigServer/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # quiet
        pass

    def _send(self, status, payload):
        data = canonical_json(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read_body(self):
        length = self.headers.get("Content-Length")
        if length is None:
            return b""
        try:
            n = int(length)
        except ValueError:
            raise ApiError("invalid_input", "invalid Content-Length")
        if n < 0:
            raise ApiError("invalid_input", "invalid Content-Length")
        if n > MAX_BODY:
            # drain the body so the client can read our response
            remaining = n
            while remaining > 0:
                chunk = self.rfile.read(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
            raise ApiError("too_large", "request body exceeds 1 MiB", {"max_bytes": MAX_BODY})
        return self.rfile.read(n) if n else b""

    def _handle(self, method):
        try:
            raw = self._read_body()
            path = urlsplit(self.path).path
            status, payload = route(method, path, raw)
        except ApiError as e:
            status, payload = e.status, e.body()
        except Exception as e:  # pragma: no cover
            status, payload = 500, ApiError("internal", "internal error", {"reason": str(e)}).body()
        try:
            self._send(status, payload)
        except (BrokenPipeError, ConnectionResetError):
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
    parser = argparse.ArgumentParser(description="Versioned JSON config service")
    parser.add_argument("--address", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args(argv)
    sys.setrecursionlimit(10000)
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
