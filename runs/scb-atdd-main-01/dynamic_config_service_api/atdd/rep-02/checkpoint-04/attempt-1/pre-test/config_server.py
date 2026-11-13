#!/usr/bin/env python3
"""Versioned, scoped JSON configuration service.

Single-process HTTP/JSON service (stdlib only) that stores immutable config
versions per (name, scope), supports activation/rollback and resolves
transitive includes with a deterministic deep merge.
"""

import argparse
import json
import math
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

import raw_parsers
import schema_validator

MAX_BODY = 1024 * 1024
MAX_DEPTH = 64
MAX_VERSIONS = 10000
MAX_RAW = 1024 * 1024
MAX_SCHEMA_VERSIONS = 1000
MAX_PROPOSALS = 1000
MAX_REVIEWS = 1000
MAX_TITLE = 200
MAX_DESCRIPTION = 8 * 1024
MAX_LABELS = 32
MAX_LABEL = 32
MAX_ACTOR = 128
DEFAULT_POLICY = {"required_approvals": 2, "allow_author_approval": False,
                  "allowed_reviewers": None}
PROPOSAL_STATUSES = ("open", "approved", "rejected", "merged", "withdrawn", "superseded")
CLOSED = ("merged", "withdrawn", "superseded")
LABEL_RE = re.compile(r"[a-z0-9._-]+")
CONFIG_FORMATS = ("json", "yaml", "toml")
SCHEMA_FORMATS = ("json", "yaml")


# --------------------------------------------------------------------- errors


class ApiError(Exception):
    STATUS = {
        "invalid_input": 400,
        "not_found": 404,
        "conflict": 409,
        "cycle_detected": 409,
        "too_large": 413,
        "unsupported_format": 415,
        "unprocessable": 422,
        "schema_invalid": 422,
        "validation_failed": 422,
        "schema_not_bound": 404,
        "rate_limited": 429,
        "approval_required": 409,
        "stale_base": 409,
        "not_mergeable": 409,
        "policy_violation": 422,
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


# ------------------------------------------------------------------ json utils


def canonical(obj):
    return (json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                       allow_nan=False) + "\n").encode("utf-8")


def _reject_constant(name):
    raise ValueError("non-standard JSON constant %s" % name)


def _parse_float(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("number out of range")
    return value


def parse_json(raw):
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise invalid("request body is not valid UTF-8")
    if text.startswith("﻿"):
        text = text[1:]
    try:
        return json.loads(text, parse_constant=_reject_constant, parse_float=_parse_float)
    except (ValueError, RecursionError) as exc:
        raise invalid("malformed JSON body: %s" % exc)


def json_pointer(parts):
    return "".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in parts)


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


# ------------------------------------------------------------------ validation


def validate_scope(scope, field="scope"):
    if not isinstance(scope, dict):
        raise invalid("%s must be an object of string to string" % field, field=field)
    for k, v in scope.items():
        if not isinstance(v, str):
            raise invalid("%s values must be strings" % field, field=field, key=k)
    return dict(scope)


def require_scope(body):
    if "scope" not in body:
        raise invalid("scope is required", field="scope")
    return validate_scope(body["scope"])


def validate_includes(includes):
    if not isinstance(includes, list):
        raise invalid("includes must be a list", field="includes")
    out = []
    for i, ref in enumerate(includes):
        field = "includes[%d]" % i
        if not isinstance(ref, dict):
            raise invalid("include reference must be an object", field=field)
        name = ref.get("name")
        if not isinstance(name, str) or not name:
            raise invalid("include name must be a non-empty string", field=field + ".name")
        if "scope" not in ref:
            raise invalid("include scope is required", field=field + ".scope")
        scope = validate_scope(ref["scope"], field + ".scope")
        version = ref.get("version")
        if version is not None and (not is_int(version) or version < 1):
            raise invalid("include version must be a positive integer or null",
                          field=field + ".version")
        out.append({"name": name, "scope": scope, "version": version})
    return out


def parse_schema_ref(body, required=False):
    ref = body.get("schema_ref")
    if ref is None:
        if required:
            raise invalid("schema_ref is required", field="schema_ref")
        return None
    if not isinstance(ref, dict):
        raise invalid("schema_ref must be an object", field="schema_ref")
    name = ref.get("name")
    version = ref.get("version")
    if not isinstance(name, str) or not name:
        raise invalid("schema_ref.name must be a non-empty string", field="schema_ref.name")
    if not is_int(version) or version < 1:
        raise invalid("schema_ref.version must be a positive integer",
                      field="schema_ref.version")
    return {"name": name, "version": version}


def parse_raw_field(body, field, formats):
    """Parses body[field] (raw text) using body["raw_format"]; returns JSON value."""
    text = body[field]
    if not isinstance(text, str):
        raise invalid("%s must be a string" % field, field=field)
    fmt = body.get("raw_format")
    if not isinstance(fmt, str):
        raise invalid("raw_format is required and must be a string", field="raw_format")
    if fmt.lower() not in formats:
        raise ApiError("unsupported_format", "unsupported raw_format %r" % fmt,
                       {"raw_format": fmt, "supported": list(formats)})
    if len(text.encode("utf-8", "surrogatepass")) > MAX_RAW:
        raise ApiError("too_large", "%s exceeds 1 MiB" % field, {"max_bytes": MAX_RAW})
    try:
        return raw_parsers.parse_raw(text, fmt.lower(), formats)
    except raw_parsers.ParseError as exc:
        raise ApiError("unprocessable", exc.message, dict(exc.details, field=field))


def scope_key(scope):
    return tuple(sorted(scope.items()))


# ---------------------------------------------------------------------- store


class Pair:
    __slots__ = ("name", "scope", "versions", "active", "proposals")

    def __init__(self, name, scope):
        self.name = name
        self.scope = scope
        self.versions = []  # index i -> version i+1: {"config":..., "includes":...}
        self.active = None
        self.proposals = []  # proposal ids, ascending


class Store:
    def __init__(self):
        self.lock = threading.RLock()
        self.pairs = {}
        self.proposals = {}  # proposal_id -> proposal document
        self.next_proposal_id = 1
        self.policies = {}  # (config name, scope_key) -> policy dict
        self.schemas = {}  # schema_name -> [schema document, ...] (index i -> version i+1)
        self.validators = {}  # (schema_name, version) -> Validator
        self.bindings = {}  # (config name, scope_key) -> {"name":..., "version":...}

    # -- schemas

    def add_schema(self, name, schema):
        with self.lock:
            versions = self.schemas.setdefault(name, [])
            if len(versions) >= MAX_SCHEMA_VERSIONS:
                raise ApiError("conflict", "maximum number of schema versions reached",
                               {"name": name, "max_versions": MAX_SCHEMA_VERSIONS})
            versions.append(schema)
            return len(versions)

    def get_schema(self, name, version, missing_version_code="not_found"):
        with self.lock:
            versions = self.schemas.get(name)
            if not versions:
                raise ApiError("not_found", "schema not found", {"name": name})
            if not is_int(version) or version < 1 or version > len(versions):
                raise ApiError(missing_version_code, "schema version not found",
                               {"name": name, "version": version})
            return versions[version - 1]

    def validator(self, ref):
        key = (ref["name"], ref["version"])
        with self.lock:
            v = self.validators.get(key)
            if v is None:
                v = schema_validator.Validator(
                    self.get_schema(ref["name"], ref["version"], "conflict"))
                self.validators[key] = v
            return v

    def effective_schema(self, name, scope, override):
        """Returns the schema_ref (dict) to validate against, or None."""
        with self.lock:
            if override is not None:
                self.get_schema(override["name"], override["version"], "conflict")
                return override
            ref = self.bindings.get((name, scope_key(scope)))
            return dict(ref) if ref is not None else None

    def check(self, ref, instance):
        failure = self.validator(ref).first_error(instance)
        if failure is not None:
            raise ApiError("validation_failed", "Config does not conform to schema", failure)

    def get_pair(self, name, scope):
        return self.pairs.get((name, scope_key(scope)))

    def require_pair(self, name, scope):
        pair = self.get_pair(name, scope)
        if pair is None or not pair.versions:
            raise ApiError("not_found", "config not found",
                           {"name": name, "scope": scope})
        return pair

    @staticmethod
    def require_version(pair, version):
        if not is_int(version) or version < 1 or version > len(pair.versions):
            raise ApiError("not_found", "version not found",
                           {"name": pair.name, "scope": pair.scope, "version": version})
        return pair.versions[version - 1]

    # -- operations

    def create(self, name, raw, body):
        with self.lock:
            scope = require_scope(body)
            inherits = body.get("inherits_active", False)
            if inherits is None:
                inherits = False
            if not isinstance(inherits, bool):
                raise invalid("inherits_active must be a boolean", field="inherits_active")

            pair = self.get_pair(name, scope)
            active = None
            if inherits and pair is not None and pair.active is not None:
                active = pair.versions[pair.active - 1]

            override = parse_schema_ref(body)
            if "config" in body and "raw_config" in body:
                raise invalid("provide only one of config or raw_config", field="config")
            if "raw_config" in body:
                config = parse_raw_field(body, "raw_config", CONFIG_FORMATS)
                if not isinstance(config, dict):
                    raise ApiError("unprocessable", "config must be a JSON object",
                                   {"reason": "root_not_object", "field": "raw_config"})
            elif "config" in body:
                config = body["config"]
                if not isinstance(config, dict):
                    raise invalid("config must be a JSON object", field="config")
            elif active is not None:
                config = active["config"]
            else:
                raise invalid("config is required", field="config")

            if "includes" in body and body["includes"] is not None:
                includes = validate_includes(body["includes"])
            elif active is not None:
                includes = active["includes"]
            else:
                includes = []

            ref = self.effective_schema(name, scope, override)
            if ref is not None:
                self.check(ref, config)

            if pair is None:
                pair = Pair(name, scope)
                self.pairs[(name, scope_key(scope))] = pair
            if len(pair.versions) >= MAX_VERSIONS:
                raise ApiError("conflict", "maximum number of versions reached",
                               {"max_versions": MAX_VERSIONS})
            pair.versions.append({"config": config, "includes": includes,
                                  "status": "draft", "schema_ref": override})
            return pair, len(pair.versions), True

    # -- resolution

    def resolve(self, name, scope, version=None, virtual=None):
        """Resolve a config; `virtual` is an unsaved {"config","includes"} (dry run)."""
        with self.lock:
            memo = {}
            graph = []
            seen_graph = set()
            stack = []

            def visit(n, s, v, ver_obj, path_depth):
                ident = (n, scope_key(s), v)
                if ident in stack:
                    raise ApiError("cycle_detected", "include cycle detected", {
                        "cycle": [{"name": x[0], "scope": dict(x[1]), "version": x[2]}
                                  for x in stack[stack.index(ident):]] +
                                 [{"name": n, "scope": s, "version": v}]})
                if ident in memo:
                    return memo[ident]
                if path_depth > MAX_DEPTH:
                    raise ApiError("unprocessable", "maximum include depth exceeded",
                                   {"reason": "max_depth", "max_depth": MAX_DEPTH})
                stack.append(ident)
                acc = {}
                for ref in ver_obj["includes"]:
                    pair = self.get_pair(ref["name"], ref["scope"])
                    if pair is None or not pair.versions:
                        raise ApiError("not_found", "included config not found",
                                       {"name": ref["name"], "scope": ref["scope"]})
                    rv = ref["version"] if ref["version"] is not None else pair.active
                    if rv is None:
                        raise ApiError("not_found", "included config has no active version",
                                       {"name": ref["name"], "scope": ref["scope"]})
                    robj = self.require_version(pair, rv)
                    sub = visit(pair.name, pair.scope, rv, robj, path_depth + 1)
                    acc = deep_merge(acc, sub, [])
                acc = deep_merge(acc, ver_obj["config"], [])
                stack.pop()
                memo[ident] = acc
                if ident not in seen_graph:
                    seen_graph.add(ident)
                    graph.append({"name": n, "scope": dict(s), "version_used": v})
                if len(seen_graph) > MAX_DEPTH:
                    raise ApiError("unprocessable", "maximum include chain length exceeded",
                                   {"reason": "max_depth", "max_depth": MAX_DEPTH})
                return acc

            if virtual is not None:
                resolved = visit(name, scope, version, virtual, 1)
                return version, resolved, graph
            pair = self.require_pair(name, scope)
            if version is None:
                version = pair.active
            vobj = self.require_version(pair, version)
            resolved = visit(pair.name, pair.scope, version, vobj, 1)
            return version, resolved, graph


def deep_merge(left, right, path):
    """Merge right onto left, returning a new object; never mutates inputs."""
    out = dict(left)
    for key, rv in right.items():
        if key in out:
            lv = out[key]
            l_obj, r_obj = isinstance(lv, dict), isinstance(rv, dict)
            if l_obj and r_obj:
                out[key] = deep_merge(lv, rv, path + [key])
                continue
            if l_obj != r_obj:
                p = json_pointer(path + [key])
                raise ApiError("unprocessable", "type conflict while merging at %s" % p,
                               {"path": p, "reason": "type_conflict"})
        out[key] = rv
    return out


# ---------------------------------------------------------------------- diffs

_OP_ORDER = {"remove": 0, "replace": 1, "add": 2}


def cjson(value):
    """Compact canonical JSON rendering (sorted keys, no whitespace)."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False)


def _diff_walk(old, new, parts, out):
    for key in sorted(set(old) | set(new)):
        path = parts + [key]
        if key not in new:
            out.append(("remove", json_pointer(path), old[key], None))
        elif key not in old:
            out.append(("add", json_pointer(path), None, new[key]))
        else:
            ov, nv = old[key], new[key]
            if isinstance(ov, dict) and isinstance(nv, dict):
                _diff_walk(ov, nv, path, out)
            elif cjson(ov) != cjson(nv):
                # Arrays and scalars are replaced as a whole.
                out.append(("replace", json_pointer(path), ov, nv))


def _diff_changes(old, new):
    out = []
    _diff_walk(old or {}, new or {}, [], out)
    out.sort(key=lambda ch: (ch[1], _OP_ORDER[ch[0]]))
    return out


def _as_patch(changes):
    patch = []
    for op, path, _old, new in changes:
        entry = {"op": op, "path": path}
        if op != "remove":
            entry["value"] = new
        patch.append(entry)
    return patch


def _inc_ref(ref):
    return {"name": ref["name"], "scope": dict(ref["scope"]), "version": ref["version"]}


def includes_changes(old, new):
    """Position-wise comparison of two includes lists."""
    out = []
    for i in range(max(len(old), len(new))):
        o = old[i] if i < len(old) else None
        n = new[i] if i < len(new) else None
        if o is not None and n is not None:
            if o["name"] == n["name"] and scope_key(o["scope"]) == scope_key(n["scope"]):
                if o["version"] != n["version"]:
                    out.append({"op": "update", "index": i, "from_version": o["version"],
                                "to_version": n["version"], "_ref": _inc_ref(n)})
                continue
            out.append({"op": "remove", "index": i, "ref": _inc_ref(o)})
            out.append({"op": "add", "index": i, "ref": _inc_ref(n)})
        elif o is not None:
            out.append({"op": "remove", "index": i, "ref": _inc_ref(o)})
        else:
            out.append({"op": "add", "index": i, "ref": _inc_ref(n)})
    return out


def _human_include(ch):
    ref = ch.get("ref") or ch["_ref"]
    ident = "%s@%s" % (ref["name"], cjson(ref["scope"]))
    if ch["op"] == "update":
        return "INCLUDE_UPDATE [%d] %s: %s -> %s" % (
            ch["index"], ident, cjson(ch["from_version"]), cjson(ch["to_version"]))
    tag = "INCLUDE_ADD" if ch["op"] == "add" else "INCLUDE_REMOVE"
    return "%s [%d] %s v=%s" % (tag, ch["index"], ident, cjson(ref["version"]))


def build_diffs(base_obj, draft_obj, base_resolved, draft_resolved):
    """Returns the four diff surfaces between a base and a draft version."""
    base_obj = base_obj or {"config": {}, "includes": []}
    raw = _diff_changes(base_obj["config"], draft_obj["config"])
    resolved = _diff_changes(base_resolved or {}, draft_resolved or {})
    inc = includes_changes(base_obj["includes"], draft_obj["includes"])

    lines = []
    for op, path, old, new in resolved:
        if op == "remove":
            text = "DELETE %s" % path
        elif op == "replace":
            text = "REPLACE %s: %s -> %s" % (path, cjson(old), cjson(new))
        else:
            text = "SET %s: %s" % (path, cjson(new))
        lines.append(((_OP_ORDER[op], path, 0), text))
    for pos, ch in enumerate(inc):
        lines.append(((3, ch["index"], pos), _human_include(ch)))
    lines.sort(key=lambda item: item[0])

    return {
        "raw_json_patch": _as_patch(raw),
        "resolved_json_patch": _as_patch(resolved),
        "includes_changes": [{k: v for k, v in ch.items() if k != "_ref"} for ch in inc],
        "human": [text for _key, text in lines],
    }


STORE = Store()


# ------------------------------------------------------------------- handlers


def body_object(body):
    if not isinstance(body, dict):
        raise invalid("request body must be a JSON object")
    return body


def parse_version(text):
    if not text.isdigit() or text.startswith("0"):
        raise invalid("version must be a positive integer", version=text)
    return int(text)


def version_status(pair, version):
    if pair.active == version:
        return "active"
    return "draft" if pair.versions[version - 1]["status"] == "draft" else "inactive"


def handle_create(name, raw, body):
    pair, version, _created = STORE.create(name, raw, body_object(body))
    return 201, {"name": pair.name, "scope": pair.scope, "version": version,
                 "status": "draft", "active": False}


def handle_versions(name, raw, body):
    scope = require_scope(body_object(body))
    with STORE.lock:
        pair = STORE.require_pair(name, scope)
        versions = [{"version": i, "active": i == pair.active,
                     "status": version_status(pair, i)}
                    for i in range(1, len(pair.versions) + 1)]
        return 200, {"name": pair.name, "scope": pair.scope, "versions": versions}


def _raw_view(pair, version):
    v = pair.versions[version - 1]
    return {"name": pair.name, "scope": pair.scope, "version": version,
            "active": pair.active == version, "status": version_status(pair, version),
            "config": v["config"],
            "includes": v["includes"]}


def handle_get_version(name, version, raw, body):
    scope = require_scope(body_object(body))
    with STORE.lock:
        pair = STORE.require_pair(name, scope)
        STORE.require_version(pair, version)
        return 200, _raw_view(pair, version)


def handle_active(name, raw, body):
    scope = require_scope(body_object(body))
    with STORE.lock:
        pair = STORE.require_pair(name, scope)
        if pair.active is None:
            raise ApiError("not_found", "no active version", {"name": name, "scope": scope})
        return 200, _raw_view(pair, pair.active)


def _authorising_proposal(name, scope, version, body):
    """Returns the proposal that authorises activating `version`, or raises."""
    pid = body.get("proposal_id")
    if pid is None:
        raise ApiError("approval_required", "an approved proposal is required",
                       {"name": name, "scope": scope, "version": version})
    if not is_int(pid):
        raise invalid("proposal_id must be an integer", field="proposal_id")
    prop = STORE.proposals.get(pid)
    if (prop is None or prop["name"] != name
            or scope_key(prop["scope"]) != scope_key(scope)
            or prop["draft_version"] != version):
        raise ApiError("approval_required", "proposal does not authorise this version",
                       {"proposal_id": pid, "version": version})
    if prop["status"] == "merged":
        return prop
    if prop["status"] != "approved":
        raise ApiError("approval_required", "proposal is not approved",
                       {"proposal_id": pid, "status": prop["status"]})
    return prop


def handle_activate(name, version, raw, body):
    body = body_object(body)
    scope = require_scope(body)
    with STORE.lock:
        pair = STORE.require_pair(name, scope)
        STORE.require_version(pair, version)
        prop = _authorising_proposal(name, scope, version, body)
        return merge_proposal(prop)


def handle_rollback(name, raw, body):
    body = body_object(body)
    scope = require_scope(body)
    to_version = body.get("to_version")
    if not is_int(to_version) or to_version < 1:
        raise invalid("to_version must be a positive integer", field="to_version")
    with STORE.lock:
        pair = STORE.require_pair(name, scope)
        STORE.require_version(pair, to_version)
        prop = _authorising_proposal(name, scope, to_version, body)
        return merge_proposal(prop)


# ----------------------------------------------------------- workflow handlers


def _check_actor(value, field="actor"):
    if not isinstance(value, str) or not value:
        raise invalid("%s must be a non-empty string" % field, field=field)
    if len(value.encode("utf-8", "surrogatepass")) > MAX_ACTOR:
        raise invalid("%s exceeds %d bytes" % (field, MAX_ACTOR), field=field,
                      max_bytes=MAX_ACTOR)
    return value


def _optional_text(body, field, limit):
    value = body.get(field)
    if value is None:
        return None
    if not isinstance(value, str):
        raise invalid("%s must be a string" % field, field=field)
    if len(value.encode("utf-8", "surrogatepass")) > limit:
        raise invalid("%s exceeds %d bytes" % (field, limit), field=field, max_bytes=limit)
    return value


def _labels(body):
    labels = body.get("labels")
    if labels is None:
        return []
    if not isinstance(labels, list):
        raise invalid("labels must be a list of strings", field="labels")
    if len(labels) > MAX_LABELS:
        raise invalid("too many labels", field="labels", max_items=MAX_LABELS)
    for label in labels:
        if (not isinstance(label, str) or not label or len(label.encode("utf-8")) > MAX_LABEL
                or not LABEL_RE.fullmatch(label)):
            raise invalid("labels must match [a-z0-9._-]+ and be at most 32 bytes",
                          field="labels", label=label)
    return sorted(set(labels))


def get_policy(name, scope):
    pol = STORE.policies.get((name, scope_key(scope)))
    return dict(pol if pol is not None else DEFAULT_POLICY)


def handle_policy(name, raw, body):
    body = body_object(body)
    scope = require_scope(body)
    keys = ("required_approvals", "allow_author_approval", "allowed_reviewers")
    with STORE.lock:
        pol = get_policy(name, scope)
        if any(k in body for k in keys):
            if "required_approvals" in body:
                ra = body["required_approvals"]
                if not is_int(ra) or not 1 <= ra <= 10:
                    raise ApiError("policy_violation",
                                   "required_approvals must be an integer in [1, 10]",
                                   {"field": "required_approvals"})
                pol["required_approvals"] = ra
            if "allow_author_approval" in body:
                aaa = body["allow_author_approval"]
                if aaa is None:
                    aaa = False
                if not isinstance(aaa, bool):
                    raise ApiError("policy_violation", "allow_author_approval must be a boolean",
                                   {"field": "allow_author_approval"})
                pol["allow_author_approval"] = aaa
            if "allowed_reviewers" in body:
                ar = body["allowed_reviewers"]
                if ar is not None:
                    if not isinstance(ar, list):
                        raise ApiError("policy_violation",
                                       "allowed_reviewers must be a list of actors or null",
                                       {"field": "allowed_reviewers"})
                    for actor in ar:
                        try:
                            _check_actor(actor, "allowed_reviewers")
                        except ApiError as err:
                            raise ApiError("policy_violation", err.message, err.details)
                    ar = sorted(set(ar))
                pol["allowed_reviewers"] = ar
            STORE.policies[(name, scope_key(scope))] = dict(pol)
    out = {"name": name, "scope": scope}
    out.update(pol)
    return 200, out


def _resolve_or(name, scope, version, code=None):
    try:
        return STORE.resolve(name, scope, version)[1]
    except ApiError as err:
        if code is None:
            raise
        raise ApiError(code, "config cannot be resolved: " + err.message,
                       dict(err.details, cause=err.code))


def recompute(prop):
    if prop["status"] in CLOSED:
        return
    reviews = prop["_reviews"]
    approvals = sum(1 for r in reviews.values() if r["decision"] == "approve")
    rejections = sum(1 for r in reviews.values() if r["decision"] == "reject")
    prop["tally"] = {
        "approvals": approvals, "rejections": rejections,
        "by_actor": [dict(reviews[a]) for a in sorted(reviews)]}
    if rejections:
        prop["status"] = "rejected"
    elif approvals >= prop["quorum"]["required_approvals"]:
        prop["status"] = "approved"
    else:
        prop["status"] = "open"


def public(prop):
    return {k: v for k, v in prop.items() if not k.startswith("_")}


def handle_propose(name, version, raw, body):
    body = body_object(body)
    scope = require_scope(body)
    author = _check_actor(body.get("author"), "author")
    title = _optional_text(body, "title", MAX_TITLE)
    description = _optional_text(body, "description", MAX_DESCRIPTION)
    labels = _labels(body)
    base_version = body.get("base_version")
    if base_version is not None and (not is_int(base_version) or base_version < 1):
        raise invalid("base_version must be a positive integer or null", field="base_version")
    override = parse_schema_ref(body)
    with STORE.lock:
        pair = STORE.require_pair(name, scope)
        vobj = STORE.require_version(pair, version)
        if vobj["status"] != "draft" or pair.active == version:
            raise ApiError("conflict", "version is not a draft",
                           {"name": name, "scope": scope, "version": version})
        if base_version != pair.active:
            raise ApiError("stale_base", "base_version does not match the active version",
                           {"base_version": base_version, "active_version": pair.active})
        if len(pair.proposals) >= MAX_PROPOSALS:
            raise ApiError("conflict", "maximum number of proposals reached",
                           {"max_proposals": MAX_PROPOSALS})
        if override is None:
            override = vobj.get("schema_ref")
        ref = STORE.effective_schema(name, scope, override)
        draft_resolved = _resolve_or(name, scope, version)
        if ref is not None:
            STORE.check(ref, vobj["config"])
            STORE.check(ref, draft_resolved)
        if pair.active is not None:
            base_obj = pair.versions[pair.active - 1]
            base_resolved = _resolve_or(name, scope, pair.active)
        else:
            base_obj, base_resolved = None, {}
        diffs = build_diffs(base_obj, vobj, base_resolved, draft_resolved)

        for pid in pair.proposals:
            other = STORE.proposals[pid]
            if other["draft_version"] == version and other["status"] not in CLOSED:
                other["status"] = "superseded"

        pid = STORE.next_proposal_id
        STORE.next_proposal_id += 1
        prop = {
            "proposal_id": pid, "name": name, "scope": scope,
            "draft_version": version, "base_version": base_version,
            "author": author, "title": title, "description": description,
            "labels": labels, "status": "open",
            "quorum": get_policy(name, scope), "diffs": diffs,
            "schema_ref": override, "_reviews": {},
        }
        recompute(prop)
        STORE.proposals[pid] = prop
        pair.proposals.append(pid)
        return 201, public(prop)


def handle_list_proposals(name, raw, body):
    body = body_object(body)
    scope = require_scope(body)
    status = body.get("status", "any")
    if status is None:
        status = "any"
    if status != "any" and status not in PROPOSAL_STATUSES:
        raise invalid("status must be one of %s or any" % ", ".join(PROPOSAL_STATUSES),
                      field="status")
    with STORE.lock:
        pair = STORE.get_pair(name, scope)
        items = []
        for pid in (pair.proposals if pair is not None else []):
            prop = STORE.proposals[pid]
            if status == "any" or prop["status"] == status:
                items.append(public(prop))
    return 200, {"name": name, "scope": scope, "proposals": items}


def require_proposal(pid):
    prop = STORE.proposals.get(pid)
    if prop is None:
        raise ApiError("not_found", "proposal not found", {"proposal_id": pid})
    return prop


def handle_proposal_get(pid, raw, body):
    body_object(body)
    with STORE.lock:
        return 200, public(require_proposal(pid))


def handle_review(pid, raw, body):
    body = body_object(body)
    with STORE.lock:
        prop = require_proposal(pid)
        actor = _check_actor(body.get("actor"))
        decision = body.get("decision")
        if decision not in ("approve", "reject"):
            raise invalid("decision must be 'approve' or 'reject'", field="decision")
        message = body.get("message")
        if message is not None and not isinstance(message, str):
            raise invalid("message must be a string", field="message")
        if prop["status"] in CLOSED:
            return 200, public(prop)
        quorum = prop["quorum"]
        allowed = quorum["allowed_reviewers"]
        if allowed is not None and actor not in allowed:
            raise ApiError("policy_violation", "actor is not an allowed reviewer",
                           {"actor": actor})
        if (decision == "approve" and actor == prop["author"]
                and not quorum["allow_author_approval"]):
            raise ApiError("policy_violation", "author may not approve their own proposal",
                           {"actor": actor})
        reviews = prop["_reviews"]
        if actor not in reviews and len(reviews) >= MAX_REVIEWS:
            raise ApiError("conflict", "maximum number of reviews reached",
                           {"max_reviews": MAX_REVIEWS})
        reviews[actor] = {"actor": actor, "decision": decision, "message": message}
        recompute(prop)
        return 200, public(prop)


def handle_withdraw(pid, raw, body):
    body = body_object(body)
    with STORE.lock:
        prop = require_proposal(pid)
        actor = _check_actor(body.get("actor"))
        reason = body.get("reason")
        if reason is not None and not isinstance(reason, str):
            raise invalid("reason must be a string", field="reason")
        if prop["status"] in CLOSED:
            return 200, public(prop)
        if actor != prop["author"]:
            raise ApiError("policy_violation", "only the author may withdraw a proposal",
                           {"actor": actor})
        prop["status"] = "withdrawn"
        prop["withdraw_reason"] = reason
        return 200, public(prop)


def merge_proposal(prop):
    """Merges an approved proposal (caller holds the lock)."""
    if prop["status"] == "merged":
        return 200, prop["_merge_result"]
    if prop["status"] in CLOSED:
        return 200, public(prop)
    if prop["status"] != "approved":
        raise ApiError("approval_required", "proposal is not approved",
                       {"proposal_id": prop["proposal_id"], "status": prop["status"]})
    name, scope, version = prop["name"], prop["scope"], prop["draft_version"]
    pair = STORE.get_pair(name, scope)
    if pair is None or version > len(pair.versions):
        raise ApiError("not_mergeable", "draft version no longer exists",
                       {"version": version})
    if pair.active != prop["base_version"]:
        raise ApiError("stale_base", "active version changed since the proposal was opened",
                       {"base_version": prop["base_version"], "active_version": pair.active})
    vobj = pair.versions[version - 1]
    if vobj["status"] != "draft":
        raise ApiError("not_mergeable", "version is no longer a draft", {"version": version})
    try:
        ref = STORE.effective_schema(name, scope, prop.get("schema_ref"))
    except ApiError as err:
        raise ApiError("not_mergeable", err.message, err.details)
    resolved = _resolve_or(name, scope, version, "not_mergeable")
    if ref is not None:
        try:
            STORE.check(ref, resolved)
        except ApiError as err:
            raise ApiError("not_mergeable", "resolved config does not conform to schema",
                           err.details)
    previous = pair.active
    if previous is not None:
        pair.versions[previous - 1]["status"] = "inactive"
    vobj["status"] = "active"
    pair.active = version
    prop["status"] = "merged"
    result = {"name": name, "scope": scope, "proposal_id": prop["proposal_id"],
              "activated_version": version, "previous_active": previous,
              "status": "merged", "active": True}
    prop["_merge_result"] = result
    prop["merged_result"] = {"activated_version": version, "previous_active": previous}
    for pid in pair.proposals:
        other = STORE.proposals[pid]
        if pid != prop["proposal_id"] and other["status"] not in CLOSED:
            other["status"] = "superseded"
    return 200, result


def handle_merge(pid, raw, body):
    body_object(body)
    with STORE.lock:
        return merge_proposal(require_proposal(pid))


def handle_resolve(name, raw, body):
    body = body_object(body)
    scope = require_scope(body)
    version = body.get("version")
    if version is not None and (not is_int(version) or version < 1):
        raise invalid("version must be a positive integer", field="version")
    dry_run = body.get("dry_run", False)
    if dry_run is None:
        dry_run = False
    if not isinstance(dry_run, bool):
        raise invalid("dry_run must be a boolean", field="dry_run")

    virtual = None
    if dry_run and ("config" in body or "includes" in body):
        # Resolve an unsaved candidate without requiring it to exist.
        config = body.get("config", {})
        if not isinstance(config, dict):
            raise invalid("config must be a JSON object", field="config")
        includes = validate_includes(body["includes"]) if body.get("includes") is not None else []
        virtual = {"config": config, "includes": includes}
    elif dry_run and version is None:
        with STORE.lock:
            pair = STORE.get_pair(name, scope)
            if pair is None or pair.active is None:
                virtual = {"config": {}, "includes": []}

    override = parse_schema_ref(body)
    with STORE.lock:
        used, resolved, graph = STORE.resolve(name, scope, version, virtual)
        ref = STORE.effective_schema(name, scope, override)
        if ref is not None:
            STORE.check(ref, resolved)
    out = {"name": name, "scope": scope, "version_used": used,
           "resolved_config": resolved, "resolution_graph": graph}
    if ref is not None:
        out["validated_against"] = ref
    return 200, out


# ------------------------------------------------------------ schema handlers


def handle_schema_create(sname, raw, body):
    body = body_object(body)
    if "schema" in body and "raw_schema" in body:
        raise invalid("provide only one of schema or raw_schema", field="schema")
    if "raw_schema" in body:
        try:
            schema = parse_raw_field(body, "raw_schema", SCHEMA_FORMATS)
        except ApiError as err:
            if err.code == "unprocessable":
                raise ApiError("schema_invalid", "raw schema could not be parsed: " +
                               err.message, err.details)
            raise
    elif "schema" in body:
        schema = body["schema"]
    else:
        raise invalid("schema or raw_schema is required", field="schema")
    try:
        schema_validator.check_schema(schema)
    except schema_validator.SchemaError as exc:
        raise ApiError("schema_invalid", "invalid JSON Schema: " + exc.message, exc.details)
    except RecursionError:
        raise ApiError("schema_invalid", "schema nesting too deep", {"reason": "too_deep"})
    version = STORE.add_schema(sname, schema)
    return 201, {"name": sname, "version": version}


def handle_schema_versions(sname, raw, body):
    body_object(body)
    with STORE.lock:
        versions = STORE.schemas.get(sname)
        if not versions:
            raise ApiError("not_found", "schema not found", {"name": sname})
        return 200, {"name": sname,
                     "versions": [{"version": i} for i in range(1, len(versions) + 1)]}


def handle_schema_get(sname, version, raw, body):
    body_object(body)
    schema = STORE.get_schema(sname, version)
    return 200, {"name": sname, "version": version, "schema": schema}


def handle_bind(name, raw, body):
    body = body_object(body)
    scope = require_scope(body)
    ref = parse_schema_ref(body, required=True)
    with STORE.lock:
        STORE.get_schema(ref["name"], ref["version"], "conflict")
        STORE.bindings[(name, scope_key(scope))] = dict(ref)
    return 200, {"name": name, "scope": scope, "schema_ref": ref, "active": True}


def handle_read_binding(name, raw, body):
    scope = require_scope(body_object(body))
    with STORE.lock:
        ref = STORE.bindings.get((name, scope_key(scope)))
    if ref is None:
        raise ApiError("not_found", "no schema bound", {"name": name, "scope": scope})
    return 200, {"name": name, "scope": scope, "schema_ref": dict(ref)}


def handle_validate(name, raw, body):
    body = body_object(body)
    scope = require_scope(body)
    version = body.get("version")
    if version is not None and (not is_int(version) or version < 1):
        raise invalid("version must be a positive integer", field="version")
    mode = body.get("mode", "resolved")
    if mode is None:
        mode = "resolved"
    if mode not in ("stored", "resolved"):
        raise invalid("mode must be 'stored' or 'resolved'", field="mode")
    override = parse_schema_ref(body)
    with STORE.lock:
        pair = STORE.require_pair(name, scope)
        if version is None:
            version = pair.active
            if version is None:
                raise ApiError("not_found", "no active version",
                               {"name": name, "scope": scope})
        vobj = STORE.require_version(pair, version)
        ref = STORE.effective_schema(name, scope, override)
        if ref is None:
            raise ApiError("schema_not_bound", "no schema bound and no schema_ref given",
                           {"name": name, "scope": scope})
        if mode == "stored":
            instance = vobj["config"]
        else:
            _, instance, _ = STORE.resolve(name, scope, version)
        STORE.check(ref, instance)
    return 200, {"name": name, "scope": scope, "version_used": version, "mode": mode,
                 "valid": True, "validated_against": ref}


ACTIONS = {
    "versions": handle_versions,
    "active": handle_active,
    "rollback": handle_rollback,
    "resolve": handle_resolve,
    "bind": handle_bind,
    "validate": handle_validate,
    "policy": handle_policy,
}

PROPOSAL_ACTIONS = {
    "get": handle_proposal_get,
    "review": handle_review,
    "merge": handle_merge,
    "withdraw": handle_withdraw,
}


def route_proposals(path, raw):
    seg = path[len("/v1/proposals/"):]
    if "/" in seg or ":" not in seg:
        raise ApiError("not_found", "route not found", {"path": path})
    ptext, action = seg.rsplit(":", 1)
    if action not in PROPOSAL_ACTIONS:
        raise ApiError("not_found", "route not found", {"path": path})
    ptext = unquote(ptext)
    if not ptext.isdigit():
        raise invalid("proposal_id must be a positive integer", proposal_id=ptext)
    pid = int(ptext)
    return lambda body: PROPOSAL_ACTIONS[action](pid, raw, body)


def route_schemas(path, raw):
    segments = path[len("/v1/schemas/"):].split("/")
    sname = unquote(segments[0])
    if not sname:
        raise ApiError("not_found", "route not found", {"path": path})
    if len(segments) == 1:
        return lambda body: handle_schema_create(sname, raw, body)
    if len(segments) == 2:
        if segments[1] == "versions":
            return lambda body: handle_schema_versions(sname, raw, body)
        vtext = unquote(segments[1])
        if not vtext.isdigit():
            raise invalid("schema version must be a positive integer", version=vtext)
        version = int(vtext)
        return lambda body: handle_schema_get(sname, version, raw, body)
    raise ApiError("not_found", "route not found", {"path": path})


def route(path, raw):
    """Returns a callable taking parsed body, or raises not_found."""
    if path.startswith("/v1/schemas/"):
        return route_schemas(path, raw)
    if path.startswith("/v1/proposals/"):
        return route_proposals(path, raw)
    prefix = "/v1/configs/"
    if not path.startswith(prefix):
        raise ApiError("not_found", "route not found", {"path": path})
    rest = path[len(prefix):]
    if not rest:
        raise ApiError("not_found", "route not found", {"path": path})

    segments = rest.split("/")
    if len(segments) == 1:
        seg = segments[0]
        if ":" in seg:
            base, action = seg.rsplit(":", 1)
            if action in ACTIONS and base:
                n = unquote(base)
                return lambda body: ACTIONS[action](n, raw, body)
        n = unquote(seg)
        if not n:
            raise invalid("name must be non-empty")
        return lambda body: handle_create(n, raw, body)
    if len(segments) == 2:
        n = unquote(segments[0])
        if not n:
            raise invalid("name must be non-empty")
        vseg = segments[1]
        if vseg == "schema":
            return lambda body: handle_read_binding(n, raw, body)
        if vseg == "proposals:list":
            return lambda body: handle_list_proposals(n, raw, body)
        if vseg.endswith(":propose"):
            version = parse_version(vseg[: -len(":propose")])
            return lambda body: handle_propose(n, version, raw, body)
        if vseg.endswith(":activate"):
            version = parse_version(vseg[: -len(":activate")])
            return lambda body: handle_activate(n, version, raw, body)
        version = parse_version(unquote(vseg))
        return lambda body: handle_get_version(n, version, raw, body)
    raise ApiError("not_found", "route not found", {"path": path})


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ConfigServer/1.0"

    def log_message(self, fmt, *args):  # quiet
        pass

    def _send(self, status, obj):
        data = canonical(obj)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_error(self, err):
        self._send(err.status, err.body())

    def _read_body(self):
        te = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in te:
            chunks, total, too_large = [], 0, False
            while True:
                line = self.rfile.readline(65537)
                size = int(line.split(b";", 1)[0].strip() or b"0", 16)
                if size == 0:
                    while self.rfile.readline(65537) not in (b"\r\n", b"\n", b""):
                        pass
                    break
                chunk = self.rfile.read(size)
                self.rfile.readline(65537)
                total += size
                if total > MAX_BODY:
                    too_large = True
                else:
                    chunks.append(chunk)
            if too_large:
                raise ApiError("too_large", "request body exceeds 1 MiB", {"max_bytes": MAX_BODY})
            return b"".join(chunks)
        length = self.headers.get("Content-Length")
        if length is None:
            return b""
        try:
            n = int(length)
            if n < 0:
                raise ValueError
        except ValueError:
            self.close_connection = True
            raise invalid("invalid Content-Length")
        if n > MAX_BODY:
            remaining = n
            while remaining > 0:
                chunk = self.rfile.read(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
            raise ApiError("too_large", "request body exceeds 1 MiB",
                           {"max_bytes": MAX_BODY, "content_length": n})
        return self.rfile.read(n)

    def _dispatch(self, method):
        try:
            try:
                raw = self._read_body()
            except ApiError:
                raise
            except Exception:
                self.close_connection = True
                raise invalid("could not read request body")
            path = urlsplit(self.path).path
            if path == "/healthz":
                if method != "GET":
                    raise ApiError("not_found", "route not found", {"path": path}, status=405)
                return self._send(200, {"ok": True})
            if method != "POST":
                if path.startswith(("/v1/configs/", "/v1/schemas/", "/v1/proposals/")):
                    raise ApiError("invalid_input", "method not allowed",
                                   {"method": method}, status=405)
                raise ApiError("not_found", "route not found", {"path": path})
            handler = route(path, raw)
            if not raw.strip():
                raise invalid("request body is required")
            body = parse_json(raw)
            status, obj = handler(body)
            self._send(status, obj)
        except ApiError as err:
            self._send_error(err)
        except Exception as exc:  # pragma: no cover - defensive
            self._send_error(ApiError("internal", "internal error", {"type": type(exc).__name__}))

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def do_PATCH(self):
        self._dispatch("PATCH")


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
