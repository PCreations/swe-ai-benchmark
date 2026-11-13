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

import cfg_schema
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

MAX_BODY = 1024 * 1024
MAX_DEPTH = 64
MAX_VERSIONS = 10_000
MAX_SCHEMA_VERSIONS = 1000
MAX_RAW = 1024 * 1024
ACTIONS = ("versions", "active", "rollback", "resolve", "bind", "validate", "policy")


# --------------------------------------------------------------------------- errors


class ApiError(Exception):
    STATUS = {
        "invalid_input": 400,
        "not_found": 404,
        "conflict": 409,
        "cycle_detected": 409,
        "too_large": 413,
        "unsupported_format": 415,
        "schema_invalid": 422,
        "validation_failed": 422,
        "schema_not_bound": 404,
        "unprocessable": 422,
        "rate_limited": 429,
        "approval_required": 409,
        "stale_base": 409,
        "not_mergeable": 409,
        "policy_violation": 422,
        "policy_invalid": 422,
        "policy_not_found": 404,
        "policy_conflict": 409,
        "evaluation_timeout": 408,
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

    def get(self, number):
        if is_int(number) and 1 <= number <= len(self.versions):
            return self.versions[number - 1]
        return None


class Store:
    def __init__(self):
        self.lock = threading.RLock()
        self.pairs = {}
        self.schemas = {}  # schema name -> list of (document, cfg_schema.Schema)
        self.bindings = {}  # (name, scope_key) -> (schema_name, schema_version)
        self.policies = {}  # (name, scope_key) -> policy dict
        self.proposals = []  # index i -> proposal with id i+1
        self.identity_proposals = {}  # (name, scope_key) -> [proposal ids]
        self.policy_bundles = {}  # bundle name -> [bundle version dicts]
        self.policy_bindings = []  # binding dicts (in creation order)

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


# --------------------------------------------------------------------------- schemas / raw input


def parse_raw(body, text_field, allowed_formats, kind):
    """Parse body[text_field] according to body["raw_format"] into a JSON value."""
    text = body[text_field]
    if not isinstance(text, str):
        raise invalid(f"{text_field} must be a string", field=text_field)
    fmt = body.get("raw_format")
    if fmt is None:
        raise invalid("raw_format is required", field="raw_format")
    if not isinstance(fmt, str) or fmt.lower() not in allowed_formats:
        raise ApiError(
            "unsupported_format",
            f"unsupported raw_format; expected one of {', '.join(allowed_formats)}",
            {"field": "raw_format", "format": fmt, "supported": list(allowed_formats)},
        )
    if len(text.encode("utf-8")) > MAX_RAW:
        raise ApiError("too_large", f"{text_field} exceeds 1 MiB", {"field": text_field, "max_bytes": MAX_RAW})
    try:
        value = cfg_schema.PARSERS[fmt.lower()](text)
    except cfg_schema.FormatError as e:
        error_code = "schema_invalid" if kind == "schema" else "unprocessable"
        raise ApiError(error_code, e.message, {"field": text_field, "format": fmt.lower(), **e.details})
    return _normalize_numbers(value)


def parse_schema_ref(body, required=False):
    if "schema_ref" not in body or body["schema_ref"] is None:
        if required:
            raise invalid("schema_ref is required", field="schema_ref")
        return None
    ref = body["schema_ref"]
    if not isinstance(ref, dict):
        raise invalid("schema_ref must be an object", field="schema_ref")
    unknown = set(ref) - {"name", "version"}
    if unknown:
        raise invalid("unknown fields in schema_ref", field="schema_ref", fields=sorted(unknown))
    sname = ref.get("name")
    if not isinstance(sname, str) or not sname:
        raise invalid("schema_ref.name must be a non-empty string", field="schema_ref.name")
    validate_version_value(ref.get("version"), "schema_ref.version")
    return (sname, ref["version"])


def lookup_schema(ref):
    """Return the compiled Schema for (name, version); 404 / 409 if missing."""
    sname, sver = ref
    versions = STORE.schemas.get(sname)
    if not versions:
        raise ApiError("not_found", "schema not found", {"schema_name": sname})
    if not 1 <= sver <= len(versions):
        raise ApiError(
            "conflict",
            "schema version does not exist",
            {"schema_name": sname, "schema_version": sver, "latest_version": len(versions)},
        )
    return versions[sver - 1][1]


def effective_schema(name, scope, override):
    ref = override if override is not None else STORE.bindings.get((name, scope_key(scope)))
    if ref is None:
        return None, None
    return ref, lookup_schema(ref)


def ref_json(ref):
    return None if ref is None else {"name": ref[0], "version": ref[1]}


def check_valid(schema, instance):
    err = schema.first_error(instance)
    if err is not None:
        raise ApiError("validation_failed", "Config does not conform to schema", err)


def handle_schema_create(sname, body):
    has_schema = "schema" in body
    has_raw = "raw_schema" in body
    if has_schema == has_raw:
        raise invalid("exactly one of schema or raw_schema is required", field="schema")
    if has_raw:
        document = parse_raw(body, "raw_schema", ("json", "yaml"), "schema")
    else:
        document = body["schema"]
    try:
        compiled = cfg_schema.Schema(document)
    except cfg_schema.SchemaError as e:
        raise ApiError("schema_invalid", e.message, e.details)
    except RecursionError:
        raise ApiError("schema_invalid", "schema nesting too deep", {"reason": "too_deep"})
    with STORE.lock:
        versions = STORE.schemas.setdefault(sname, [])
        if len(versions) >= MAX_SCHEMA_VERSIONS:
            raise ApiError(
                "conflict", "maximum number of schema versions reached", {"max": MAX_SCHEMA_VERSIONS}
            )
        versions.append((document, compiled))
        return 201, {"name": sname, "version": len(versions)}


def handle_schema_versions(sname, body):
    with STORE.lock:
        versions = STORE.schemas.get(sname)
        if not versions:
            raise ApiError("not_found", "schema not found", {"schema_name": sname})
        return 200, {"name": sname, "versions": [{"version": i + 1} for i in range(len(versions))]}


def handle_schema_get(sname, number, body):
    with STORE.lock:
        versions = STORE.schemas.get(sname)
        if not versions:
            raise ApiError("not_found", "schema not found", {"schema_name": sname})
        if number > len(versions):
            raise ApiError("not_found", "schema version not found", {"schema_name": sname, "version": number})
        return 200, {"name": sname, "version": number, "schema": versions[number - 1][0]}


def handle_bind(name, body):
    scope = get_scope(body)
    ref = parse_schema_ref(body, required=True)
    with STORE.lock:
        lookup_schema(ref)
        STORE.bindings[(name, scope_key(scope))] = ref
        return 200, {"name": name, "scope": scope, "schema_ref": ref_json(ref), "active": True}


def handle_read_binding(name, body):
    scope = get_scope(body)
    with STORE.lock:
        ref = STORE.bindings.get((name, scope_key(scope)))
        if ref is None:
            raise ApiError("not_found", "no schema bound to this config", {"name": name, "scope": scope})
        return 200, {"name": name, "scope": scope, "schema_ref": ref_json(ref)}


def handle_validate(name, body):
    scope = get_scope(body)
    version = body.get("version")
    if version is not None:
        validate_version_value(version, "version")
    mode = body.get("mode", "resolved")
    if mode not in ("stored", "resolved"):
        raise invalid('mode must be "stored" or "resolved"', field="mode")
    override = parse_schema_ref(body)
    with STORE.lock:
        p = STORE.require_pair(name, scope)
        number = p.active if version is None else version
        ver = p.get(number)
        if ver is None:
            raise ApiError("not_found", "version not found", {"name": name, "scope": scope, "version": number})
        ref, schema = effective_schema(name, scope, override)
        if schema is None:
            raise ApiError("schema_not_bound", "no schema bound to this config", {"name": name, "scope": scope})
        if mode == "stored":
            target = ver.config
        else:
            target = Resolver(STORE).resolve_node(name, scope, ver.number, ver.config, ver.includes)
        check_valid(schema, target)
        return 200, {
            "name": name,
            "scope": scope,
            "version_used": ver.number,
            "mode": mode,
            "valid": True,
            "validated_against": ref_json(ref),
        }


# --------------------------------------------------------------------------- handlers


def handle_create(name, body, raw):
    scope = get_scope(body)
    inherits = body.get("inherits_active", False)
    if not isinstance(inherits, bool):
        raise invalid("inherits_active must be a boolean", field="inherits_active")
    has_config = "config" in body
    has_raw = "raw_config" in body
    has_includes = "includes" in body and body["includes"] is not None
    if has_config and has_raw:
        raise invalid("config and raw_config are mutually exclusive", field="raw_config")
    if has_config and not isinstance(body["config"], dict):
        raise invalid("config must be a JSON object", field="config")
    if has_includes:
        validate_includes(body["includes"])
    override = parse_schema_ref(body)
    if has_raw:
        parsed = parse_raw(body, "raw_config", ("json", "yaml", "toml"), "config")
        if not isinstance(parsed, dict):
            raise ApiError(
                "unprocessable",
                "parsed config must be a JSON object",
                {"field": "raw_config", "reason": "root_not_object", "actual": cfg_schema.type_name(parsed)},
            )
        has_config = True

    with STORE.lock:
        p = STORE.pair(name, scope)
        active = p.get(p.active) if p is not None and p.active else None
        if has_raw:
            config = parsed
        elif has_config:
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

        _, schema = effective_schema(name, scope, override)
        if schema is not None:
            check_valid(schema, config)

        if p is None:
            p = Pair(name, scope)
            STORE.pairs[(name, scope_key(scope))] = p
        if len(p.versions) >= MAX_VERSIONS:
            raise ApiError("conflict", "maximum number of versions reached", {"max": MAX_VERSIONS})
        number = len(p.versions) + 1
        # Deep-copy via JSON round trip to guarantee immutability.
        p.versions.append(Version(number, json.loads(json.dumps(config)), json.loads(json.dumps(includes))))
        return 201, {"name": name, "scope": scope, "version": number, "status": "draft", "active": False}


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
        if p.active is None:
            raise ApiError("not_found", "config has no active version", {"name": name, "scope": scope})
        return 200, raw_view(p, p.get(p.active))


# --------------------------------------------------------------------------- workflow: limits

MAX_PROPOSALS = 1000
MAX_REVIEWS = 1000
MAX_TITLE = 200
MAX_DESCRIPTION = 8 * 1024
MAX_LABELS = 32
MAX_LABEL = 32
MAX_ACTOR = 128
LABEL_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789._-")
DEFAULT_POLICY = {"required_approvals": 2, "allow_author_approval": False, "allowed_reviewers": None}
CLOSED = ("merged", "withdrawn", "superseded")
STATUSES = ("open", "approved", "rejected", "merged", "withdrawn", "superseded")


def policy_violation(message, **details):
    return ApiError("policy_violation", message, details)


def validate_actor(value, field):
    if not isinstance(value, str) or not value:
        raise invalid(f"{field} must be a non-empty string", field=field)
    if len(value.encode("utf-8")) > MAX_ACTOR:
        raise invalid(f"{field} exceeds {MAX_ACTOR} bytes", field=field, max_bytes=MAX_ACTOR)
    return value


def copy_json(value):
    return json.loads(json.dumps(value))


# --------------------------------------------------------------------------- workflow: diffs


def json_patch(old, new, path=None):
    """RFC 6902 operations transforming `old` into `new` (objects recursed)."""
    path = path or []
    ops = []
    if isinstance(old, dict) and isinstance(new, dict):
        for k in old:
            if k not in new:
                ops.append({"op": "remove", "path": json_pointer(path + [k])})
        for k, nv in new.items():
            if k not in old:
                ops.append({"op": "add", "path": json_pointer(path + [k]), "value": nv})
            else:
                ops.extend(json_patch(old[k], nv, path + [k]))
        return ops
    if canonical_dumps(old) != canonical_dumps(new):
        ops.append({"op": "replace", "path": json_pointer(path), "value": new})
    return ops


_OP_ORDER = {"remove": 0, "replace": 1, "add": 2}


def sort_patch(ops):
    return sorted(ops, key=lambda o: (o["path"], _OP_ORDER[o["op"]]))


def norm_ref(ref):
    return {"name": ref["name"], "scope": dict(ref.get("scope") or {}), "version": ref.get("version")}


def includes_changes(old, new):
    old = [norm_ref(r) for r in old]
    new = [norm_ref(r) for r in new]
    out = []
    for i in range(max(len(old), len(new))):
        o = old[i] if i < len(old) else None
        n = new[i] if i < len(new) else None
        if o is not None and n is not None:
            if o["name"] == n["name"] and scope_key(o["scope"]) == scope_key(n["scope"]):
                if o["version"] != n["version"]:
                    out.append({"op": "update", "index": i, "from_version": o["version"], "to_version": n["version"]})
                continue
            out.append({"op": "remove", "index": i, "ref": o})
            out.append({"op": "add", "index": i, "ref": n})
        elif o is not None:
            out.append({"op": "remove", "index": i, "ref": o})
        else:
            out.append({"op": "add", "index": i, "ref": n})
    return out


def cj(value):
    return canonical_dumps(value).decode("utf-8").rstrip("\n")


def human_lines(patch, inc_changes):
    cat = {"remove": 0, "replace": 1, "add": 2}
    path_lines = []
    for op in patch:
        if op["op"] == "remove":
            text = f"DELETE {op['path']}"
        elif op["op"] == "replace":
            text = f"REPLACE {op['path']}: {cj(op['old'])} -> {cj(op['value'])}"
        else:
            text = f"SET {op['path']}: {cj(op['value'])}"
        path_lines.append((cat[op["op"]], op["path"], text))
    path_lines.sort(key=lambda t: (t[0], t[1]))
    inc_order = {"remove": 0, "update": 1, "add": 2}
    inc_lines = []
    for ch in inc_changes:
        i = ch["index"]
        if ch["op"] == "update":
            text = f"INCLUDE_UPDATE [{i}] {ch['_label']}: {cj(ch['from_version'])} -> {cj(ch['to_version'])}"
        else:
            ref = ch["ref"]
            kind = "INCLUDE_ADD" if ch["op"] == "add" else "INCLUDE_REMOVE"
            text = f"{kind} [{i}] {ref['name']}@{cj(ref['scope'])} v={cj(ref['version'])}"
        inc_lines.append((i, inc_order[ch["op"]], text))
    inc_lines.sort(key=lambda t: (t[0], t[1]))
    return [t[2] for t in path_lines] + [t[2] for t in inc_lines]


def with_old_values(ops, old):
    """Annotate replace ops with the previous value (for human output)."""
    out = []
    for op in ops:
        op = dict(op)
        if op["op"] == "replace":
            cur = old
            for part in _split_pointer(op["path"]):
                cur = cur[part]
            op["old"] = cur
        out.append(op)
    return out


def _split_pointer(ptr):
    if not ptr:
        return []
    return [p.replace("~1", "/").replace("~0", "~") for p in ptr[1:].split("/")]


def compute_diffs(base_ver, base_resolved, draft_ver, draft_resolved):
    base_config = base_ver.config if base_ver is not None else {}
    base_includes = base_ver.includes if base_ver is not None else []
    raw_patch = sort_patch(json_patch(base_config, draft_ver.config))
    res_patch = sort_patch(json_patch(base_resolved, draft_resolved))
    inc = includes_changes(base_includes, draft_ver.includes)
    labelled = []
    new_refs = [norm_ref(r) for r in draft_ver.includes]
    for ch in inc:
        ch2 = dict(ch)
        if ch["op"] == "update":
            ref = new_refs[ch["index"]]
            ch2["_label"] = f"{ref['name']}@{cj(ref['scope'])}"
        labelled.append(ch2)
    human = human_lines(with_old_values(res_patch, base_resolved), labelled)
    return {
        "raw_json_patch": _normalize_numbers(raw_patch),
        "resolved_json_patch": _normalize_numbers(res_patch),
        "includes_changes": _normalize_numbers(inc),
        "human": human,
    }


# --------------------------------------------------------------------------- workflow: policy


def get_policy(name, scope):
    return dict(STORE.policies.get((name, scope_key(scope)), DEFAULT_POLICY))


def policy_view(name, scope, pol):
    return {"name": name, "scope": scope, **pol}


def handle_policy(name, body):
    scope = get_scope(body)
    fields = ("required_approvals", "allow_author_approval", "allowed_reviewers")
    with STORE.lock:
        pol = get_policy(name, scope)
        if not any(f in body for f in fields):
            return 200, policy_view(name, scope, pol)
        if "required_approvals" in body:
            ra = body["required_approvals"]
            if not is_int(ra) or not 1 <= ra <= 10:
                raise policy_violation(
                    "required_approvals must be an integer in [1, 10]", field="required_approvals", min=1, max=10
                )
            pol["required_approvals"] = ra
        if "allow_author_approval" in body:
            aa = body["allow_author_approval"]
            if not isinstance(aa, bool):
                raise invalid("allow_author_approval must be a boolean", field="allow_author_approval")
            pol["allow_author_approval"] = aa
        if "allowed_reviewers" in body:
            ar = body["allowed_reviewers"]
            if ar is not None:
                if not isinstance(ar, list):
                    raise invalid("allowed_reviewers must be a list of strings or null", field="allowed_reviewers")
                for i, a in enumerate(ar):
                    validate_actor(a, f"allowed_reviewers[{i}]")
                ar = sorted(set(ar))
            pol["allowed_reviewers"] = ar
        STORE.policies[(name, scope_key(scope))] = pol
        return 200, policy_view(name, scope, pol)


# --------------------------------------------------------------------------- workflow: proposals


def tally(prop):
    by_actor = [prop["reviews"][a] for a in sorted(prop["reviews"])]
    approvals = sum(1 for r in by_actor if r["decision"] == "approve")
    rejections = sum(1 for r in by_actor if r["decision"] == "reject")
    return {"approvals": approvals, "rejections": rejections, "by_actor": by_actor}


def recompute_status(prop):
    if prop["status"] in CLOSED:
        return
    t = tally(prop)
    if t["rejections"] > 0:
        prop["status"] = "rejected"
    elif t["approvals"] >= prop["quorum"]["required_approvals"]:
        prop["status"] = "approved"
    else:
        prop["status"] = "open"


def proposal_view(prop):
    out = {k: v for k, v in prop.items() if k not in ("reviews", "merge_result", "schema_override")}
    out["tally"] = tally(prop)
    return copy_json(out)


def require_proposal(pid):
    if not is_int(pid) or not 1 <= pid <= len(STORE.proposals):
        raise ApiError("not_found", "proposal not found", {"proposal_id": pid})
    return STORE.proposals[pid - 1]


def _opt_text(body, field, limit):
    v = body.get(field)
    if v is None:
        return None
    if not isinstance(v, str):
        raise invalid(f"{field} must be a string", field=field)
    if len(v.encode("utf-8")) > limit:
        raise invalid(f"{field} exceeds {limit} bytes", field=field, max_bytes=limit)
    return v


def _labels(body):
    v = body.get("labels")
    if v is None:
        return []
    if not isinstance(v, list):
        raise invalid("labels must be a list of strings", field="labels")
    if len(v) > MAX_LABELS:
        raise invalid(f"at most {MAX_LABELS} labels are allowed", field="labels", max_items=MAX_LABELS)
    for i, label in enumerate(v):
        field = f"labels[{i}]"
        if not isinstance(label, str) or not label:
            raise invalid("label must be a non-empty string", field=field)
        if len(label.encode("utf-8")) > MAX_LABEL:
            raise invalid(f"label exceeds {MAX_LABEL} bytes", field=field, max_bytes=MAX_LABEL)
        if not set(label) <= LABEL_CHARS:
            raise invalid("label must match [a-z0-9._-]+", field=field)
    return sorted(set(v))


def resolve_version(name, scope, ver):
    return Resolver(STORE).resolve_node(name, scope, ver.number, ver.config, ver.includes)


def handle_propose(name, number, body):
    scope = get_scope(body)
    author = validate_actor(body.get("author"), "author")
    title = _opt_text(body, "title", MAX_TITLE)
    description = _opt_text(body, "description", MAX_DESCRIPTION)
    labels = _labels(body)
    base_version = body.get("base_version")
    if base_version is not None:
        validate_version_value(base_version, "base_version")
    override = parse_schema_ref(body)
    with STORE.lock:
        p = STORE.require_pair(name, scope)
        ver = p.get(number)
        if ver is None:
            raise ApiError(
                "conflict", "version does not exist for this config", {"name": name, "scope": scope, "version": number}
            )
        if p.active == number:
            raise ApiError(
                "conflict", "version is not a draft", {"name": name, "scope": scope, "version": number}
            )
        if base_version != p.active:
            raise ApiError(
                "stale_base",
                "base_version does not match the current active version",
                {"base_version": base_version, "active_version": p.active},
            )
        key = (name, scope_key(scope))
        ids = STORE.identity_proposals.setdefault(key, [])
        if len(ids) >= MAX_PROPOSALS:
            raise ApiError("conflict", "maximum number of proposals reached", {"max": MAX_PROPOSALS})
        _, schema = effective_schema(name, scope, override)
        if schema is not None:
            check_valid(schema, ver.config)
        draft_resolved = resolve_version(name, scope, ver)
        if schema is not None:
            check_valid(schema, draft_resolved)
        summary = policies.run_policies(name, scope, ver, draft_resolved)
        if summary["tally"]["errors"] > 0:
            raise ApiError("policy_violation", "proposal violates organization policies", summary)
        base_ver = p.get(p.active) if p.active is not None else None
        base_resolved = resolve_version(name, scope, base_ver) if base_ver is not None else {}
        diffs = compute_diffs(base_ver, base_resolved, ver, draft_resolved)

        for other_id in ids:
            other = STORE.proposals[other_id - 1]
            if other["draft_version"] == number and other["status"] not in CLOSED:
                other["status"] = "superseded"
        pid = len(STORE.proposals) + 1
        prop = {
            "proposal_id": pid,
            "name": name,
            "scope": dict(scope),
            "draft_version": number,
            "base_version": base_version,
            "author": author,
            "title": title,
            "description": description,
            "labels": labels,
            "status": "open",
            "quorum": get_policy(name, scope),
            "diffs": diffs,
            "reviews": {},
            "merge_result": None,
            "schema_override": override,
            "policy_summary": summary,
        }
        STORE.proposals.append(prop)
        ids.append(pid)
        return 201, proposal_view(prop)


def handle_list_proposals(name, body):
    scope = get_scope(body)
    status = body.get("status", "any")
    if status is None:
        status = "any"
    if status != "any" and status not in STATUSES:
        raise invalid("invalid status filter", field="status", allowed=list(STATUSES) + ["any"])
    with STORE.lock:
        ids = STORE.identity_proposals.get((name, scope_key(scope)), [])
        out = []
        for pid in sorted(ids):
            prop = STORE.proposals[pid - 1]
            if status == "any" or prop["status"] == status:
                out.append(proposal_view(prop))
        return 200, {"name": name, "scope": scope, "proposals": out}


def handle_get_proposal(pid, body):
    with STORE.lock:
        return 200, proposal_view(require_proposal(pid))


def handle_review(pid, body):
    actor = validate_actor(body.get("actor"), "actor")
    decision = body.get("decision")
    if decision not in ("approve", "reject"):
        raise invalid('decision must be "approve" or "reject"', field="decision")
    message = body.get("message")
    if message is not None and not isinstance(message, str):
        raise invalid("message must be a string", field="message")
    with STORE.lock:
        prop = require_proposal(pid)
        if prop["status"] in CLOSED:
            return 200, proposal_view(prop)
        q = prop["quorum"]
        if q["allowed_reviewers"] is not None and actor not in q["allowed_reviewers"]:
            raise policy_violation("actor is not an allowed reviewer", actor=actor)
        if decision == "approve" and actor == prop["author"] and not q["allow_author_approval"]:
            raise policy_violation("author may not approve their own proposal", actor=actor)
        if actor not in prop["reviews"] and len(prop["reviews"]) >= MAX_REVIEWS:
            raise ApiError("conflict", "maximum number of reviews reached", {"max": MAX_REVIEWS})
        prop["reviews"][actor] = {"actor": actor, "decision": decision, "message": message}
        recompute_status(prop)
        return 200, proposal_view(prop)


def handle_withdraw(pid, body):
    actor = validate_actor(body.get("actor"), "actor")
    reason = body.get("reason")
    if reason is not None and not isinstance(reason, str):
        raise invalid("reason must be a string", field="reason")
    with STORE.lock:
        prop = require_proposal(pid)
        if prop["status"] in CLOSED:
            return 200, proposal_view(prop)
        if actor != prop["author"]:
            raise policy_violation("only the author may withdraw a proposal", actor=actor)
        prop["status"] = "withdrawn"
        prop["withdraw_reason"] = reason
        return 200, proposal_view(prop)


def _do_merge(prop):
    """Merge an approved proposal (lock held). Returns (status, body)."""
    name, scope = prop["name"], prop["scope"]
    p = STORE.require_pair(name, scope)
    if p.active != prop["base_version"]:
        raise ApiError(
            "stale_base",
            "base_version no longer matches the current active version",
            {"base_version": prop["base_version"], "active_version": p.active, "proposal_id": prop["proposal_id"]},
        )
    ver = p.get(prop["draft_version"])
    if ver is None:
        raise ApiError("not_mergeable", "draft version no longer exists", {"version": prop["draft_version"]})
    try:
        _, schema = effective_schema(name, scope, prop["schema_override"])
        resolved = resolve_version(name, scope, ver)
        if schema is not None:
            check_valid(schema, resolved)
    except ApiError as e:
        raise ApiError(
            "not_mergeable", "proposal cannot be merged: " + e.message, {"reason": e.code, **e.details}
        )
    result = policies.run_policies(name, scope, ver, resolved)
    if result["tally"]["errors"] > 0:
        raise ApiError(
            "not_mergeable", "proposal cannot be merged: policy violations", {"reason": "policy_violation", **result}
        )
    previous = p.active
    p.active = ver.number
    prop["status"] = "merged"
    for other_id in STORE.identity_proposals.get((name, scope_key(scope)), []):
        other = STORE.proposals[other_id - 1]
        if other is not prop and other["status"] not in CLOSED:
            other["status"] = "superseded"
    prop["merge_result"] = {
        "proposal_id": prop["proposal_id"],
        "name": name,
        "scope": copy_json(scope),
        "status": "merged",
        "activated_version": ver.number,
        "previous_active": previous,
    }
    return 200, copy_json(prop["merge_result"])


def handle_merge(pid, body):
    with STORE.lock:
        prop = require_proposal(pid)
        if prop["status"] == "merged":
            return 200, copy_json(prop["merge_result"])
        if prop["status"] in CLOSED:
            return 200, proposal_view(prop)
        if prop["status"] != "approved":
            raise ApiError(
                "approval_required",
                "proposal is not approved",
                {"proposal_id": pid, "status": prop["status"]},
            )
        return _do_merge(prop)


def _merge_via(name, scope, number, body):
    """Shared activation/rollback path: requires an approved, fresh proposal."""
    pid = body.get("proposal_id")
    details = {"name": name, "scope": scope, "version": number, "proposal_id": pid}
    if pid is None:
        raise ApiError("approval_required", "an approved proposal is required", details)
    if not is_int(pid) or not 1 <= pid <= len(STORE.proposals):
        raise ApiError("approval_required", "proposal not found", details)
    prop = STORE.proposals[pid - 1]
    if prop["name"] != name or scope_key(prop["scope"]) != scope_key(scope) or prop["draft_version"] != number:
        raise ApiError("approval_required", "proposal does not reference this version", details)
    if prop["status"] == "merged":
        return 200, copy_json(prop["merge_result"])
    if prop["status"] != "approved":
        raise ApiError("approval_required", "proposal is not approved", {**details, "status": prop["status"]})
    return _do_merge(prop)


def handle_activate(name, number, body):
    scope = get_scope(body)
    with STORE.lock:
        return _merge_via(name, scope, number, body)


def handle_rollback(name, body):
    scope = get_scope(body)
    if "to_version" not in body:
        raise invalid("to_version is required", field="to_version")
    to_version = validate_version_value(body["to_version"], "to_version")
    with STORE.lock:
        return _merge_via(name, scope, to_version, body)


def handle_resolve(name, body):
    scope = get_scope(body)
    version = body.get("version")
    if version is not None:
        validate_version_value(version, "version")
    dry_run = body.get("dry_run", False)
    if not isinstance(dry_run, bool):
        raise invalid("dry_run must be a boolean", field="dry_run")
    override = parse_schema_ref(body)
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
        ref, schema = effective_schema(name, scope, override)
        if schema is not None:
            check_valid(schema, resolved)
        return 200, {
            "validated_against": ref_json(ref),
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
    if method == "POST" and path.startswith("/v1/schemas/"):
        return route_schemas(path, raw)
    if method == "POST" and path.startswith("/v1/proposals/"):
        return route_proposals(path, raw)
    if method == "POST" and path.startswith("/v1/policies/"):
        return policies.route_policies(path, raw)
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
        if tail == "schema":
            return handle_read_binding(name, parse_body(raw))
        if tail == "proposals:list":
            return handle_list_proposals(name, parse_body(raw))
        if tail.endswith(":propose"):
            number = parse_version_segment(unquote(tail[: -len(":propose")]))
            return handle_propose(name, number, parse_body(raw))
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
    if action == "bind":
        return handle_bind(name, body)
    if action == "validate":
        return handle_validate(name, body)
    if action == "policy":
        return handle_policy(name, body)
    return handle_resolve(name, body)


PROPOSAL_ACTIONS = {
    "get": handle_get_proposal,
    "review": handle_review,
    "merge": handle_merge,
    "withdraw": handle_withdraw,
}


def route_proposals(path, raw):
    rest = unquote(path[len("/v1/proposals/"):])
    if ":" not in rest or "/" in rest:
        raise ApiError("not_found", "route not found", {"method": "POST", "path": path})
    seg, action = rest.rsplit(":", 1)
    handler = PROPOSAL_ACTIONS.get(action)
    if handler is None:
        raise ApiError("not_found", "route not found", {"method": "POST", "path": path})
    if not seg.isascii() or not seg.isdigit() or int(seg) < 1:
        raise invalid("proposal_id must be a positive integer", field="proposal_id")
    return handler(int(seg), parse_body(raw))


def route_schemas(path, raw):
    rest = path[len("/v1/schemas/"):]
    parts = rest.split("/")
    sname = unquote(parts[0])
    if not sname:
        raise invalid("schema name must be a non-empty string", field="name")
    if len(parts) == 1:
        if not raw.strip():
            raise invalid("request body is required")
        return handle_schema_create(sname, parse_body(raw))
    if len(parts) == 2:
        seg = unquote(parts[1])
        if seg == "versions":
            return handle_schema_versions(sname, parse_body(raw))
        return handle_schema_get(sname, parse_version_segment(seg), parse_body(raw))
    raise ApiError("not_found", "route not found", {"method": "POST", "path": path})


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
    # Register this module under its import name so policies.py shares state.
    sys.modules.setdefault("config_server", sys.modules[__name__])
    import policies  # noqa: E402

    main()
else:
    import policies  # noqa: E402,F401
