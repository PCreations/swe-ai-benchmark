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
        self.policies = {}  # (name, scope_key) -> policy dict
        self.proposals = {}  # proposal_id -> Proposal
        self.proposals_by_identity = {}  # (name, scope_key) -> [proposal_id, ...]
        self.next_proposal_id = 1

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
            return entry, version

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
        "status": version_status(entry, version),
    }


def version_status(entry, version):
    return "active" if entry.active == version.number else "draft"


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
                {"version": v.number, "active": entry.active == v.number,
                 "status": version_status(entry, v)}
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


# --------------------------------------------------------------------------
# Change-management workflow: policies, proposals, reviews, merges
# --------------------------------------------------------------------------

import re  # noqa: E402

MAX_PROPOSALS_PER_IDENTITY = 1000
MAX_REVIEWS_PER_PROPOSAL = 1000
MAX_TITLE_BYTES = 200
MAX_DESCRIPTION_BYTES = 8 * 1024
MAX_LABELS = 32
MAX_LABEL_BYTES = 32
MAX_ACTOR_BYTES = 128
LABEL_RE = re.compile(r"^[a-z0-9._-]+$")

DEFAULT_POLICY = {
    "required_approvals": 2,
    "allow_author_approval": False,
    "allowed_reviewers": None,
}

PROPOSAL_STATUSES = ("open", "approved", "rejected", "merged", "withdrawn", "superseded")
CLOSED_STATUSES = ("merged", "withdrawn", "superseded")


def policy_violation(message, **details):
    return ApiError(422, "policy_violation", message, details)


def approval_required(message, **details):
    return ApiError(409, "approval_required", message, details)


def stale_base(message, **details):
    return ApiError(409, "stale_base", message, details)


def utf8_len(s):
    return len(s.encode("utf-8"))


def validate_actor(value, field="actor"):
    if not isinstance(value, str) or value == "":
        raise invalid("%s must be a non-empty string" % field, field=field)
    if utf8_len(value) > MAX_ACTOR_BYTES:
        raise invalid("%s exceeds %d bytes" % (field, MAX_ACTOR_BYTES), field=field,
                      max_bytes=MAX_ACTOR_BYTES)
    return value


def parse_proposal_id(value, field="proposal_id"):
    if not is_int(value) or value < 1:
        raise invalid("%s must be a positive integer" % field, field=field)
    return value


# ---- policy -----------------------------------------------------------------

def get_policy(name, scope):
    p = STORE.policies.get((name, scope_key(scope)))
    if p is None:
        p = dict(DEFAULT_POLICY)
    return {
        "required_approvals": p["required_approvals"],
        "allow_author_approval": p["allow_author_approval"],
        "allowed_reviewers": list(p["allowed_reviewers"]) if p["allowed_reviewers"] is not None else None,
    }


def h_policy(name, body):
    scope = validate_scope(body.get("scope"))
    keys = ("required_approvals", "allow_author_approval", "allowed_reviewers")
    is_set = any(k in body for k in keys)
    with STORE.lock:
        current = get_policy(name, scope)
        if is_set:
            new = dict(current)
            if "required_approvals" in body:
                ra = body["required_approvals"]
                if isinstance(ra, float) and ra.is_integer():
                    ra = int(ra)
                if not is_int(ra) or not 1 <= ra <= 10:
                    raise policy_violation("required_approvals must be an integer in [1, 10]",
                                           field="required_approvals", value=ra)
                new["required_approvals"] = ra
            if "allow_author_approval" in body:
                aa = body["allow_author_approval"]
                if aa is None:
                    aa = False
                if not isinstance(aa, bool):
                    raise invalid("allow_author_approval must be a boolean",
                                  field="allow_author_approval")
                new["allow_author_approval"] = aa
            if "allowed_reviewers" in body:
                ar = body["allowed_reviewers"]
                if ar is not None:
                    if not isinstance(ar, list):
                        raise invalid("allowed_reviewers must be a list of strings or null",
                                      field="allowed_reviewers")
                    for i, a in enumerate(ar):
                        validate_actor(a, "allowed_reviewers[%d]" % i)
                    ar = sorted(set(ar))
                new["allowed_reviewers"] = ar
            STORE.policies[(name, scope_key(scope))] = new
            current = get_policy(name, scope)
        out = {"name": name, "scope": scope}
        out.update(current)
        return 200, out


# ---- diffs ------------------------------------------------------------------

_OP_RANK = {"remove": 0, "replace": 1, "add": 2}


def _same(a, b):
    return canonical_json(a) == canonical_json(b)


def _diff_into(old, new, path, out):
    for k in old:
        if k not in new:
            out.append(("remove", path + [k], old[k], None))
    for k in new:
        if k in old:
            ov, nv = old[k], new[k]
            if isinstance(ov, dict) and isinstance(nv, dict):
                _diff_into(ov, nv, path + [k], out)
            elif not _same(ov, nv):
                out.append(("replace", path + [k], ov, nv))
        else:
            out.append(("add", path + [k], None, new[k]))


def object_diff(old, new):
    """Return sorted list of (op, pointer, old_value, new_value)."""
    raw = []
    _diff_into(old or {}, new or {}, [], raw)
    items = [(op, json_pointer(p), ov, nv) for (op, p, ov, nv) in raw]
    items.sort(key=lambda it: (it[1], _OP_RANK[it[0]]))
    return items


def to_json_patch(items):
    patch = []
    for op, ptr, _ov, nv in items:
        entry = {"op": op, "path": ptr}
        if op != "remove":
            entry["value"] = _normalize_numbers(nv)
        patch.append(entry)
    return patch


def normalize_ref(ref):
    return {
        "name": ref["name"],
        "scope": dict(ref.get("scope") or {}),
        "version": ref.get("version"),
    }


def includes_diff(old, new):
    old = [normalize_ref(r) for r in (old or [])]
    new = [normalize_ref(r) for r in (new or [])]

    def key(r):
        return (r["name"], scope_key(r["scope"]))

    n, m = len(old), len(new)
    # LCS on (name, scope) identity.
    lcs = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            if key(old[i]) == key(new[j]):
                lcs[i][j] = lcs[i + 1][j + 1] + 1
            else:
                lcs[i][j] = max(lcs[i + 1][j], lcs[i][j + 1])
    changes = []
    i = j = 0
    while i < n and j < m:
        if key(old[i]) == key(new[j]):
            if old[i]["version"] != new[j]["version"]:
                changes.append({"op": "update", "index": j, "ref": new[j],
                                "from_version": old[i]["version"],
                                "to_version": new[j]["version"]})
            i += 1
            j += 1
        elif lcs[i + 1][j] >= lcs[i][j + 1]:
            changes.append({"op": "remove", "index": i, "ref": old[i]})
            i += 1
        else:
            changes.append({"op": "add", "index": j, "ref": new[j]})
            j += 1
    while i < n:
        changes.append({"op": "remove", "index": i, "ref": old[i]})
        i += 1
    while j < m:
        changes.append({"op": "add", "index": j, "ref": new[j]})
        j += 1
    rank = {"remove": 0, "update": 1, "add": 2}
    changes.sort(key=lambda c: (c["index"], rank[c["op"]]))
    return changes


def _cj(v):
    return canonical_json(v)


def human_lines(raw_items, inc_changes):
    deletes, replaces, sets = [], [], []
    for op, ptr, ov, nv in raw_items:
        if op == "remove":
            deletes.append((ptr, "DELETE %s" % ptr))
        elif op == "replace":
            replaces.append((ptr, "REPLACE %s: %s -> %s" % (ptr, _cj(ov), _cj(nv))))
        else:
            sets.append((ptr, "SET %s: %s" % (ptr, _cj(nv))))
    lines = []
    for group in (deletes, replaces, sets):
        group.sort()
        lines.extend(line for _p, line in group)
    for c in inc_changes:  # already sorted by index
        ref = c["ref"]
        ident = "%s@%s" % (ref["name"], _cj(ref["scope"]))
        if c["op"] == "add":
            lines.append("INCLUDE_ADD [%d] %s v=%s" % (c["index"], ident, _cj(ref["version"])))
        elif c["op"] == "remove":
            lines.append("INCLUDE_REMOVE [%d] %s v=%s" % (c["index"], ident, _cj(ref["version"])))
        else:
            lines.append("INCLUDE_UPDATE [%d] %s: %s -> %s" % (
                c["index"], ident, _cj(c["from_version"]), _cj(c["to_version"])))
    return lines


def compute_diffs(base_cfg, base_inc, base_resolved, draft_cfg, draft_inc, draft_resolved):
    raw_items = object_diff(base_cfg, draft_cfg)
    res_items = object_diff(base_resolved, draft_resolved)
    inc = includes_diff(base_inc, draft_inc)
    public_inc = []
    for c in inc:
        if c["op"] == "update":
            public_inc.append({"op": "update", "index": c["index"],
                               "from_version": c["from_version"], "to_version": c["to_version"]})
        else:
            public_inc.append({"op": c["op"], "index": c["index"], "ref": c["ref"]})
    return {
        "raw_json_patch": to_json_patch(raw_items),
        "resolved_json_patch": to_json_patch(res_items),
        "includes_changes": public_inc,
        "human": human_lines(raw_items, inc),
    }


# ---- proposals ----------------------------------------------------------------

class Proposal(object):
    def __init__(self, pid, name, scope, draft_version, base_version, fingerprint,
                 author, title, description, labels, quorum, diffs):
        self.id = pid
        self.name = name
        self.scope = scope
        self.draft_version = draft_version
        self.base_version = base_version
        self.fingerprint = fingerprint
        self.author = author
        self.title = title
        self.description = description
        self.labels = labels
        self.quorum = quorum
        self.diffs = diffs
        self.reviews = {}  # actor -> {"decision", "message"}
        self.status = "open"
        self.withdraw_reason = None
        self.merge_result = None

    def recompute(self):
        if self.status in CLOSED_STATUSES:
            return
        approvals, rejections = self.counts()
        if rejections > 0:
            self.status = "rejected"
        elif approvals >= self.quorum["required_approvals"]:
            self.status = "approved"
        else:
            self.status = "open"

    def counts(self):
        a = sum(1 for r in self.reviews.values() if r["decision"] == "approve")
        r = sum(1 for r in self.reviews.values() if r["decision"] == "reject")
        return a, r

    def doc(self):
        approvals, rejections = self.counts()
        return {
            "proposal_id": self.id,
            "name": self.name,
            "scope": self.scope,
            "draft_version": self.draft_version,
            "base_version": self.base_version,
            "author": self.author,
            "title": self.title,
            "description": self.description,
            "labels": list(self.labels),
            "status": self.status,
            "quorum": dict(self.quorum),
            "tally": {
                "approvals": approvals,
                "rejections": rejections,
                "by_actor": [
                    {"actor": a, "decision": r["decision"], "message": r["message"]}
                    for a, r in sorted(self.reviews.items())
                ],
            },
            "diffs": self.diffs,
            "withdraw_reason": self.withdraw_reason,
            "merged": self.merge_result,
        }


def _optional_text(body, field, max_bytes):
    v = body.get(field)
    if v is None:
        return None
    if not isinstance(v, str):
        raise invalid("%s must be a string" % field, field=field)
    if utf8_len(v) > max_bytes:
        raise invalid("%s exceeds %d bytes" % (field, max_bytes), field=field, max_bytes=max_bytes)
    return v


def _parse_labels(body):
    labels = body.get("labels")
    if labels is None:
        return []
    if not isinstance(labels, list):
        raise invalid("labels must be a list of strings", field="labels")
    if len(labels) > MAX_LABELS:
        raise invalid("too many labels", field="labels", max_items=MAX_LABELS)
    for i, lab in enumerate(labels):
        f = "labels[%d]" % i
        if not isinstance(lab, str) or not LABEL_RE.match(lab):
            raise invalid("labels must match [a-z0-9._-]+", field=f)
        if utf8_len(lab) > MAX_LABEL_BYTES:
            raise invalid("label exceeds %d bytes" % MAX_LABEL_BYTES, field=f)
    return sorted(set(labels))


def _resolve_version(entry, version):
    resolved, _ = STORE.resolve(entry.name, entry.scope, version.config, version.includes,
                                version.number)
    return resolved


def h_propose(name, number, body):
    scope = validate_scope(body.get("scope"))
    schema_ref = parse_schema_ref(body)
    author = validate_actor(body.get("author"), "author")
    title = _optional_text(body, "title", MAX_TITLE_BYTES)
    description = _optional_text(body, "description", MAX_DESCRIPTION_BYTES)
    labels = _parse_labels(body)
    base_given = "base_version" in body
    base_req = body.get("base_version")
    if base_req is not None and (not is_int(base_req) or base_req < 1):
        raise invalid("base_version must be a positive integer or null", field="base_version")
    with STORE.lock:
        entry = STORE.entry(name, scope)
        version = entry.get(number) if entry is not None else None
        if version is None:
            raise conflict("version does not exist for this config",
                           name=name, scope=scope, version=number)
        if entry.active == version.number:
            raise conflict("version is not a draft", name=name, scope=entry.scope,
                           version=number, status="active")
        if not base_given:
            base_req = entry.active
        if base_req != entry.active:
            raise stale_base("base_version does not match the current active version",
                             name=name, scope=entry.scope, base_version=base_req,
                             active_version=entry.active)
        ident = (name, scope_key(scope))
        ids = STORE.proposals_by_identity.setdefault(ident, [])
        if len(ids) >= MAX_PROPOSALS_PER_IDENTITY:
            raise conflict("maximum number of proposals reached", name=name, scope=entry.scope,
                           max_proposals=MAX_PROPOSALS_PER_IDENTITY)

        draft_resolved = _resolve_version(entry, version)
        effective = effective_schema(name, entry.scope, schema_ref)
        if effective is not None:
            validate_against(effective, version.config)
            validate_against(effective, draft_resolved)

        if entry.active is not None:
            base = entry.get(entry.active)
            base_cfg, base_inc = base.config, base.includes
            base_resolved = _resolve_version(entry, base)
        else:
            base_cfg, base_inc, base_resolved = {}, [], {}
        diffs = compute_diffs(base_cfg, base_inc, base_resolved,
                              version.config, version.includes, draft_resolved)

        pid = STORE.next_proposal_id
        STORE.next_proposal_id += 1
        prop = Proposal(pid, name, entry.scope, version.number, entry.active,
                        version.fingerprint, author, title, description, labels,
                        get_policy(name, entry.scope), diffs)
        for other_id in ids:
            other = STORE.proposals[other_id]
            if other.draft_version == version.number and other.status not in CLOSED_STATUSES:
                other.status = "superseded"
        ids.append(pid)
        STORE.proposals[pid] = prop
        return 201, prop.doc()


def h_list_proposals(name, body):
    scope = validate_scope(body.get("scope"))
    status = body.get("status")
    if status is None:
        status = "any"
    if status != "any" and status not in PROPOSAL_STATUSES:
        raise invalid("status must be one of %s or any" % ", ".join(PROPOSAL_STATUSES),
                      field="status")
    with STORE.lock:
        ids = STORE.proposals_by_identity.get((name, scope_key(scope)), [])
        props = [STORE.proposals[i] for i in sorted(ids)]
        if status != "any":
            props = [p for p in props if p.status == status]
        return 200, {"name": name, "scope": scope, "proposals": [p.doc() for p in props]}


def require_proposal(pid):
    prop = STORE.proposals.get(pid)
    if prop is None:
        raise not_found("proposal not found", proposal_id=pid)
    return prop


def h_proposal_get(pid, body):
    with STORE.lock:
        return 200, require_proposal(pid).doc()


def h_review(pid, body):
    actor = validate_actor(body.get("actor"))
    decision = body.get("decision")
    if decision not in ("approve", "reject"):
        raise invalid("decision must be 'approve' or 'reject'", field="decision")
    message = body.get("message")
    if message is not None and not isinstance(message, str):
        raise invalid("message must be a string", field="message")
    with STORE.lock:
        prop = require_proposal(pid)
        if prop.status in CLOSED_STATUSES:
            return 200, prop.doc()
        allowed = prop.quorum["allowed_reviewers"]
        if allowed is not None and actor not in allowed:
            raise policy_violation("actor is not an allowed reviewer", actor=actor,
                                   proposal_id=pid)
        if (decision == "approve" and actor == prop.author
                and not prop.quorum["allow_author_approval"]):
            raise policy_violation("author may not approve their own proposal", actor=actor,
                                   proposal_id=pid)
        if actor not in prop.reviews and len(prop.reviews) >= MAX_REVIEWS_PER_PROPOSAL:
            raise conflict("maximum number of reviews reached", proposal_id=pid,
                           max_reviews=MAX_REVIEWS_PER_PROPOSAL)
        prop.reviews[actor] = {"decision": decision, "message": message}
        prop.recompute()
        return 200, prop.doc()


def h_withdraw(pid, body):
    actor = validate_actor(body.get("actor"))
    reason = body.get("reason")
    if reason is not None and not isinstance(reason, str):
        raise invalid("reason must be a string", field="reason")
    with STORE.lock:
        prop = require_proposal(pid)
        if prop.status in CLOSED_STATUSES:
            return 200, prop.doc()
        if actor != prop.author:
            raise policy_violation("only the author may withdraw a proposal", actor=actor,
                                   proposal_id=pid)
        prop.status = "withdrawn"
        prop.withdraw_reason = reason
        return 200, prop.doc()


def merge_proposal(prop):
    """Merge an approved proposal. Caller holds the lock."""
    if prop.status == "merged":
        return prop.merge_result
    if prop.status != "approved":
        raise approval_required("proposal is not approved", proposal_id=prop.id,
                                status=prop.status)
    entry = STORE.entry(prop.name, prop.scope)
    if entry is None or entry.active != prop.base_version:
        raise stale_base("active version no longer matches the proposal base_version",
                         proposal_id=prop.id, base_version=prop.base_version,
                         active_version=entry.active if entry is not None else None)
    version = entry.get(prop.draft_version)
    if version is None or version.fingerprint != prop.fingerprint:
        raise ApiError(409, "not_mergeable", "draft version is missing or changed",
                       {"proposal_id": prop.id, "version": prop.draft_version})
    try:
        resolved = _resolve_version(entry, version)
        effective = effective_schema(prop.name, entry.scope, None)
        if effective is not None:
            validate_against(effective, resolved)
    except ApiError as err:
        details = dict(err.details)
        details["reason"] = err.code
        details["proposal_id"] = prop.id
        raise ApiError(409, "not_mergeable", err.message, details)
    previous = entry.active
    entry.active = version.number
    prop.status = "merged"
    prop.merge_result = {
        "proposal_id": prop.id,
        "name": entry.name,
        "scope": entry.scope,
        "activated_version": version.number,
        "previous_active": previous,
        "status": "merged",
    }
    for other_id in STORE.proposals_by_identity.get((prop.name, scope_key(prop.scope)), []):
        other = STORE.proposals[other_id]
        if other.id != prop.id and other.status not in CLOSED_STATUSES:
            other.status = "superseded"
    return prop.merge_result


def h_merge(pid, body):
    with STORE.lock:
        prop = require_proposal(pid)
        if prop.status in ("withdrawn", "superseded"):
            return 200, prop.doc()
        return 200, merge_proposal(prop)


def _proposal_for_target(name, scope, number, body):
    if body.get("proposal_id") is None:
        raise approval_required("an approved proposal is required", name=name, scope=scope,
                                version=number)
    pid = body["proposal_id"]
    if not is_int(pid) or pid < 1:
        raise invalid("proposal_id must be a positive integer", field="proposal_id")
    prop = STORE.proposals.get(pid)
    if (prop is None or prop.name != name or scope_key(prop.scope) != scope_key(scope)
            or prop.draft_version != number):
        raise approval_required("no matching approved proposal for this version",
                                name=name, scope=scope, version=number, proposal_id=pid)
    if prop.status == "merged":
        return prop
    if prop.status != "approved":
        raise approval_required("proposal is not approved", proposal_id=pid,
                                status=prop.status)
    return prop


def h_activate(name, number, body):
    scope = validate_scope(body.get("scope"))
    with STORE.lock:
        prop = _proposal_for_target(name, scope, number, body)
        return 200, merge_proposal(prop)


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
        prop = _proposal_for_target(name, scope, to_version, body)
        return 200, merge_proposal(prop)


def route_proposals(path, body_fn):
    rest = path[len("/v1/proposals/"):]
    seg, sep, action = rest.partition(":")
    handlers = {"get": h_proposal_get, "review": h_review, "merge": h_merge,
                "withdraw": h_withdraw}
    if not sep or "/" in seg or action not in handlers:
        raise not_found("route not found", path=path)
    seg = unquote(seg)
    if not seg or not seg.isdigit() or not seg.isascii() or int(seg) < 1:
        raise invalid("proposal_id must be a positive integer", field="proposal_id", value=seg)
    return handlers[action](int(seg), body_fn())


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

    if path.startswith("/v1/proposals/"):
        if method != "POST":
            raise ApiError(405, "method_not_allowed", "method not allowed")
        return route_proposals(path, body_fn)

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
        if tail.startswith("versions/"):
            tail = tail[len("versions/"):]
            if not tail.endswith(":activate"):
                raise not_found("route not found", path=path)
        if "/" in tail:
            raise not_found("route not found", path=path)
        if tail == "schema":
            return h_get_binding(name, body_fn())
        if tail == "proposals:list":
            return h_list_proposals(name, body_fn())
        seg, sep, action = tail.partition(":")
        if sep and action not in ("activate", "propose"):
            raise not_found("route not found", path=path)
        number = parse_version_segment(unquote(seg))
        body = body_fn()
        if action == "activate":
            return h_activate(name, number, body)
        if action == "propose":
            return h_propose(name, number, body)
        return h_get_version(name, number, body)

    base, sep, action = rest.rpartition(":")
    actions = {
        "versions": h_versions,
        "active": h_active,
        "rollback": h_rollback,
        "resolve": h_resolve,
        "validate": h_validate,
        "bind": h_bind,
        "policy": h_policy,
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
