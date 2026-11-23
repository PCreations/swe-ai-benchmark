#!/usr/bin/env python3
"""Versioned JSON configuration service.

Stores immutable config versions per (name, scope), supports activation,
rollback, and resolution of transitive includes with deterministic deep-merge.
Standard library only.
"""
import argparse
import json
import math
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

MAX_BODY_BYTES = 1024 * 1024
MAX_INCLUDE_DEPTH = 64
MAX_VERSIONS = 10000

ACTIONS = ("versions", "active", "rollback", "resolve")


# --------------------------------------------------------------------------
# Errors & JSON helpers
# --------------------------------------------------------------------------

class APIError(Exception):
    def __init__(self, status, code, message, details=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


def invalid(message, **details):
    return APIError(400, "invalid_input", message, details)


def not_found(message, **details):
    return APIError(404, "not_found", message, details)


def conflict(message, **details):
    return APIError(409, "conflict", message, details)


def unprocessable(message, **details):
    return APIError(422, "unprocessable", message, details)


def _normalize_numbers(value):
    """Render integral floats as integers (canonical number form)."""
    if isinstance(value, float):
        if value.is_integer() and abs(value) < 1e16:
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
    if raw is None or raw.strip() == b"":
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
    if not parts:
        return ""
    return "".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in parts)


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def validate_scope(scope, field="scope", required=False):
    if scope is None:
        if required:
            raise invalid("%s is required" % field, field=field)
        return {}
    if not isinstance(scope, dict):
        raise invalid("%s must be an object of string to string" % field, field=field)
    for k, v in scope.items():
        if not isinstance(v, str):
            raise invalid(
                "%s values must be strings" % field, field=field, key=k
            )
    return dict(scope)


def validate_name(name):
    if not isinstance(name, str) or name == "":
        raise invalid("name must be a non-empty string", field="name")
    return name


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def validate_includes(includes):
    if includes is None:
        return []
    if not isinstance(includes, list):
        raise invalid("includes must be a list", field="includes")
    for i, ref in enumerate(includes):
        field = "includes[%d]" % i
        if not isinstance(ref, dict):
            raise invalid("include reference must be an object", field=field)
        name = ref.get("name")
        if not isinstance(name, str) or name == "":
            raise invalid(
                "include reference name must be a non-empty string",
                field=field + ".name",
            )
        if "scope" in ref:
            validate_scope(ref["scope"], field=field + ".scope")
        if "version" in ref and ref["version"] is not None:
            v = ref["version"]
            if not is_int(v):
                raise invalid(
                    "include reference version must be an integer or null",
                    field=field + ".version",
                )
            if v < 1:
                raise unprocessable(
                    "include reference version must be >= 1",
                    field=field + ".version",
                )
    return includes


def parse_version_segment(seg):
    try:
        if not seg or not (seg.isdigit() or (seg[0] == "-" and seg[1:].isdigit())):
            raise ValueError
        return int(seg)
    except ValueError:
        raise invalid("version must be an integer", field="version", value=seg)


# --------------------------------------------------------------------------
# Storage
# --------------------------------------------------------------------------

def scope_key(scope):
    return canonical_json(scope)


class ConfigEntry(object):
    __slots__ = ("name", "scope", "versions", "active")

    def __init__(self, name, scope):
        self.name = name
        self.scope = scope
        self.versions = []  # list of dicts {"config":..., "includes":...}
        self.active = None  # active version number


class Store(object):
    def __init__(self):
        self.lock = threading.RLock()
        self.entries = {}  # (name, scope_key) -> ConfigEntry
        self.idempotency = {}  # (name, canonical body) -> (scope_key, version)

    def get(self, name, scope):
        return self.entries.get((name, scope_key(scope)))

    def require(self, name, scope):
        entry = self.get(name, scope)
        if entry is None or not entry.versions:
            raise not_found(
                "config not found", name=name, scope=scope
            )
        return entry

    # ---- operations ----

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
        if not has_config and not inherits:
            if "config" in body:
                raise invalid("config must be a JSON object", field="config")
            raise invalid("config is required", field="config")
        includes = validate_includes(body.get("includes"))

        idem_key = (name, canonical_json(body))
        with self.lock:
            prior = self.idempotency.get(idem_key)
            if prior is not None:
                entry = self.entries[(name, prior[0])]
                return entry, prior[1], False

            key = (name, scope_key(scope))
            entry = self.entries.get(key)
            active_data = None
            if entry is not None and entry.active is not None:
                active_data = entry.versions[entry.active - 1]

            if has_config and inherits and active_data is not None:
                config = _overlay(active_data["config"], body["config"])
            elif has_config:
                config = body["config"]
            elif inherits and active_data is not None:
                config = active_data["config"]
            else:
                config = {}
            if has_includes:
                stored_includes = includes
            elif inherits and active_data is not None:
                stored_includes = active_data["includes"]
            else:
                stored_includes = []

            if entry is None:
                entry = ConfigEntry(name, scope)
            if len(entry.versions) >= MAX_VERSIONS:
                raise conflict(
                    "maximum number of versions reached",
                    name=name, scope=scope, max_versions=MAX_VERSIONS,
                )
            # deep copies via JSON round-trip guarantee immutability
            entry.versions.append({
                "config": json.loads(json.dumps(config)),
                "includes": json.loads(json.dumps(stored_includes)),
            })
            version = len(entry.versions)
            entry.active = version
            self.entries[key] = entry
            self.idempotency[idem_key] = (key[1], version)
            return entry, version, True

    def activate(self, name, scope, version):
        with self.lock:
            entry = self.require(name, scope)
            if not is_int(version) or version < 1 or version > len(entry.versions):
                raise conflict(
                    "version does not exist for this config",
                    name=name, scope=scope, version=version,
                )
            entry.active = version
            return entry, version

    def rollback(self, name, scope, to_version):
        with self.lock:
            entry = self.require(name, scope)
            if to_version < 1 or to_version > len(entry.versions):
                raise conflict(
                    "version does not exist for this config",
                    name=name, scope=scope, to_version=to_version,
                )
            if to_version > entry.active:
                raise conflict(
                    "can only roll back to an earlier or the currently active version",
                    name=name, scope=scope, to_version=to_version,
                    active_version=entry.active,
                )
            entry.active = to_version
            return entry, to_version

    # ---- resolution ----

    def resolve(self, name, scope, version=None, override=None):
        """Resolve (name, scope, version). Returns (version_used, config, graph).

        `override` (dict with config/includes) resolves an ad-hoc root
        without requiring it to be stored (dry run).
        """
        with self.lock:
            graph = []
            seen_in_graph = set()
            memo = {}

            def lookup(n, s, v, ref_path):
                entry = self.get(n, s)
                if entry is None or not entry.versions:
                    raise not_found(
                        "referenced config not found",
                        name=n, scope=s, path=ref_path,
                    )
                if v is None:
                    v = entry.active
                if v < 1 or v > len(entry.versions):
                    raise not_found(
                        "referenced config version not found",
                        name=n, scope=s, version=v, path=ref_path,
                    )
                return v, entry.versions[v - 1]

            def walk(n, s, v, data, stack, ref_path):
                ident = (n, scope_key(s), v)
                if ident in stack:
                    cycle = [
                        {"name": x[0], "scope": json.loads(x[1]), "version": x[2]}
                        for x in stack[stack.index(ident):]
                    ] + [{"name": n, "scope": s, "version": v}]
                    raise APIError(
                        409, "cycle_detected", "include cycle detected",
                        {"cycle": cycle},
                    )
                if len(stack) + 1 > MAX_INCLUDE_DEPTH:
                    raise unprocessable(
                        "maximum include depth exceeded",
                        reason="max_depth", max_depth=MAX_INCLUDE_DEPTH,
                    )
                if ident in memo and v is not None:
                    result = memo[ident]
                    # still record provenance of everything merged
                    for g in result[1]:
                        gk = (g["name"], scope_key(g["scope"]), g["version_used"])
                        if gk not in seen_in_graph:
                            seen_in_graph.add(gk)
                            graph.append(g)
                    return result[0]

                stack.append(ident)
                local_graph = []
                acc = {}
                for i, ref in enumerate(data["includes"]):
                    rn = ref["name"]
                    rs = ref.get("scope") or {}
                    rv, rdata = lookup(rn, rs, ref.get("version"), ref_path + [i])
                    sub_graph_start = len(graph)
                    resolved = walk(rn, rs, rv, rdata, stack, ref_path + [i])
                    local_graph.extend(graph[sub_graph_start:])
                    acc = deep_merge(acc, resolved, [])
                acc = deep_merge(acc, data["config"], [])
                stack.pop()

                node = {"name": n, "scope": s, "version_used": v}
                gk = (n, scope_key(s), v)
                if gk not in seen_in_graph:
                    seen_in_graph.add(gk)
                    graph.append(node)
                    local_graph.append(node)
                if v is not None:
                    memo[ident] = (acc, _collect_subgraph(acc, local_graph))
                return acc

            if override is not None:
                data = override
                v_used = version
                if version is not None:
                    # validate the requested version if the config exists
                    entry = self.get(name, scope)
                    if entry is not None and entry.versions:
                        v_used, data = lookup(name, scope, version, [])
            else:
                v_used, data = lookup(name, scope, version, [])
            resolved = walk(name, scope, v_used, data, [], [])
            return v_used, resolved, graph


def _collect_subgraph(_acc, local_graph):
    return list(local_graph)


def deep_merge(left, right, path):
    """Merge `right` on top of `left` (both dicts). Returns a new dict."""
    out = dict(left)
    for k, rv in right.items():
        if k in out:
            lv = out[k]
            l_obj = isinstance(lv, dict)
            r_obj = isinstance(rv, dict)
            if l_obj and r_obj:
                out[k] = deep_merge(lv, rv, path + [k])
                continue
            if l_obj != r_obj:
                p = json_pointer(path + [k])
                raise unprocessable(
                    "incompatible types while merging at %s" % (p or "/"),
                    path=p,
                    left_type=_json_type(lv),
                    right_type=_json_type(rv),
                )
        out[k] = _copy(rv)
    return out


def _overlay(left, right):
    """Lenient deep merge used for inherits_active: right wins, objects merge."""
    out = _copy(left)
    for k, rv in right.items():
        lv = out.get(k)
        if isinstance(lv, dict) and isinstance(rv, dict):
            out[k] = _overlay(lv, rv)
        else:
            out[k] = _copy(rv)
    return out


def _copy(v):
    if isinstance(v, dict):
        return {k: _copy(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_copy(x) for x in v]
    return v


def _json_type(v):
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

def handle_create(name, body):
    entry, version, created = STORE.create(name, body)
    return 201, {
        "name": entry.name,
        "scope": entry.scope,
        "version": version,
        "active": entry.active == version,
    }


def handle_versions(name, body):
    scope = validate_scope(body.get("scope"))
    with STORE.lock:
        entry = STORE.require(name, scope)
        versions = [
            {"version": i + 1, "active": entry.active == i + 1}
            for i in range(len(entry.versions))
        ]
        return 200, {"name": name, "scope": entry.scope, "versions": versions}


def _raw_version(entry, version):
    data = entry.versions[version - 1]
    return {
        "name": entry.name,
        "scope": entry.scope,
        "version": version,
        "active": entry.active == version,
        "config": data["config"],
        "includes": data["includes"],
    }


def handle_get_version(name, version, body):
    scope = validate_scope(body.get("scope"))
    with STORE.lock:
        entry = STORE.require(name, scope)
        if version < 1 or version > len(entry.versions):
            raise not_found(
                "version not found", name=name, scope=scope, version=version
            )
        return 200, _raw_version(entry, version)


def handle_active(name, body):
    scope = validate_scope(body.get("scope"))
    with STORE.lock:
        entry = STORE.require(name, scope)
        return 200, _raw_version(entry, entry.active)


def handle_activate(name, version, body):
    scope = validate_scope(body.get("scope"))
    entry, v = STORE.activate(name, scope, version)
    return 200, {"name": name, "scope": entry.scope, "version": v, "active": True}


def handle_rollback(name, body):
    scope = validate_scope(body.get("scope"))
    if "to_version" not in body:
        raise invalid("to_version is required", field="to_version")
    to_version = body["to_version"]
    if not is_int(to_version):
        raise invalid("to_version must be an integer", field="to_version")
    entry, v = STORE.rollback(name, scope, to_version)
    return 200, {"name": name, "scope": entry.scope, "version": v, "active": True}


def handle_resolve(name, body):
    scope = validate_scope(body.get("scope"))
    version = body.get("version")
    if version is not None and (not is_int(version)):
        raise invalid("version must be an integer", field="version")
    dry_run = body.get("dry_run", False)
    if dry_run is None:
        dry_run = False
    if not isinstance(dry_run, bool):
        raise invalid("dry_run must be a boolean", field="dry_run")

    override = None
    if dry_run:
        has_config = body.get("config") is not None
        has_includes = body.get("includes") is not None
        if has_config and not isinstance(body["config"], dict):
            raise invalid("config must be a JSON object", field="config")
        includes = validate_includes(body.get("includes"))
        with STORE.lock:
            entry = STORE.get(name, scope)
            exists = entry is not None and bool(entry.versions)
            if has_config or has_includes or not exists:
                base = None
                if exists:
                    base = entry.versions[
                        (version if version and 1 <= version <= len(entry.versions)
                         else entry.active) - 1
                    ]
                override = {
                    "config": body["config"] if has_config
                    else (base["config"] if base else {}),
                    "includes": includes if has_includes
                    else (base["includes"] if base else []),
                }
                if has_config or has_includes:
                    version = None
            v_used, resolved, graph = STORE.resolve(name, scope, version, override)
    else:
        v_used, resolved, graph = STORE.resolve(name, scope, version, None)
    return 200, {
        "name": name,
        "scope": scope,
        "version_used": v_used,
        "resolved_config": resolved,
        "resolution_graph": graph,
    }


def route(method, path, body_raw):
    path = urlsplit(path).path
    if method == "GET" and path.rstrip("/") == "/healthz":
        return 200, {"ok": True}
    prefix = "/v1/configs/"
    if not path.startswith(prefix):
        raise not_found("route not found", path=path)
    if method != "POST":
        raise APIError(405, "method_not_allowed", "method not allowed",
                       {"method": method})
    rest = path[len(prefix):]
    segments = rest.split("/")
    if len(segments) == 1:
        seg = segments[0]
        action = None
        if ":" in seg:
            base, _, act = seg.rpartition(":")
            if act in ACTIONS:
                seg, action = base, act
        name = validate_name(unquote(seg))
        body = parse_json_body(body_raw)
        if action is None:
            return handle_create(name, body)
        if action == "versions":
            return handle_versions(name, body)
        if action == "active":
            return handle_active(name, body)
        if action == "rollback":
            return handle_rollback(name, body)
        return handle_resolve(name, body)
    if len(segments) == 2:
        name = validate_name(unquote(segments[0]))
        vseg = unquote(segments[1])
        activate = False
        if vseg.endswith(":activate"):
            vseg = vseg[: -len(":activate")]
            activate = True
        version = parse_version_segment(vseg)
        body = parse_json_body(body_raw)
        if activate:
            return handle_activate(name, version, body)
        return handle_get_version(name, version, body)
    raise not_found("route not found", path=path)


def error_body(err):
    return {"error": {"code": err.code, "message": err.message,
                      "details": err.details}}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ConfigServer/1.0"

    def log_message(self, fmt, *args):  # quiet
        pass

    def _send(self, status, payload, close=False):
        data = (canonical_json(payload) + "\n").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        if close:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(data)

    def _handle(self):
        try:
            length_hdr = self.headers.get("Content-Length")
            body_raw = b""
            if length_hdr:
                try:
                    length = int(length_hdr)
                    if length < 0:
                        raise ValueError
                except ValueError:
                    raise invalid("invalid Content-Length header")
                if length > MAX_BODY_BYTES:
                    self._send(413, error_body(APIError(
                        413, "too_large", "request body exceeds 1 MiB",
                        {"max_bytes": MAX_BODY_BYTES})), close=True)
                    return
                body_raw = self.rfile.read(length)
            status, payload = route(self.command, self.path, body_raw)
            self._send(status, payload)
        except APIError as err:
            self._send(err.status, error_body(err))
        except Exception as exc:  # pragma: no cover
            traceback.print_exc()
            self._send(500, error_body(APIError(
                500, "internal", "internal server error",
                {"reason": str(exc)})))

    do_GET = _handle
    do_POST = _handle
    do_PUT = _handle
    do_DELETE = _handle
    do_PATCH = _handle


def main(argv=None):
    parser = argparse.ArgumentParser(description="Versioned config service")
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
