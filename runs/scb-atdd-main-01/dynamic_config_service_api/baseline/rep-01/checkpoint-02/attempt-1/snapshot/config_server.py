#!/usr/bin/env python3
"""Versioned JSON configuration service.

Stores JSON configuration objects identified by (name, scope) with immutable,
monotonically numbered versions, activation/rollback, and include-based
inheritance resolved by deterministic deep merge.

Also provides a versioned JSON Schema registry, schema bindings, validation
at create/resolve time and raw (JSON/YAML/TOML) config ingestion.
"""

import argparse
import json
import math
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

import raw_formats
import schema_support

MAX_BODY_BYTES = 1024 * 1024
MAX_INCLUDE_CHAIN = 64
MAX_VERSIONS = 10000
MAX_RAW_BYTES = 1024 * 1024
MAX_SCHEMA_VERSIONS = 1000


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
        self.schemas = {}   # schema_name -> [schema, ...] (index i = version i+1)
        self.bindings = {}  # (name, scope_key) -> (scope, (schema_name, version))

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
        schema_ref = parse_schema_ref(body)
        body = ingest_raw_config(body)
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

            config = _normalize_numbers(config)
            effective = effective_schema(name, scope, schema_ref)
            if effective is not None:
                validate_against(effective, config)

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
    schema_ref = parse_schema_ref(body)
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
        effective = effective_schema(name, entry_scope, schema_ref)
        validated = None
        if effective is not None:
            validate_against(effective, resolved)
            validated = {"name": effective[0], "version": effective[1]}
        return 200, {
            "name": name,
            "scope": entry_scope,
            "version_used": number,
            "resolved_config": resolved,
            "resolution_graph": graph,
            "validated_against": validated,
        }


def h_validate(name, body):
    scope = validate_scope(body.get("scope"))
    schema_ref = parse_schema_ref(body)
    version_req = body.get("version")
    if version_req is not None and (not is_int(version_req) or version_req < 1):
        raise invalid("version must be a positive integer", field="version")
    mode = body.get("mode")
    if mode is None:
        mode = "resolved"
    if mode not in ("stored", "resolved"):
        raise invalid("mode must be 'stored' or 'resolved'", field="mode")
    with STORE.lock:
        entry = STORE.require_entry(name, scope)
        if version_req is not None:
            v = entry.get(version_req)
            if v is None:
                raise not_found("version not found", name=name, scope=scope, version=version_req)
        else:
            if entry.active is None:
                raise not_found("no active version", name=name, scope=scope)
            v = entry.get(entry.active)
        effective = effective_schema(name, entry.scope, schema_ref)
        if effective is None:
            raise ApiError(404, "schema_not_bound", "no schema bound to this config",
                           {"name": name, "scope": entry.scope})
        if mode == "stored":
            target = v.config
        else:
            target, _ = STORE.resolve(name, entry.scope, v.config, v.includes, v.number)
        validate_against(effective, target)
        return 200, {
            "name": name,
            "scope": entry.scope,
            "version_used": v.number,
            "mode": mode,
            "valid": True,
            "validated_against": {"name": effective[0], "version": effective[1]},
        }


def h_bind(name, body):
    scope = validate_scope(body.get("scope"))
    if body.get("schema_ref") is None:
        raise invalid("schema_ref is required", field="schema_ref")
    ref = parse_schema_ref(body)
    with STORE.lock:
        lookup_schema(ref[0], ref[1])
        STORE.bindings[(name, scope_key(scope))] = (scope, ref)
        return 200, {
            "name": name,
            "scope": scope,
            "schema_ref": {"name": ref[0], "version": ref[1]},
            "active": True,
        }


def h_get_binding(name, body):
    scope = validate_scope(body.get("scope"))
    with STORE.lock:
        b = STORE.bindings.get((name, scope_key(scope)))
        if b is None:
            raise not_found("no schema bound to this config", name=name, scope=scope)
        return 200, {
            "name": name,
            "scope": b[0],
            "schema_ref": {"name": b[1][0], "version": b[1][1]},
        }


# ---- schema registry handlers ----------------------------------------------

def h_schema_create(schema_name, body):
    has_schema = "schema" in body and body["schema"] is not None
    has_raw = "raw_schema" in body and body["raw_schema"] is not None
    if has_schema and has_raw:
        raise invalid("provide either schema or raw_schema, not both", field="schema")
    if not has_schema and not has_raw:
        raise invalid("schema or raw_schema is required", field="schema")
    if has_raw:
        raw = body["raw_schema"]
        if not isinstance(raw, str):
            raise invalid("raw_schema must be a string", field="raw_schema")
        fmt = body.get("raw_format")
        if not isinstance(fmt, str) or fmt.strip().lower() not in ("json", "yaml", "yml"):
            raise ApiError(415, "unsupported_format", "unsupported raw_format for schema",
                           {"raw_format": fmt, "supported": ["json", "yaml"]})
        fmt = fmt.strip().lower()
        if len(raw.encode("utf-8")) > MAX_RAW_BYTES:
            raise ApiError(413, "too_large", "raw schema exceeds 1 MiB", {"max_bytes": MAX_RAW_BYTES})
        try:
            schema = raw_formats.PARSERS["yaml" if fmt == "yml" else fmt](raw)
        except raw_formats.RawParseError as exc:
            d = {"reason": exc.reason, "format": fmt}
            d.update(exc.extra)
            raise ApiError(422, "schema_invalid", exc.message, d)
    else:
        schema = body["schema"]
    schema = _normalize_numbers(schema)
    try:
        schema_support.check_schema(schema)
    except schema_support.SchemaProblem as exc:
        raise ApiError(422, "schema_invalid", exc.message, exc.details)
    with STORE.lock:
        versions = STORE.schemas.setdefault(schema_name, [])
        if len(versions) >= MAX_SCHEMA_VERSIONS:
            raise conflict("maximum number of schema versions reached",
                           name=schema_name, max_versions=MAX_SCHEMA_VERSIONS)
        versions.append(schema)
        return 201, {"name": schema_name, "version": len(versions)}


def h_schema_versions(schema_name, body):
    with STORE.lock:
        versions = STORE.schemas.get(schema_name)
        if not versions:
            raise not_found("schema not found", name=schema_name)
        return 200, {
            "name": schema_name,
            "versions": [{"version": i + 1} for i in range(len(versions))],
        }


def h_schema_get(schema_name, number, body):
    with STORE.lock:
        versions = STORE.schemas.get(schema_name)
        if not versions:
            raise not_found("schema not found", name=schema_name)
        if not 1 <= number <= len(versions):
            raise not_found("schema version not found", name=schema_name, version=number)
        return 200, {"name": schema_name, "version": number, "schema": versions[number - 1]}


# ---- schema helpers ---------------------------------------------------------

def parse_schema_ref(body):
    ref = body.get("schema_ref")
    if ref is None:
        return None
    if not isinstance(ref, dict):
        raise invalid("schema_ref must be an object", field="schema_ref")
    sname = ref.get("name")
    if not isinstance(sname, str) or not sname:
        raise invalid("schema_ref.name must be a non-empty string", field="schema_ref.name")
    sver = ref.get("version")
    if not is_int(sver) or sver < 1:
        raise invalid("schema_ref.version must be a positive integer", field="schema_ref.version")
    return (sname, sver)


def lookup_schema(sname, sver):
    versions = STORE.schemas.get(sname)
    if not versions:
        raise not_found("schema not found", name=sname)
    if not 1 <= sver <= len(versions):
        raise conflict("schema version does not exist", name=sname, version=sver)
    return versions[sver - 1]


def effective_schema(name, scope, schema_ref):
    """Return (schema_name, version, schema) or None."""
    with STORE.lock:
        if schema_ref is None:
            b = STORE.bindings.get((name, scope_key(scope)))
            if b is None:
                return None
            schema_ref = b[1]
        return (schema_ref[0], schema_ref[1], lookup_schema(*schema_ref))


def validate_against(effective, instance):
    details = schema_support.validate(effective[2], instance)
    if details is not None:
        details["schema_ref"] = {"name": effective[0], "version": effective[1]}
        raise ApiError(422, "validation_failed", "Config does not conform to schema", details)


def ingest_raw_config(body):
    """If the body carries raw_config, parse it into body['config']."""
    if "raw_config" not in body or body["raw_config"] is None:
        return body
    if "config" in body and body["config"] is not None:
        raise invalid("provide either config or raw_config, not both", field="raw_config")
    raw = body["raw_config"]
    if not isinstance(raw, str):
        raise invalid("raw_config must be a string", field="raw_config")
    fmt = body.get("raw_format")
    if not isinstance(fmt, str) or fmt.strip().lower() not in ("json", "yaml", "yml", "toml"):
        raise ApiError(415, "unsupported_format", "unsupported raw_format",
                       {"raw_format": fmt, "supported": ["json", "toml", "yaml"]})
    fmt = fmt.strip().lower()
    if fmt == "yml":
        fmt = "yaml"
    if len(raw.encode("utf-8")) > MAX_RAW_BYTES:
        raise ApiError(413, "too_large", "raw config exceeds 1 MiB", {"max_bytes": MAX_RAW_BYTES})
    try:
        parsed = raw_formats.PARSERS[fmt](raw)
    except raw_formats.RawParseError as exc:
        d = {"reason": exc.reason, "format": fmt}
        d.update(exc.extra)
        raise unprocessable(exc.message, **d)
    if not isinstance(parsed, dict):
        raise unprocessable("parsed config must be a JSON object", reason="not_an_object",
                            format=fmt, actual=json_type(parsed))
    out = dict(body)
    out["config"] = _normalize_numbers(parsed)
    return out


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

    sprefix = "/v1/schemas/"
    if path.startswith(sprefix):
        if method != "POST":
            raise ApiError(405, "method_not_allowed", "method not allowed")
        parts = path[len(sprefix):].split("/")
        sname = unquote(parts[0])
        if not sname:
            raise invalid("schema name must be a non-empty string", field="name")
        if len(parts) == 1:
            return h_schema_create(sname, body_fn())
        if len(parts) == 2:
            seg = unquote(parts[1])
            if seg == "versions":
                return h_schema_versions(sname, body_fn())
            number = parse_version_segment(seg)
            return h_schema_get(sname, number, body_fn())
        raise not_found("route not found", path=path)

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
        if tail == "schema":
            return h_get_binding(name, body_fn())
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
        "validate": h_validate,
        "bind": h_bind,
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
