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
import re
import threading

import rego_engine
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urldefrag, urljoin, urlsplit

MAX_BODY_BYTES = 1024 * 1024
MAX_INCLUDE_NODES = 64
MAX_VERSIONS = 10000
MAX_SCHEMA_VERSIONS = 1000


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
        "unsupported_format": 415,
        "schema_invalid": 422,
        "validation_failed": 422,
        "schema_not_bound": 404,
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


def parse_schema_ref(body):
    ref = body.get("schema_ref")
    if ref is None:
        return None
    if not isinstance(ref, dict):
        raise invalid("schema_ref must be an object", field="schema_ref")
    sname = ref.get("name")
    if not isinstance(sname, str) or sname == "":
        raise invalid("schema_ref.name must be a non-empty string",
                      field="schema_ref/name")
    sver = ref.get("version")
    if sver is not None and (not is_int(sver) or sver < 1):
        raise invalid("schema_ref.version must be a positive integer",
                      field="schema_ref/version")
    return sname, sver


def parse_version_segment(seg):
    if not seg.isdigit() or not seg.isascii():
        raise invalid("version must be a positive integer", field="version")
    v = int(seg)
    if v < 1:
        raise invalid("version must be a positive integer", field="version")
    return v


# --------------------------------------------------------------------------
# Raw ingestion (JSON / YAML / TOML)
# --------------------------------------------------------------------------

_YAML_INT_DEC = re.compile(r"^[-+]?[0-9]+$")
_YAML_INT_OCT = re.compile(r"^0o[0-7]+$")
_YAML_INT_HEX = re.compile(r"^0x[0-9a-fA-F]+$")
_YAML_FLOAT = re.compile(r"^[-+]?(\.[0-9]+|[0-9]+(\.[0-9]*)?)([eE][-+]?[0-9]+)?$")
_YAML_INF = re.compile(r"^[-+]?\.(inf|Inf|INF)$")
_YAML_NAN = re.compile(r"^\.(nan|NaN|NAN)$")
_YAML_CORE = "tag:yaml.org,2002:"


def _unprocessable(message, **details):
    return ApiError("unprocessable", message, details)


def _yaml_forbidden(message, **details):
    details["reason"] = "yaml_feature_not_allowed"
    return ApiError("unprocessable", message, details)


def _yaml_plain(value):
    if value in ("", "~", "null", "Null", "NULL"):
        return None
    if value in ("true", "True", "TRUE"):
        return True
    if value in ("false", "False", "FALSE"):
        return False
    if _YAML_INT_DEC.match(value):
        return int(value, 10)
    if _YAML_INT_OCT.match(value):
        return int(value[2:], 8)
    if _YAML_INT_HEX.match(value):
        return int(value[2:], 16)
    if _YAML_FLOAT.match(value):
        return float(value)
    if _YAML_INF.match(value) or _YAML_NAN.match(value):
        raise _unprocessable("YAML value is not representable in JSON",
                             reason="non_json_type", value=value)
    return value


def _yaml_scalar(ev):
    tag = ev.tag
    if tag is None:
        if ev.style is None:
            return _yaml_plain(ev.value)
        return ev.value
    if tag == "!":
        return ev.value
    if not tag.startswith(_YAML_CORE):
        raise _yaml_forbidden("custom YAML tags are not allowed", tag=tag)
    kind = tag[len(_YAML_CORE):]
    if kind == "str":
        return ev.value
    if kind in ("int", "float", "bool", "null"):
        v = _yaml_plain(ev.value)
        ok = {"int": lambda x: is_int(x),
              "float": lambda x: isinstance(x, (int, float)) and not isinstance(x, bool),
              "bool": lambda x: isinstance(x, bool),
              "null": lambda x: x is None}[kind]
        if not ok(v):
            raise _unprocessable("YAML value does not match its tag",
                                 reason="parse_error", tag=tag)
        return float(v) if kind == "float" else v
    raise _yaml_forbidden("YAML tag is not allowed", tag=tag)


def parse_yaml(text):
    try:
        import yaml
    except ImportError:  # pragma: no cover
        raise ApiError("internal", "YAML support unavailable")
    from yaml import events as ev_mod
    try:
        events = list(yaml.parse(text, Loader=yaml.SafeLoader))
    except yaml.YAMLError as exc:
        raise _unprocessable("malformed YAML: %s" % exc, reason="parse_error",
                             format="yaml")
    docs = []
    stack = []  # entries: [container, pending_key_or_marker]
    _NOKEY = object()

    def emit(value, is_merge_key=False):
        if not stack:
            docs.append(value)
            return
        top = stack[-1]
        container = top[0]
        if isinstance(container, list):
            container.append(value)
            return
        if top[1] is _NOKEY:
            if is_merge_key:
                raise _yaml_forbidden("YAML merge keys (<<) are not allowed")
            if not isinstance(value, str):
                raise _yaml_forbidden("YAML mapping keys must be strings")
            if value in container:
                raise _unprocessable("duplicate YAML mapping key",
                                     reason="duplicate_key", key=value)
            top[1] = value
        else:
            container[top[1]] = value
            top[1] = _NOKEY

    for ev in events:
        if isinstance(ev, ev_mod.AliasEvent):
            raise _yaml_forbidden("YAML aliases are not allowed")
        anchor = getattr(ev, "anchor", None)
        if anchor is not None:
            raise _yaml_forbidden("YAML anchors are not allowed")
        if isinstance(ev, ev_mod.ScalarEvent):
            merge = ev.tag is None and ev.style is None and ev.value == "<<"
            emit(_yaml_scalar(ev), is_merge_key=merge)
        elif isinstance(ev, (ev_mod.MappingStartEvent, ev_mod.SequenceStartEvent)):
            is_map = isinstance(ev, ev_mod.MappingStartEvent)
            if ev.tag is not None and ev.tag != "!" and ev.tag != \
                    _YAML_CORE + ("map" if is_map else "seq"):
                raise _yaml_forbidden("YAML tag is not allowed", tag=ev.tag)
            stack.append([{} if is_map else [], _NOKEY])
        elif isinstance(ev, (ev_mod.MappingEndEvent, ev_mod.SequenceEndEvent)):
            container = stack.pop()[0]
            emit(container)
    if len(docs) != 1:
        raise _unprocessable("YAML input must contain exactly one document",
                             reason="parse_error", format="yaml")
    return docs[0]


def _toml_check(value, path=""):
    if isinstance(value, dict):
        return {k: _toml_check(v, path + "/" + _ptr_escape(k))
                for k, v in value.items()}
    if isinstance(value, list):
        return [_toml_check(v, "%s/%d" % (path, i)) for i, v in enumerate(value)]
    if isinstance(value, bool) or value is None or isinstance(value, (str, int)):
        return value
    if isinstance(value, float):
        if math.isinf(value) or math.isnan(value):
            raise _unprocessable("TOML value is not representable in JSON",
                                 reason="non_json_type", path=path)
        return value
    raise _unprocessable("TOML value is not representable in JSON",
                         reason="non_json_type", path=path,
                         type=type(value).__name__)


def parse_toml(text):
    try:
        import tomllib as toml_mod  # Python 3.11+
    except ImportError:
        import tomli as toml_mod
    try:
        data = toml_mod.loads(text)
    except toml_mod.TOMLDecodeError as exc:
        raise _unprocessable("malformed TOML: %s" % exc, reason="parse_error",
                             format="toml")
    return _toml_check(data)


def parse_raw_json(text):
    try:
        return json.loads(text, parse_constant=_reject_constant,
                          parse_float=_parse_float)
    except (ValueError, RecursionError) as exc:
        raise _unprocessable("malformed JSON: %s" % exc, reason="parse_error",
                             format="json")


RAW_PARSERS = {"json": parse_raw_json, "yaml": parse_yaml, "toml": parse_toml}


def parse_raw(raw, fmt, field, allowed, size_label):
    if not isinstance(raw, str):
        raise invalid("%s must be a string" % field, field=field)
    if fmt is None:
        raise invalid("raw_format is required", field="raw_format")
    if not isinstance(fmt, str) or fmt.lower() not in allowed:
        raise ApiError("unsupported_format", "unsupported raw_format",
                       {"field": "raw_format", "format": fmt,
                        "supported": list(allowed)})
    if len(raw.encode("utf-8")) > MAX_BODY_BYTES:
        raise ApiError("too_large", "%s exceeds 1 MiB" % size_label,
                       {"limit": MAX_BODY_BYTES})
    if raw.startswith("﻿"):
        raw = raw[1:]
    return _normalize(RAW_PARSERS[fmt.lower()](raw))


# --------------------------------------------------------------------------
# Schemas
# --------------------------------------------------------------------------

SCHEMA_DIALECTS = ("https://json-schema.org/draft/2020-12/schema",
                   "https://json-schema.org/draft/2020-12/schema#")
_NON_SCHEMA_KEYS = ("enum", "const", "examples", "default")


def _schema_invalid(message, **details):
    return ApiError("schema_invalid", message, details)


def _check_refs(schema):
    """Reject refs that point outside the document; check local pointers."""
    root_id = schema.get("$id") if isinstance(schema, dict) else None
    root_base = root_id if isinstance(root_id, str) else ""
    ids, anchors, refs = {urldefrag(root_base)[0]}, set(), []

    def walk(node, base, depth=0):
        if isinstance(node, list):
            for item in node:
                walk(item, base, depth)
            return
        if not isinstance(node, dict):
            return
        nid = node.get("$id")
        if isinstance(nid, str):
            base = urldefrag(urljoin(base, nid))[0]
            ids.add(base)
        for key in ("$anchor", "$dynamicAnchor"):
            a = node.get(key)
            if isinstance(a, str):
                anchors.add((base, a))
        for key in ("$ref", "$dynamicRef"):
            r = node.get(key)
            if isinstance(r, str):
                refs.append((base, r, key))
        for k, v in node.items():
            if k in _NON_SCHEMA_KEYS:
                continue
            walk(v, base, depth + 1)

    walk(schema, root_base)
    for base, ref, key in refs:
        target = urljoin(base, ref) if base else ref
        doc, frag = urldefrag(target)
        if doc and doc not in ids:
            raise _schema_invalid("external $ref is not allowed",
                                  reason="external_ref_not_allowed", ref=ref)
        if not doc and not ref.startswith("#"):
            raise _schema_invalid("external $ref is not allowed",
                                  reason="external_ref_not_allowed", ref=ref)
        if (doc or "") != urldefrag(root_base)[0]:
            continue  # points into an embedded resource; leave to validator
        if frag.startswith("/") or frag == "":
            node = schema
            for part in frag.split("/")[1:] if frag else []:
                part = unquote(part).replace("~1", "/").replace("~0", "~")
                if isinstance(node, dict) and part in node:
                    node = node[part]
                elif isinstance(node, list) and part.isdigit() and \
                        int(part) < len(node):
                    node = node[int(part)]
                else:
                    raise _schema_invalid("unresolvable $ref",
                                          reason="unresolvable_ref", ref=ref)
        elif (doc or "", frag) not in anchors and key == "$ref":
            raise _schema_invalid("unresolvable $ref",
                                  reason="unresolvable_ref", ref=ref)


def check_schema(schema):
    from jsonschema import Draft202012Validator
    from jsonschema.exceptions import SchemaError
    if isinstance(schema, bool):
        return Draft202012Validator(schema)
    if not isinstance(schema, dict):
        raise _schema_invalid("schema must be a JSON object",
                              reason="not_an_object")
    dialect = schema.get("$schema")
    if dialect is not None and dialect not in SCHEMA_DIALECTS:
        raise _schema_invalid("only JSON Schema Draft 2020-12 is supported",
                              reason="unsupported_dialect", dialect=dialect)
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        path = "".join("/" + _ptr_escape(str(p)) for p in exc.absolute_path)
        raise _schema_invalid("invalid JSON Schema: %s" % exc.message,
                              path=path, rule=exc.validator)
    _check_refs(schema)
    return Draft202012Validator(schema)


def json_type(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, int):
        return "integer"
    if isinstance(v, float):
        return "integer" if v.is_integer() else "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    return "object"


def _scalar_or_type(v):
    return v if not isinstance(v, (dict, list)) else json_type(v)


def _error_details(err):
    path = "".join("/" + _ptr_escape(str(p)) for p in err.absolute_path)
    rule = err.validator if err.validator is not None else "false"
    inst, val = err.instance, err.validator_value
    details = {"path": path, "rule": rule}
    if rule == "type":
        details["expected"] = val
        details["actual"] = json_type(inst)
    elif rule == "required":
        missing = [p for p in val if isinstance(inst, dict) and p not in inst]
        details["expected"] = missing[0] if missing else val
        details["actual"] = None
    elif rule in ("additionalProperties", "unevaluatedProperties"):
        details["expected"] = val if not isinstance(val, dict) else "schema"
        details["actual"] = _scalar_or_type(inst)
    elif rule == "false":
        details["expected"] = False
        details["actual"] = _scalar_or_type(inst)
    else:
        details["expected"] = val if not isinstance(val, dict) else "schema"
        details["actual"] = _scalar_or_type(inst)
    return details, err.message


_RULE_PRIORITY = {"type": 0, "required": 1, "enum": 2, "const": 3}


def validate_against(validator, instance, schema_ref):
    try:
        errors = list(validator.iter_errors(instance))
    except Exception as exc:  # unresolvable refs etc.
        raise _schema_invalid("schema could not be applied: %s" % exc,
                              reason="unresolvable_ref", schema_ref=schema_ref)
    if not errors:
        return
    cands = [_error_details(e) for e in errors]
    cands.sort(key=lambda c: (c[0]["path"], _RULE_PRIORITY.get(c[0]["rule"], 9),
                              str(c[0]["rule"]), c[1]))
    details = cands[0][0]
    raise ApiError("validation_failed", "Config does not conform to schema",
                   details)


# --------------------------------------------------------------------------
# Store
# --------------------------------------------------------------------------

class ConfigPair:
    __slots__ = ("name", "scope", "versions", "active", "body_index",
                 "promoted", "proposals")

    def __init__(self, name, scope):
        self.name = name
        self.scope = scope
        self.versions = []  # list of (config, includes); index = version - 1
        self.active = None
        self.body_index = {}  # raw body bytes -> version
        self.promoted = set()  # versions that have ever been active
        self.proposals = []    # proposal ids, ascending


class Store:
    def __init__(self):
        self.lock = threading.RLock()
        self.pairs = {}
        self.schemas = {}   # schema_name -> list of (schema, validator)
        self.bindings = {}  # (name, scope_key) -> (schema_name, version)
        self.policies = {}  # (name, scope_key) -> policy dict
        self.proposals = {}  # proposal_id -> Proposal
        self.next_proposal_id = 1
        self.bundles = {}          # bundle_name -> [bundle version dict]
        self.policy_bindings = {}  # binding_id -> binding dict
        self.next_policy_binding_id = 1
        self.violation_log = {}    # recent violations (for explain)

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
# Change-management workflow: diffs, policies, proposals
# --------------------------------------------------------------------------

MAX_PROPOSALS_PER_PAIR = 1000
MAX_REVIEWS_PER_PROPOSAL = 1000
MAX_TITLE_BYTES = 200
MAX_DESCRIPTION_BYTES = 8 * 1024
MAX_LABELS = 32
MAX_LABEL_BYTES = 32
MAX_ACTOR_BYTES = 128
_LABEL_RE = re.compile(r"^[a-z0-9._-]+$")
DEFAULT_POLICY = {"required_approvals": 2, "allow_author_approval": False,
                  "allowed_reviewers": None}
PROPOSAL_STATUSES = ("open", "approved", "rejected", "merged", "withdrawn",
                     "superseded")
CLOSED_STATUSES = ("merged", "withdrawn", "superseded")
_OP_ORDER = {"remove": 0, "replace": 1, "add": 2}
_INC_ORDER = {"remove": 0, "update": 1, "add": 2}


def compact_json(value):
    return json.dumps(_normalize(value), sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)


def _json_equal(a, b):
    return compact_json(a) == compact_json(b) and \
        json_type(a) == json_type(b)


def json_patch(old, new):
    ops = []

    def walk(o, n, path):
        if isinstance(o, dict) and isinstance(n, dict):
            for k in o:
                sub = path + "/" + _ptr_escape(k)
                if k not in n:
                    ops.append({"op": "remove", "path": sub})
                else:
                    walk(o[k], n[k], sub)
            for k in n:
                if k not in o:
                    ops.append({"op": "add", "path": path + "/" + _ptr_escape(k),
                                "value": _normalize(n[k])})
            return
        if not _json_equal(o, n):
            ops.append({"op": "replace", "path": path, "value": _normalize(n),
                        "_old": _normalize(o)})

    walk(old, new, "")
    ops.sort(key=lambda op: (op["path"], _OP_ORDER[op["op"]]))
    return ops


def _inc_ident(ref):
    return (ref["name"], scope_key(ref["scope"]))


def _inc_ref(ref):
    return {"name": ref["name"], "scope": ref["scope"],
            "version": ref.get("version")}


def includes_diff(old, new):
    n, m = len(old), len(new)
    lcs = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            if _inc_ident(old[i]) == _inc_ident(new[j]):
                lcs[i][j] = lcs[i + 1][j + 1] + 1
            else:
                lcs[i][j] = max(lcs[i + 1][j], lcs[i][j + 1])
    out = []
    i = j = 0
    while i < n or j < m:
        if i < n and j < m and _inc_ident(old[i]) == _inc_ident(new[j]):
            fv, tv = old[i].get("version"), new[j].get("version")
            if fv != tv:
                out.append({"op": "update", "index": j, "name": new[j]["name"],
                            "scope": new[j]["scope"],
                            "from_version": fv, "to_version": tv})
            i += 1
            j += 1
        elif j < m and (i >= n or lcs[i][j + 1] >= lcs[i + 1][j]):
            out.append({"op": "add", "index": j, "ref": _inc_ref(new[j])})
            j += 1
        else:
            out.append({"op": "remove", "index": i, "ref": _inc_ref(old[i])})
            i += 1
    out.sort(key=lambda c: (c["index"], _INC_ORDER[c["op"]]))
    return out


def human_diff(raw_ops, inc_changes):
    deletes, replaces, sets, incs = [], [], [], []
    for op in raw_ops:
        if op["op"] == "remove":
            deletes.append((op["path"], "DELETE %s" % op["path"]))
        elif op["op"] == "replace":
            replaces.append((op["path"], "REPLACE %s: %s -> %s" % (
                op["path"], compact_json(op["_old"]), compact_json(op["value"]))))
        else:
            sets.append((op["path"], "SET %s: %s" % (
                op["path"], compact_json(op["value"]))))
    for c in inc_changes:
        if c["op"] == "update":
            line = "INCLUDE_UPDATE [%d] %s@%s: %s -> %s" % (
                c["index"], c["name"], compact_json(c["scope"]),
                compact_json(c["from_version"]), compact_json(c["to_version"]))
        else:
            ref = c["ref"]
            line = "INCLUDE_%s [%d] %s@%s v=%s" % (
                c["op"].upper(), c["index"], ref["name"],
                compact_json(ref["scope"]), compact_json(ref["version"]))
        incs.append(line)
    out = []
    for group in (deletes, replaces, sets):
        out.extend(line for _, line in sorted(group, key=lambda t: t[0]))
    out.extend(incs)  # already ordered by index
    return out


def _strip_patch(ops):
    return [{k: v for k, v in op.items() if k != "_old"} for op in ops]


def _policy_violation(message, **details):
    return ApiError("policy_violation", message, details)


def validate_actor(value, field="actor"):
    if not isinstance(value, str) or value == "":
        raise invalid("%s must be a non-empty string" % field, field=field)
    if len(value.encode("utf-8")) > MAX_ACTOR_BYTES:
        raise invalid("%s exceeds %d bytes" % (field, MAX_ACTOR_BYTES),
                      field=field, limit=MAX_ACTOR_BYTES)
    return value


def _opt_text(body, field, limit):
    v = body.get(field)
    if v is None:
        return None
    if not isinstance(v, str):
        raise invalid("%s must be a string" % field, field=field)
    if len(v.encode("utf-8")) > limit:
        raise invalid("%s exceeds %d bytes" % (field, limit), field=field,
                      limit=limit)
    return v


def validate_labels(labels):
    if labels is None:
        return []
    if not isinstance(labels, list):
        raise invalid("labels must be an array", field="labels")
    if len(labels) > MAX_LABELS:
        raise invalid("too many labels", field="labels", limit=MAX_LABELS)
    for i, lab in enumerate(labels):
        if not isinstance(lab, str) or not _LABEL_RE.match(lab) or \
                len(lab.encode("utf-8")) > MAX_LABEL_BYTES:
            raise invalid("invalid label", field="labels/%d" % i)
    return sorted(set(labels))


def parse_proposal_id(seg):
    if not seg.isdigit() or not seg.isascii() or int(seg) < 1:
        raise invalid("proposal_id must be a positive integer",
                      field="proposal_id")
    return int(seg)


class Proposal:
    def __init__(self, pid, name, scope, draft_version, base_version, author,
                 title, description, labels, quorum, diffs, schema_ref):
        self.pid = pid
        self.name = name
        self.scope = scope
        self.draft_version = draft_version
        self.base_version = base_version
        self.author = author
        self.title = title
        self.description = description
        self.labels = labels
        self.quorum = quorum
        self.diffs = diffs
        self.schema_ref = schema_ref
        self.reviews = {}  # actor -> {"decision", "message"}
        self.status = "open"
        self.withdraw_reason = None
        self.merge_result = None
        self.superseded_by = None
        self.policy_summary = None

    def tally(self):
        approvals = sum(1 for r in self.reviews.values()
                        if r["decision"] == "approve")
        rejections = sum(1 for r in self.reviews.values()
                         if r["decision"] == "reject")
        by_actor = [{"actor": a, "decision": self.reviews[a]["decision"],
                     "message": self.reviews[a]["message"]}
                    for a in sorted(self.reviews)]
        return {"approvals": approvals, "rejections": rejections,
                "by_actor": by_actor}

    def recompute(self):
        if self.status in CLOSED_STATUSES:
            return
        t = self.tally()
        if t["rejections"] > 0:
            self.status = "rejected"
        elif t["approvals"] >= self.quorum["required_approvals"]:
            self.status = "approved"
        else:
            self.status = "open"

    def doc(self):
        out = {"proposal_id": self.pid, "name": self.name, "scope": self.scope,
               "draft_version": self.draft_version,
               "base_version": self.base_version, "author": self.author,
               "title": self.title, "description": self.description,
               "labels": self.labels, "status": self.status,
               "quorum": dict(self.quorum), "tally": self.tally(),
               "diffs": self.diffs}
        if self.policy_summary is not None:
            out["policy_summary"] = self.policy_summary
        if self.withdraw_reason is not None or self.status == "withdrawn":
            out["withdraw_reason"] = self.withdraw_reason
        if self.merge_result is not None:
            out["activated_version"] = self.merge_result["activated_version"]
            out["previous_active"] = self.merge_result["previous_active"]
        if self.superseded_by is not None:
            out["superseded_by"] = self.superseded_by
        return out


class WorkflowMixin:
    # ---------------------------------------------------------------- policy
    def _policy(self, name, scope):
        return dict(self.store.policies.get((name, scope_key(scope)),
                                            DEFAULT_POLICY))

    def policy(self, name, body):
        scope = require_scope(body)
        fields = ("required_approvals", "allow_author_approval",
                  "allowed_reviewers")
        setting = any(f in body for f in fields)
        with self.store.lock:
            pol = self._policy(name, scope)
            if setting:
                if "required_approvals" in body:
                    ra = body["required_approvals"]
                    if isinstance(ra, float) and ra.is_integer():
                        ra = int(ra)
                    if not is_int(ra) or ra < 1 or ra > 10:
                        raise _policy_violation(
                            "required_approvals must be an integer in [1, 10]",
                            field="required_approvals")
                    pol["required_approvals"] = ra
                if "allow_author_approval" in body:
                    aa = body["allow_author_approval"]
                    if aa is None:
                        aa = False
                    if not isinstance(aa, bool):
                        raise invalid("allow_author_approval must be a boolean",
                                      field="allow_author_approval")
                    pol["allow_author_approval"] = aa
                if "allowed_reviewers" in body:
                    ar = body["allowed_reviewers"]
                    if ar is not None:
                        if not isinstance(ar, list):
                            raise invalid("allowed_reviewers must be an array or null",
                                          field="allowed_reviewers")
                        for i, a in enumerate(ar):
                            validate_actor(a, "allowed_reviewers/%d" % i)
                        ar = sorted(set(ar))
                    pol["allowed_reviewers"] = ar
                self.store.policies[(name, scope_key(scope))] = pol
            out = {"name": name, "scope": scope}
            out.update(pol)
            return 200, out

    # ------------------------------------------------------------- proposals
    def _resolve_version(self, name, scope, version):
        if version is None:
            return {}
        pair = self.store.get(name, scope)
        config, includes = pair.versions[version - 1]
        return Resolver(self.store).resolve_node(name, scope, version, config,
                                                 includes)

    def propose(self, name, version, body):
        scope = require_scope(body)
        author = validate_actor(body.get("author"), "author")
        title = _opt_text(body, "title", MAX_TITLE_BYTES)
        description = _opt_text(body, "description", MAX_DESCRIPTION_BYTES)
        labels = validate_labels(body.get("labels"))
        base = body.get("base_version")
        if base is not None and (not is_int(base) or base < 1):
            raise invalid("base_version must be a positive integer or null",
                          field="base_version")
        req_ref = parse_schema_ref(body)
        with self.store.lock:
            pair = self.store.get(name, scope)
            if pair is None or version > len(pair.versions):
                raise ApiError("conflict", "version does not exist for this config",
                               {"name": name, "scope": scope, "version": version})
            if version in pair.promoted or pair.active == version:
                raise ApiError("conflict", "version is not a draft",
                               {"name": name, "scope": scope, "version": version})
            if base != pair.active:
                raise ApiError("stale_base",
                               "base_version does not match the active version",
                               {"base_version": base,
                                "active_version": pair.active})
            if len(pair.proposals) >= MAX_PROPOSALS_PER_PAIR:
                raise ApiError("conflict", "maximum number of proposals reached",
                               {"limit": MAX_PROPOSALS_PER_PAIR})
            config, includes = pair.versions[version - 1]
            resolved, prov = self._resolve_with_graph(name, scope, version)
            self._validate_effective(name, scope, req_ref, config)
            self._validate_effective(name, scope, req_ref, resolved)
            summary = self._evaluate_policies(name, pair.scope, version,
                                              resolved, prov)
            if summary["tally"]["errors"] > 0:
                raise ApiError("policy_violation",
                               "proposal violates organization policies",
                               summary)
            if base is None:
                base_config, base_includes, base_resolved = {}, [], {}
            else:
                base_config, base_includes = pair.versions[base - 1]
                base_resolved = self._resolve_version(name, scope, base)
            raw_ops = json_patch(base_config, config)
            res_ops = json_patch(base_resolved, resolved)
            inc = includes_diff(base_includes, includes)
            diffs = {"raw_json_patch": _strip_patch(raw_ops),
                     "resolved_json_patch": _strip_patch(res_ops),
                     "includes_changes": [
                         {k: v for k, v in c.items()
                          if k not in (("name", "scope") if c["op"] == "update"
                                       else ())}
                         for c in inc],
                     "human": human_diff(raw_ops, inc)}
            pid = self.store.next_proposal_id
            self.store.next_proposal_id += 1
            p = Proposal(pid, name, pair.scope, version, base, author, title,
                         description, labels, self._policy(name, scope),
                         _normalize(diffs), req_ref)
            p.policy_summary = summary
            for other_id in pair.proposals:
                other = self.store.proposals[other_id]
                if other.draft_version == version and \
                        other.status not in CLOSED_STATUSES:
                    other.status = "superseded"
                    other.superseded_by = pid
            self.store.proposals[pid] = p
            pair.proposals.append(pid)
            return 201, p.doc()

    def list_proposals(self, name, body):
        scope = require_scope(body)
        status = body.get("status")
        if status is None:
            status = "any"
        if status != "any" and status not in PROPOSAL_STATUSES:
            raise invalid("invalid status filter", field="status")
        with self.store.lock:
            pair = self.store.get(name, scope)
            ids = pair.proposals if pair is not None else []
            docs = [self.store.proposals[i].doc() for i in sorted(ids)
                    if status == "any" or
                    self.store.proposals[i].status == status]
            return 200, {"name": name, "scope": scope, "proposals": docs}

    def _must_proposal(self, pid):
        p = self.store.proposals.get(pid)
        if p is None:
            raise ApiError("not_found", "proposal not found",
                           {"proposal_id": pid})
        return p

    def get_proposal(self, pid, body):
        with self.store.lock:
            return 200, self._must_proposal(pid).doc()

    def review(self, pid, body):
        actor = validate_actor(body.get("actor"))
        decision = body.get("decision")
        if decision not in ("approve", "reject"):
            raise invalid("decision must be 'approve' or 'reject'",
                          field="decision")
        message = body.get("message")
        if message is not None and not isinstance(message, str):
            raise invalid("message must be a string", field="message")
        with self.store.lock:
            p = self._must_proposal(pid)
            if p.status in CLOSED_STATUSES:
                return 200, p.doc()
            allowed = p.quorum.get("allowed_reviewers")
            if allowed is not None and actor not in allowed:
                raise _policy_violation("actor is not an allowed reviewer",
                                        actor=actor)
            if decision == "approve" and actor == p.author and \
                    not p.quorum.get("allow_author_approval"):
                raise _policy_violation("author may not approve own proposal",
                                        actor=actor)
            if actor not in p.reviews and \
                    len(p.reviews) >= MAX_REVIEWS_PER_PROPOSAL:
                raise ApiError("conflict", "maximum number of reviews reached",
                               {"limit": MAX_REVIEWS_PER_PROPOSAL})
            p.reviews[actor] = {"decision": decision, "message": message}
            p.recompute()
            return 200, p.doc()

    def withdraw(self, pid, body):
        actor = validate_actor(body.get("actor"))
        reason = body.get("reason")
        if reason is not None and not isinstance(reason, str):
            raise invalid("reason must be a string", field="reason")
        with self.store.lock:
            p = self._must_proposal(pid)
            if p.status in CLOSED_STATUSES:
                return 200, p.doc()
            if actor != p.author:
                raise _policy_violation("only the author may withdraw",
                                        actor=actor)
            p.status = "withdrawn"
            p.withdraw_reason = reason
            return 200, p.doc()

    def merge(self, pid, body):
        with self.store.lock:
            p = self._must_proposal(pid)
            if p.status in ("withdrawn", "superseded"):
                return 200, p.doc()
            return self._do_merge(p, approval_code="approval_required")

    def _approval_proposal(self, body, name, scope):
        pid = body.get("proposal_id")
        if pid is None:
            raise ApiError("approval_required",
                           "an approved proposal is required", {})
        if isinstance(pid, float) and pid.is_integer():
            pid = int(pid)
        if not is_int(pid) or pid < 1:
            raise invalid("proposal_id must be a positive integer",
                          field="proposal_id")
        p = self.store.proposals.get(pid)
        if p is None or p.name != name or \
                scope_key(p.scope) != scope_key(scope):
            raise ApiError("approval_required",
                           "an approved proposal is required",
                           {"proposal_id": pid})
        return p

    def _do_merge(self, p, approval_code):
        if p.status == "merged":
            return 200, p.merge_result
        if p.status != "approved":
            raise ApiError(approval_code, "proposal is not approved",
                           {"proposal_id": p.pid, "status": p.status})
        pair = self.store.get(p.name, p.scope)
        if pair.active != p.base_version:
            raise ApiError("stale_base",
                           "base_version no longer matches the active version",
                           {"proposal_id": p.pid, "base_version": p.base_version,
                            "active_version": pair.active})
        v = p.draft_version
        if v > len(pair.versions) or v in pair.promoted:
            raise ApiError("not_mergeable", "draft version is no longer a draft",
                           {"proposal_id": p.pid, "version": v})
        try:
            resolved, prov = self._resolve_with_graph(p.name, p.scope, v)
            self._validate_effective(p.name, p.scope, p.schema_ref, resolved)
        except ApiError as e:
            details = {"proposal_id": p.pid, "reason": e.code}
            details.update(e.details)
            raise ApiError("not_mergeable", "merge validation failed: " +
                           e.message, details)
        result = self._evaluate_policies(p.name, pair.scope, v, resolved, prov)
        if result["tally"]["errors"] > 0:
            details = dict(result)
            details["proposal_id"] = p.pid
            details["reason"] = "policy_violation"
            raise ApiError("not_mergeable",
                           "merge blocked by organization policies", details)
        p.policy_summary = result
        previous = pair.active
        pair.active = v
        pair.promoted.add(v)
        p.status = "merged"
        p.merge_result = {"proposal_id": p.pid, "name": p.name,
                          "scope": p.scope, "activated_version": v,
                          "previous_active": previous, "status": "merged",
                          "version": v, "active": True}
        for other_id in pair.proposals:
            other = self.store.proposals[other_id]
            if other is not p and other.status not in CLOSED_STATUSES:
                other.status = "superseded"
                other.superseded_by = p.pid
        return 200, p.merge_result


# --------------------------------------------------------------------------
# Organization guardrails: policy bundles, bindings, evaluation
# --------------------------------------------------------------------------

MAX_BUNDLES = 500
MAX_BUNDLE_VERSIONS = 200
MAX_POLICY_BINDINGS = 5000
MAX_REGO_BYTES = 1024 * 1024
MAX_GRAPH = 2000
MAX_VIOLATIONS = 1000
POLICY_BUDGET_S = 0.5
DEFAULT_GRAPH_KEYS = ["env", "tenant"]
MAX_VIOLATION_LOG = 20000


def _pinvalid(message, **details):
    return ApiError("policy_invalid", message, details)


def _now_rfc3339():
    import datetime
    return datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")


def json_pointer_get(doc, path):
    """Return (found, value) for a JSON pointer."""
    if not isinstance(path, str):
        return False, None
    if path == "":
        return True, doc
    if not path.startswith("/"):
        return False, None
    cur = doc
    for part in path.split("/")[1:]:
        part = part.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return False, None
    return True, cur


def _selector_str(selector):
    return " ".join("%s=%s" % (k, selector[k]) for k in sorted(selector))


def _scope_str(scope):
    return "/".join(str(scope[k]) for k in sorted(scope))


def _selector_matches(selector, name, scope):
    for k, v in selector.items():
        if k in scope:
            if scope[k] != v:
                return False
        elif k == "name":
            if name != v:
                return False
        else:
            return False
    return True


def _tar_bundle(b64):
    import base64
    import binascii
    import io
    import tarfile
    if not isinstance(b64, str):
        raise _pinvalid("tarball_b64 must be a string", field="tarball_b64")
    try:
        raw = base64.b64decode(b64, validate=False)
    except (binascii.Error, ValueError):
        raise _pinvalid("tarball_b64 is not valid base64", reason="bad_tarball")
    modules, data, total = {}, {}, 0
    try:
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:*") as tf:
            for m in tf.getmembers():
                if m.isdir():
                    continue
                if not m.isfile():
                    raise _pinvalid("bundle contains non-regular files",
                                    reason="bad_tarball", member=m.name)
                name = m.name
                while name.startswith("./"):
                    name = name[2:]
                parts = [p for p in name.split("/") if p not in ("", ".")]
                if name.startswith("/") or ".." in parts:
                    raise _pinvalid("bundle paths must be relative",
                                    reason="bad_tarball", member=m.name)
                total += m.size
                if total > 4 * MAX_REGO_BYTES:
                    raise ApiError("too_large", "bundle exceeds size limits",
                                   {"limit": MAX_REGO_BYTES})
                content = tf.extractfile(m).read()
                base = parts[-1] if parts else ""
                if base.endswith(".rego"):
                    try:
                        modules["/".join(parts)] = content.decode("utf-8")
                    except UnicodeDecodeError:
                        raise _pinvalid("rego module is not UTF-8",
                                        reason="bad_tarball", member=m.name)
                elif base == "data.json":
                    try:
                        doc = json.loads(content.decode("utf-8"))
                    except (UnicodeDecodeError, ValueError):
                        raise _pinvalid("data.json is not valid JSON",
                                        reason="bad_tarball", member=m.name)
                    node = data
                    for p in parts[:-1]:
                        node = node.setdefault(p, {})
                        if not isinstance(node, dict):
                            raise _pinvalid("conflicting data paths",
                                            reason="bad_tarball")
                    if parts[:-1]:
                        if not isinstance(doc, dict):
                            node_parent = data
                            for p in parts[:-2]:
                                node_parent = node_parent[p]
                            node_parent[parts[-2]] = doc
                            continue
                    if not isinstance(doc, dict):
                        raise _pinvalid("root data.json must be an object",
                                        reason="bad_tarball")
                    node.update(doc)
    except tarfile.TarError as exc:
        raise _pinvalid("tarball could not be read: %s" % exc,
                        reason="bad_tarball")
    except (EOFError, OSError) as exc:
        raise _pinvalid("tarball could not be read: %s" % exc,
                        reason="bad_tarball")
    return modules, data


_SAMPLE_INPUT = {"target": {"name": "", "scope": {}, "version_used": None,
                            "resolved_config": {}, "resolution_graph": [],
                            "provenance": []},
                 "graph": {"by_name": {}, "configs": []},
                 "now": "1970-01-01T00:00:00Z"}


class GuardrailMixin:
    # ------------------------------------------------------------- bundles
    def create_bundle(self, bname, body):
        validate_name(bname)
        meta = body.get("metadata")
        if meta is None:
            meta = {}
        if not isinstance(meta, dict):
            raise invalid("metadata must be an object", field="metadata")
        has_mod = body.get("rego_modules") is not None
        has_tar = body.get("tarball_b64") is not None
        if has_mod and has_tar:
            raise _pinvalid("provide either rego_modules or tarball_b64, not both",
                            reason="ambiguous_bundle")
        if not has_mod and not has_tar:
            raise _pinvalid("rego_modules or tarball_b64 is required",
                            reason="empty_bundle")
        if has_mod:
            modules = body["rego_modules"]
            if not isinstance(modules, dict):
                raise _pinvalid("rego_modules must be an object of filename to source",
                                field="rego_modules")
            for k, v in modules.items():
                if not isinstance(v, str):
                    raise _pinvalid("rego module sources must be strings",
                                    field="rego_modules/" + k)
            data = body.get("data")
            if data is None:
                data = {}
            if not isinstance(data, dict):
                raise _pinvalid("data must be an object", field="data")
        else:
            modules, data = _tar_bundle(body["tarball_b64"])
            extra = body.get("data")
            if isinstance(extra, dict):
                data = dict(data, **extra)
        size = sum(len(k.encode("utf-8")) + len(v.encode("utf-8"))
                   for k, v in modules.items())
        if size > MAX_REGO_BYTES:
            raise ApiError("too_large", "rego_modules exceed 1 MiB",
                           {"limit": MAX_REGO_BYTES})
        if not modules:
            raise _pinvalid("bundle contains no rego modules",
                            reason="missing_entrypoint",
                            entrypoints=["data.guardrails.deny",
                                         "data.guardrails.warn"])
        data = _normalize(data)
        policy = self._compile_bundle(modules, data)
        with self.store.lock:
            versions = self.store.bundles.get(bname)
            if versions is None:
                if len(self.store.bundles) >= MAX_BUNDLES:
                    raise ApiError("policy_conflict", "maximum number of bundles reached",
                                   {"limit": MAX_BUNDLES})
                versions = self.store.bundles[bname] = []
            if len(versions) >= MAX_BUNDLE_VERSIONS:
                raise ApiError("policy_conflict",
                               "maximum number of bundle versions reached",
                               {"limit": MAX_BUNDLE_VERSIONS,
                                "bundle_name": bname})
            v = len(versions) + 1
            versions.append({"version": v, "rego_modules": dict(modules),
                             "data": data, "metadata": _normalize(meta),
                             "policy": policy, "created_at": _now_rfc3339()})
            return 201, {"bundle_name": bname, "version": v}

    @staticmethod
    def _compile_bundle(modules, data):
        try:
            policy = rego_engine.Policy(modules, data)
        except rego_engine.RegoCompileError as exc:
            raise _pinvalid("bundle could not be compiled: %s" % exc,
                            reason="compile_error", error=str(exc))
        except RecursionError:
            raise _pinvalid("bundle nesting too deep", reason="compile_error")
        missing = [e for e in ("deny", "warn")
                   if not policy.has_rule(("guardrails", e))]
        if missing:
            raise _pinvalid("bundle is missing required entrypoints",
                            reason="missing_entrypoint",
                            entrypoints=["data.guardrails." + e for e in missing])
        for e in ("deny", "warn"):
            kind = policy.rule_kind(("guardrails", e))
            if kind in ("func", "object"):
                raise _pinvalid("entrypoint data.guardrails.%s must evaluate to an array" % e,
                                reason="entrypoint_not_array",
                                entrypoint="data.guardrails." + e)
            if kind == "complete":
                import time as _t
                try:
                    val = policy.evaluate(("guardrails", e), _SAMPLE_INPUT,
                                          _t.monotonic() + 0.2)
                except Exception:
                    continue
                if not isinstance(val, (list, rego_engine.RegoSet)):
                    raise _pinvalid("entrypoint data.guardrails.%s must evaluate to an array" % e,
                                    reason="entrypoint_not_array",
                                    entrypoint="data.guardrails." + e)
        return policy

    def _must_bundle(self, bname, version=None):
        versions = self.store.bundles.get(bname)
        if not versions:
            raise ApiError("policy_not_found", "policy bundle not found",
                           {"bundle_name": bname})
        if version is None:
            return versions[-1]
        if version < 1 or version > len(versions):
            raise ApiError("policy_not_found", "policy bundle version not found",
                           {"bundle_name": bname, "version": version})
        return versions[version - 1]

    def list_bundle_versions(self, bname, body):
        validate_name(bname)
        with self.store.lock:
            self._must_bundle(bname)
            out = [{"version": b["version"], "metadata": b["metadata"],
                    "modules": sorted(b["rego_modules"]),
                    "created_at": b["created_at"]}
                   for b in self.store.bundles[bname]]
            return 200, {"bundle_name": bname, "versions": out}

    def get_bundle_version(self, bname, version, body):
        validate_name(bname)
        with self.store.lock:
            b = self._must_bundle(bname, version)
            return 200, {"bundle_name": bname, "version": b["version"],
                         "rego_modules": b["rego_modules"], "data": b["data"],
                         "metadata": b["metadata"],
                         "created_at": b["created_at"]}

    # ------------------------------------------------------------- bindings
    def create_policy_binding(self, body):
        bref = body.get("bundle")
        if not isinstance(bref, dict):
            raise invalid("bundle must be an object", field="bundle")
        bname = bref.get("name")
        if not isinstance(bname, str) or bname == "":
            raise invalid("bundle.name must be a non-empty string",
                          field="bundle/name")
        bver = bref.get("version")
        if isinstance(bver, float) and bver.is_integer():
            bver = int(bver)
        if bver is not None and (not is_int(bver) or bver < 1):
            raise invalid("bundle.version must be a positive integer",
                          field="bundle/version")
        selector = body.get("selector")
        if not isinstance(selector, dict) or not selector:
            raise invalid("selector must be a non-empty object", field="selector")
        for k, v in selector.items():
            if not isinstance(v, str):
                raise invalid("selector values must be strings",
                              field="selector/" + k)
        gk = body.get("graph_keys")
        if gk is None:
            gk = list(DEFAULT_GRAPH_KEYS)
        if not isinstance(gk, list) or any(not isinstance(k, str) or k == ""
                                           for k in gk):
            raise invalid("graph_keys must be an array of strings",
                          field="graph_keys")
        if len(set(gk)) != len(gk):
            raise invalid("graph_keys must not contain duplicates",
                          field="graph_keys")
        priority = body.get("priority", 0)
        if priority is None:
            priority = 0
        if isinstance(priority, float) and priority.is_integer():
            priority = int(priority)
        if not is_int(priority):
            raise invalid("priority must be an integer", field="priority")
        with self.store.lock:
            bundle = self._must_bundle(bname, bver)
            bver = bundle["version"]
            for other in self.store.policy_bindings.values():
                if other["bundle"]["name"] == bname and \
                        other["bundle"]["version"] == bver and \
                        other["priority"] == priority and \
                        scope_key(other["selector"]) == scope_key(selector):
                    raise ApiError("policy_conflict",
                                   "duplicate binding for bundle, selector and priority",
                                   {"binding_id": other["binding_id"]})
            if len(self.store.policy_bindings) >= MAX_POLICY_BINDINGS:
                raise ApiError("policy_conflict", "maximum number of bindings reached",
                               {"limit": MAX_POLICY_BINDINGS})
            bid = self.store.next_policy_binding_id
            self.store.next_policy_binding_id += 1
            binding = {"binding_id": bid,
                       "bundle": {"name": bname, "version": bver},
                       "selector": dict(selector), "graph_keys": list(gk),
                       "priority": priority}
            self.store.policy_bindings[bid] = binding
            return 201, dict(binding)

    def list_policy_bindings(self, body):
        with self.store.lock:
            items = sorted(self.store.policy_bindings.values(),
                           key=self._binding_sort_key)
            return 200, {"bindings": items}

    def _must_policy_binding(self, seg):
        try:
            bid = int(seg)
        except ValueError:
            bid = None
        b = self.store.policy_bindings.get(bid)
        if b is None:
            raise ApiError("policy_not_found", "policy binding not found",
                           {"binding_id": seg})
        return b

    def get_policy_binding(self, seg, body):
        with self.store.lock:
            return 200, dict(self._must_policy_binding(seg))

    def delete_policy_binding(self, seg, body):
        with self.store.lock:
            b = self._must_policy_binding(seg)
            del self.store.policy_bindings[b["binding_id"]]
            out = dict(b)
            out["deleted"] = True
            return 200, out

    @staticmethod
    def _binding_sort_key(b):
        return (-b["priority"], b["bundle"]["name"], b["bundle"]["version"],
                scope_key(b["selector"]), b["binding_id"])

    def _matching_bindings(self, name, scope):
        out = [b for b in self.store.policy_bindings.values()
               if _selector_matches(b["selector"], name, scope)]
        out.sort(key=self._binding_sort_key)
        return out

    @staticmethod
    def _stack_entry(b):
        return {"bundle": dict(b["bundle"]), "selector": b["selector"],
                "graph_keys": b["graph_keys"], "priority": b["priority"]}

    def policy_stack(self, body):
        name = body.get("name")
        validate_name(name)
        scope = require_scope(body)
        with self.store.lock:
            stack = [self._stack_entry(b)
                     for b in self._matching_bindings(name, scope)]
            return 200, {"name": name, "scope": scope, "policy_stack": stack}

    # ------------------------------------------------------------- engine
    def _resolve_with_graph(self, name, scope, version):
        pair = self.store.get(name, scope)
        config, includes = pair.versions[version - 1]
        resolver = Resolver(self.store)
        resolved = resolver.resolve_node(name, scope, version, config, includes)
        return resolved, resolver.graph

    def _build_graph(self, target, graph_keys, include_graph, cache):
        tkey = (target["name"], scope_key(target["scope"]))
        members = []
        truncated = False
        if include_graph:
            for (pname, skey), pair in self.store.pairs.items():
                if (pname, skey) == tkey:
                    continue
                if pair.active is None:
                    continue
                if any(pair.scope.get(k) != target["scope"].get(k)
                       for k in graph_keys):
                    continue
                members.append((pname, skey, pair))
            members.sort(key=lambda m: (m[0], m[1]))
        entries = []
        for pname, skey, pair in members:
            ck = (pname, skey, pair.active)
            if ck not in cache:
                try:
                    res, _ = self._resolve_with_graph(pname, pair.scope, pair.active)
                    cache[ck] = {"name": pname, "scope": pair.scope,
                                 "version_used": pair.active,
                                 "resolved_config": res}
                except (ApiError, RecursionError):
                    cache[ck] = None
            if cache[ck] is not None:
                entries.append(cache[ck])
        tentry = {"name": target["name"], "scope": target["scope"],
                  "version_used": target["version_used"],
                  "resolved_config": target["resolved_config"]}
        entries.append(tentry)
        entries.sort(key=lambda e: (e["name"], scope_key(e["scope"])))
        if len(entries) > MAX_GRAPH:
            truncated = True
            entries = entries[:MAX_GRAPH]
            if tentry not in entries:
                entries[-1] = tentry
                entries.sort(key=lambda e: (e["name"], scope_key(e["scope"])))
        by_name = {}
        for e in entries:
            if e["name"] == target["name"]:
                continue
            by_name.setdefault(e["name"], e)
        by_name[target["name"]] = tentry
        by_name = {k: by_name[k] for k in sorted(by_name)}
        return {"by_name": by_name, "configs": entries}, truncated

    def _convert_violation(self, raw, severity, bundle_ref, target, graph):
        if isinstance(raw, dict):
            rid = raw.get("id", raw.get("rule_id", ""))
            msg = raw.get("message", raw.get("msg", ""))
            path = raw.get("path", "")
            tname = raw.get("target", target["name"])
            evidence = raw.get("evidence")
        else:
            rid, msg, path, tname, evidence = "", raw, "", target["name"], None
        rid = rid if isinstance(rid, str) else compact_json(rego_engine.to_json(rid))
        msg = msg if isinstance(msg, str) else compact_json(rego_engine.to_json(msg))
        path = path if isinstance(path, str) else ""
        ident = None
        if isinstance(tname, dict):
            tscope = tname.get("scope")
            tname = tname.get("name")
            for e in graph["configs"]:
                if e["name"] == tname and isinstance(tscope, dict) and \
                        scope_key(e["scope"]) == scope_key(tscope):
                    ident = e
        if not isinstance(tname, str):
            tname = target["name"]
        if ident is None:
            if tname == target["name"]:
                ident = target
            else:
                ident = graph["by_name"].get(tname)
        if ident is None:
            tobj = {"name": tname, "scope": target["scope"], "version_used": None}
            resolved = None
        else:
            tobj = {"name": ident["name"], "scope": ident["scope"],
                    "version_used": ident["version_used"]}
            resolved = ident["resolved_config"]
        evidence = dict(rego_engine.to_json(evidence)) \
            if isinstance(evidence, dict) else {}
        if isinstance(raw, dict):
            for k in ("actual", "expected"):
                if k in raw and k not in evidence:
                    evidence[k] = rego_engine.to_json(raw[k])
        if "actual" not in evidence and resolved is not None and path:
            found, val = json_pointer_get(resolved, path)
            evidence["actual"] = val if found else None
        return {"policy": dict(bundle_ref), "target": tobj, "rule_id": rid,
                "severity": severity, "path": path, "message": msg,
                "evidence": evidence}

    @staticmethod
    def _violation_sort_key(v):
        return (v["target"]["name"], v["policy"]["name"], v["policy"]["version"],
                v["rule_id"], v["path"], v["severity"], v["message"],
                scope_key(v["target"]["scope"]), compact_json(v["evidence"]))

    def _finish_result(self, stack, violations, graph_truncated):
        seen, uniq = set(), []
        for v in violations:
            k = compact_json(v)
            if k not in seen:
                seen.add(k)
                uniq.append(v)
        uniq.sort(key=self._violation_sort_key)
        result = {"policy_stack": stack}
        if len(uniq) > MAX_VIOLATIONS:
            uniq = uniq[:MAX_VIOLATIONS]
            result["truncated"] = True
        result["violations"] = uniq
        result["tally"] = {
            "errors": sum(1 for v in uniq if v["severity"] == "error"),
            "warnings": sum(1 for v in uniq if v["severity"] == "warn")}
        if graph_truncated:
            result["details"] = {"graph_truncated": True}
        return result

    def _evaluate_policies(self, name, scope, version_used, resolved, provenance,
                           include_graph=True):
        import time as _t
        bindings = self._matching_bindings(name, scope)
        stack = [self._stack_entry(b) for b in bindings]
        target = {"name": name, "scope": scope, "version_used": version_used,
                  "resolved_config": resolved}
        violations = []
        graph_truncated = False
        remaining = POLICY_BUDGET_S
        cache = {}
        graphs = {}
        now = _now_rfc3339()
        for b in bindings:
            bundle = self._must_bundle(b["bundle"]["name"], b["bundle"]["version"])
            gk = tuple(b["graph_keys"])
            if gk not in graphs:
                graphs[gk] = self._build_graph(target, gk, include_graph, cache)
            graph, trunc = graphs[gk]
            graph_truncated = graph_truncated or trunc
            inp = {"target": {"name": name, "scope": scope,
                              "version_used": version_used,
                              "resolved_config": resolved,
                              "resolution_graph": provenance,
                              "provenance": provenance},
                   "graph": graph, "now": now}
            policy = bundle["policy"]
            for entry, severity in (("deny", "error"), ("warn", "warn")):
                start = _t.monotonic()
                try:
                    val = policy.evaluate(("guardrails", entry), inp,
                                          start + remaining)
                except rego_engine.Undefined:
                    val = []
                except rego_engine.RegoTimeout:
                    partial = self._finish_result(stack, violations,
                                                  graph_truncated)
                    partial["partial"] = True
                    raise ApiError("evaluation_timeout",
                                   "policy evaluation exceeded the 500 ms budget",
                                   partial)
                except (rego_engine.RegoEvalError, RecursionError) as exc:
                    raise ApiError("policy_invalid",
                                   "policy evaluation failed: %s" % exc,
                                   {"bundle": dict(b["bundle"]),
                                    "reason": "evaluation_error"})
                remaining -= _t.monotonic() - start
                if isinstance(val, rego_engine.RegoSet):
                    items = val.values()
                elif isinstance(val, list):
                    items = val
                else:
                    raise ApiError("policy_invalid",
                                   "entrypoint data.guardrails.%s did not evaluate to an array" % entry,
                                   {"bundle": dict(b["bundle"]),
                                    "reason": "entrypoint_not_array"})
                for raw in items:
                    violations.append(self._convert_violation(
                        raw, severity, b["bundle"], target, graph))
                if remaining <= 0:
                    partial = self._finish_result(stack, violations,
                                                  graph_truncated)
                    partial["partial"] = True
                    raise ApiError("evaluation_timeout",
                                   "policy evaluation exceeded the 500 ms budget",
                                   partial)
        result = self._finish_result(stack, violations, graph_truncated)
        self._log_violations(result, resolved)
        return result

    def _log_violations(self, result, resolved):
        log = self.store.violation_log
        for v in result["violations"]:
            key = (v["policy"]["name"], v["policy"]["version"], v["target"]["name"],
                   scope_key(v["target"]["scope"]), v["rule_id"], v["path"])
            log.pop(key, None)
            log[key] = v
        while len(log) > MAX_VIOLATION_LOG:
            log.pop(next(iter(log)))

    # ------------------------------------------------------------- endpoints
    def evaluate_policies(self, body):
        name = body.get("name")
        validate_name(name)
        scope = require_scope(body)
        version = body.get("version")
        if isinstance(version, float) and version.is_integer():
            version = int(version)
        if version is not None and (not is_int(version) or version < 1):
            raise invalid("version must be a positive integer", field="version")
        include_graph = body.get("include_graph", True)
        if include_graph is None:
            include_graph = True
        if not isinstance(include_graph, bool):
            raise invalid("include_graph must be a boolean", field="include_graph")
        with self.store.lock:
            pair = self.store.must_get(name, scope)
            v = pair.active if version is None else version
            if v is None:
                raise ApiError("not_found", "no active version",
                               {"name": name, "scope": scope})
            if v > len(pair.versions):
                raise ApiError("not_found", "version not found",
                               {"name": name, "scope": scope, "version": v})
            resolved, prov = self._resolve_with_graph(name, pair.scope, v)
            self._validate_effective(name, scope, None, resolved)
            return 200, self._evaluate_policies(name, pair.scope, v, resolved,
                                                prov, include_graph)

    def explain_violation(self, body):
        viol = body.get("violation")
        if not isinstance(viol, dict):
            raise invalid("violation must be an object", field="violation")
        pref = viol.get("policy")
        if not isinstance(pref, dict) or not isinstance(pref.get("name"), str):
            raise invalid("violation.policy must be an object with a name",
                          field="violation/policy")
        pver = pref.get("version")
        if isinstance(pver, float) and pver.is_integer():
            pver = int(pver)
        if pver is not None and (not is_int(pver) or pver < 1):
            raise invalid("violation.policy.version must be a positive integer",
                          field="violation/policy/version")
        tref = viol.get("target")
        if not isinstance(tref, dict):
            raise invalid("violation.target must be an object",
                          field="violation/target")
        tname = tref.get("name")
        validate_name(tname)
        tscope = validate_scope(tref.get("scope", {}), "violation/target/scope")
        tver = tref.get("version_used", tref.get("version"))
        if tver is not None and (not is_int(tver) or tver < 1):
            raise invalid("violation.target.version_used must be a positive integer",
                          field="violation/target/version_used")
        rule_id = viol.get("rule_id")
        if not isinstance(rule_id, str):
            raise invalid("violation.rule_id must be a string",
                          field="violation/rule_id")
        path = viol.get("path", "")
        if path is None:
            path = ""
        if not isinstance(path, str):
            raise invalid("violation.path must be a string", field="violation/path")
        with self.store.lock:
            bundle = self._must_bundle(pref["name"], pver)
            pver = bundle["version"]
            bindings = [b for b in self._matching_bindings(tname, tscope)
                        if b["bundle"]["name"] == pref["name"] and
                        b["bundle"]["version"] == pver]
            lines = []
            if bindings:
                lines.append("Selector matched: " +
                             _selector_str(bindings[0]["selector"]))
            else:
                lines.append("Selector matched: (none)")
            found = None
            resolved = None
            pair = self.store.get(tname, tscope)
            key = (pref["name"], pver, tname, scope_key(tscope), rule_id, path)
            if tver is None and key in self.store.violation_log:
                found = self.store.violation_log[key]
                tver = found["target"]["version_used"]
            if pair is not None and pair.versions:
                v = tver if tver is not None else pair.active
                if v is not None and v <= len(pair.versions):
                    try:
                        resolved, prov = self._resolve_with_graph(
                            tname, pair.scope, v)
                    except ApiError:
                        resolved = None
                    if resolved is not None and found is None:
                        found = self._explain_eval(bundle, bindings, tname,
                                                   pair.scope, v, resolved,
                                                   prov, rule_id, path)
            if resolved is not None:
                ok, val = json_pointer_get(resolved, path)
                shown = compact_json(val) if ok else "undefined"
            elif found is not None and "actual" in found["evidence"]:
                shown = compact_json(found["evidence"]["actual"])
            else:
                shown = "undefined"
            lines.append("Resolved %s@%s %s = %s" % (tname, _scope_str(tscope),
                                                     path, shown))
            custom = None
            ex = bundle["data"].get("explain") if isinstance(bundle["data"], dict) \
                else None
            if isinstance(ex, dict) and rule_id in ex:
                custom = ex[rule_id]
            if isinstance(custom, str):
                lines.append(custom)
            elif isinstance(custom, list) and all(isinstance(c, str) for c in custom):
                lines.extend(custom)
            elif found is not None and "expected" in found["evidence"]:
                cond = _selector_str(bindings[0]["selector"]) if bindings else \
                    _selector_str(tscope)
                lines.append("Rule %s expects %s when %s" % (
                    rule_id, compact_json(found["evidence"]["expected"]), cond))
            elif found is not None:
                lines.append("Rule %s: %s" % (rule_id, found["message"]))
            else:
                lines.append("Rule %s did not fire" % rule_id)
            if found is None:
                lines.append("Decision: ALLOW")
            elif found["severity"] == "error":
                lines.append("Decision: DENY (error)")
            else:
                lines.append("Decision: WARN (warn)")
            return 200, {"explain": lines}

    def _explain_eval(self, bundle, bindings, name, scope, version, resolved,
                      prov, rule_id, path):
        import time as _t
        gk = tuple(bindings[0]["graph_keys"]) if bindings else \
            tuple(DEFAULT_GRAPH_KEYS)
        target = {"name": name, "scope": scope, "version_used": version,
                  "resolved_config": resolved}
        graph, _ = self._build_graph(target, gk, True, {})
        inp = {"target": {"name": name, "scope": scope, "version_used": version,
                          "resolved_config": resolved,
                          "resolution_graph": prov, "provenance": prov},
               "graph": graph, "now": _now_rfc3339()}
        bref = {"name": bundle_name_of(self.store, bundle),
                "version": bundle["version"]}
        for entry, severity in (("deny", "error"), ("warn", "warn")):
            try:
                val = bundle["policy"].evaluate(("guardrails", entry), inp,
                                                _t.monotonic() + POLICY_BUDGET_S)
            except Exception:
                continue
            items = val.values() if isinstance(val, rego_engine.RegoSet) else \
                (val if isinstance(val, list) else [])
            for raw in items:
                v = self._convert_violation(raw, severity, bref, target, graph)
                if v["rule_id"] == rule_id and v["path"] == path and \
                        v["target"]["name"] == name:
                    return v
        return None


def bundle_name_of(store, bundle):
    for name, versions in store.bundles.items():
        if any(b is bundle for b in versions):
            return name
    return ""



# --------------------------------------------------------------------------
# Handlers
# --------------------------------------------------------------------------

class Service(WorkflowMixin, GuardrailMixin):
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
        has_raw = "raw_config" in body and body["raw_config"] is not None
        has_includes = "includes" in body and body["includes"] is not None
        if has_config and has_raw:
            raise invalid("provide either config or raw_config, not both",
                          field="raw_config")
        if has_config and not isinstance(body["config"], dict):
            raise invalid("config must be a JSON object", field="config")
        parsed_config = None
        if has_raw:
            parsed_config = parse_raw(body["raw_config"], body.get("raw_format"),
                                      "raw_config", ("json", "yaml", "toml"),
                                      "raw config")
            if not isinstance(parsed_config, dict):
                raise _unprocessable("parsed config must be a JSON object",
                                     reason="not_an_object",
                                     field="raw_config")
            has_config = True
        elif has_config:
            parsed_config = _normalize(body["config"])
        if has_includes:
            includes = validate_includes(body["includes"])
        req_ref = parse_schema_ref(body)
        with self.store.lock:
            key = (name, scope_key(scope))
            pair = self.store.pairs.get(key)
            active = None
            if pair is not None and pair.active is not None:
                active = pair.versions[pair.active - 1]
            if has_config:
                config = parsed_config
            elif inherits and active is not None:
                config = active[0]
            elif inherits:
                config = {}
            else:
                raise invalid("config is required", field="config")
            if not has_includes:
                includes = list(active[1]) if (inherits and active is not None) else []
            self._validate_effective(name, scope, req_ref, config)
            if pair is None:
                pair = ConfigPair(name, scope)
                self.store.pairs[key] = pair
            if len(pair.versions) >= MAX_VERSIONS:
                raise ApiError("conflict", "maximum number of versions reached",
                               {"limit": MAX_VERSIONS})
            pair.versions.append((config, includes))
            v = len(pair.versions)
            return 201, self._summary(pair, v)

    @staticmethod
    def _vstatus(pair, v):
        if pair.active == v:
            return "active"
        if v in pair.promoted:
            return "inactive"
        return "draft"

    @classmethod
    def _summary(cls, pair, v):
        return {"name": pair.name, "scope": pair.scope, "version": v,
                "active": pair.active == v, "status": cls._vstatus(pair, v)}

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
                                       "active": pair.active == i + 1,
                                       "status": self._vstatus(pair, i + 1)}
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
            p = self._approval_proposal(body, name, scope)
            if p.draft_version != version:
                raise ApiError("approval_required",
                               "proposal does not reference this version",
                               {"proposal_id": p.pid, "version": version})
            return self._do_merge(p, approval_code="approval_required")

    def rollback(self, name, body):
        scope = require_scope(body)
        to_version = body.get("to_version")
        if not is_int(to_version) or to_version < 1:
            raise invalid("to_version must be a positive integer", field="to_version")
        with self.store.lock:
            pair = self.store.must_get(name, scope)
            p = self._approval_proposal(body, name, scope)
            if p.draft_version != to_version:
                raise ApiError("approval_required",
                               "proposal does not reference the rollback target",
                               {"proposal_id": p.pid, "to_version": to_version})
            if p.status != "merged" and to_version > len(pair.versions):
                raise ApiError("conflict", "version does not exist for this config",
                               {"name": name, "scope": scope,
                                "to_version": to_version})
            return self._do_merge(p, approval_code="approval_required")

    def resolve(self, name, body):
        scope = require_scope(body)
        version = body.get("version")
        if version is not None and (not is_int(version) or version < 1):
            raise invalid("version must be a positive integer", field="version")
        dry_run = body.get("dry_run", False)
        if not isinstance(dry_run, bool):
            raise invalid("dry_run must be a boolean", field="dry_run")
        req_ref = parse_schema_ref(body)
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
                return 200, self._with_validation(
                    name, scope, req_ref, resolved,
                    {"name": name, "scope": scope, "version_used": None,
                     "resolved_config": resolved,
                     "resolution_graph": resolver.graph})
            pair = self.store.get(name, scope)
            if pair is None or not pair.versions or (
                    version is None and pair.active is None):
                if dry_run:
                    return 200, self._with_validation(
                        name, scope, req_ref, {},
                        {"name": name, "scope": scope, "version_used": None,
                         "resolved_config": {}, "resolution_graph": []})
                raise ApiError("not_found", "config not found",
                               {"name": name, "scope": scope})
            v = pair.active if version is None else version
            if v > len(pair.versions):
                raise ApiError("not_found", "version not found",
                               {"name": name, "scope": scope, "version": v})
            config, includes = pair.versions[v - 1]
            resolved = resolver.resolve_node(name, scope, v, config, includes)
            return 200, self._with_validation(
                name, scope, req_ref, resolved,
                {"name": name, "scope": pair.scope, "version_used": v,
                 "resolved_config": resolved,
                 "resolution_graph": resolver.graph})

    # ---------------------------------------------------------------- schemas

    def _schema_lookup(self, ref):
        """ref = (schema_name, version or None) -> (name, version, validator)."""
        sname, sver = ref
        versions = self.store.schemas.get(sname)
        if not versions:
            raise ApiError("not_found", "schema not found", {"schema_name": sname})
        if sver is None:
            sver = len(versions)
        if sver > len(versions):
            raise ApiError("conflict", "schema version does not exist",
                           {"schema_name": sname, "version": sver})
        return sname, sver, versions[sver - 1][1]

    def _effective(self, name, scope, req_ref):
        if req_ref is not None:
            return self._schema_lookup(req_ref)
        bound = self.store.bindings.get((name, scope_key(scope)))
        if bound is None:
            return None
        return self._schema_lookup(bound)

    def _validate_effective(self, name, scope, req_ref, instance):
        eff = self._effective(name, scope, req_ref)
        if eff is None:
            return None
        sname, sver, validator = eff
        ref = {"name": sname, "version": sver}
        validate_against(validator, instance, ref)
        return ref

    def _with_validation(self, name, scope, req_ref, instance, payload):
        ref = self._validate_effective(name, scope, req_ref, instance)
        if ref is not None:
            payload["validated_against"] = ref
        return payload

    def create_schema(self, sname, body):
        validate_name(sname)
        has_schema = "schema" in body
        has_raw = "raw_schema" in body and body["raw_schema"] is not None
        if has_schema and has_raw:
            raise invalid("provide either schema or raw_schema, not both",
                          field="raw_schema")
        if has_raw:
            raw = body["raw_schema"]
            if isinstance(raw, str) and len(raw.encode("utf-8")) > MAX_BODY_BYTES:
                raise ApiError("too_large", "raw schema exceeds 1 MiB",
                               {"limit": MAX_BODY_BYTES})
            try:
                schema = parse_raw(raw, body.get("raw_format"), "raw_schema",
                                   ("json", "yaml"), "raw schema")
            except ApiError as e:
                if e.code == "unprocessable":
                    e.details.setdefault("field", "raw_schema")
                    raise ApiError("schema_invalid",
                                   "raw schema could not be parsed: " + e.message,
                                   e.details)
                raise
        elif has_schema:
            schema = _normalize(body["schema"])
        else:
            raise invalid("schema or raw_schema is required", field="schema")
        validator = check_schema(schema)
        with self.store.lock:
            versions = self.store.schemas.setdefault(sname, [])
            if len(versions) >= MAX_SCHEMA_VERSIONS:
                raise ApiError("conflict", "maximum number of schema versions reached",
                               {"limit": MAX_SCHEMA_VERSIONS})
            versions.append((schema, validator))
            return 201, {"name": sname, "version": len(versions)}

    def list_schema_versions(self, sname):
        with self.store.lock:
            versions = self.store.schemas.get(sname)
            if not versions:
                raise ApiError("not_found", "schema not found",
                               {"schema_name": sname})
            return 200, {"name": sname,
                         "versions": [{"version": i + 1}
                                      for i in range(len(versions))]}

    def get_schema(self, sname, version):
        with self.store.lock:
            versions = self.store.schemas.get(sname)
            if not versions:
                raise ApiError("not_found", "schema not found",
                               {"schema_name": sname})
            if version > len(versions):
                raise ApiError("not_found", "schema version not found",
                               {"schema_name": sname, "version": version})
            return 200, {"name": sname, "version": version,
                         "schema": versions[version - 1][0]}

    def bind(self, name, body):
        scope = require_scope(body)
        if body.get("schema_ref") is None:
            raise invalid("schema_ref is required", field="schema_ref")
        ref = parse_schema_ref(body)
        with self.store.lock:
            sname, sver, _ = self._schema_lookup(ref)
            self.store.bindings[(name, scope_key(scope))] = (sname, sver)
            return 200, {"name": name, "scope": scope,
                         "schema_ref": {"name": sname, "version": sver},
                         "active": True}

    def get_binding(self, name, body):
        scope = require_scope(body)
        with self.store.lock:
            bound = self.store.bindings.get((name, scope_key(scope)))
            if bound is None:
                raise ApiError("not_found", "no schema bound",
                               {"name": name, "scope": scope})
            return 200, {"name": name, "scope": scope,
                         "schema_ref": {"name": bound[0], "version": bound[1]}}

    def validate(self, name, body):
        scope = require_scope(body)
        version = body.get("version")
        if version is not None and (not is_int(version) or version < 1):
            raise invalid("version must be a positive integer", field="version")
        mode = body.get("mode")
        if mode is None:
            mode = "resolved"
        if mode not in ("stored", "resolved"):
            raise invalid("mode must be 'stored' or 'resolved'", field="mode")
        req_ref = parse_schema_ref(body)
        with self.store.lock:
            pair = self.store.must_get(name, scope)
            v = pair.active if version is None else version
            if v is None:
                raise ApiError("not_found", "no active version",
                               {"name": name, "scope": scope})
            if v > len(pair.versions):
                raise ApiError("not_found", "version not found",
                               {"name": name, "scope": scope, "version": v})
            eff = self._effective(name, scope, req_ref)
            if eff is None:
                raise ApiError("schema_not_bound",
                               "no schema bound to this config",
                               {"name": name, "scope": scope})
            sname, sver, validator = eff
            config, includes = pair.versions[v - 1]
            if mode == "resolved":
                instance = Resolver(self.store).resolve_node(
                    name, scope, v, config, includes)
            else:
                instance = config
            ref = {"name": sname, "version": sver}
            validate_against(validator, instance, ref)
            return 200, {"name": name, "scope": pair.scope, "version_used": v,
                         "mode": mode, "valid": True, "validated_against": ref}


ACTIONS = ("versions", "active", "rollback", "resolve", "bind", "validate",
           "policy")
PROPOSAL_ACTIONS = ("get", "review", "merge", "withdraw")


def route(service, method, path, body_fn):
    """Return (status, payload). body_fn() returns (parsed_body, raw)."""
    if path == "/healthz":
        if method not in ("GET", "HEAD"):
            raise ApiError("method_not_allowed", "method not allowed")
        return 200, {"ok": True}
    if path.startswith("/v1/policies/") or path == "/v1/policies":
        if method != "POST":
            raise ApiError("method_not_allowed", "method not allowed",
                           {"method": method})
        b = body_fn()[0]
        if not isinstance(b, dict):
            raise invalid("request body must be a JSON object")
        return route_policies(service, path[len("/v1/policies/"):], b, path)
    prefix = "/v1/configs/"
    sprefix = "/v1/schemas/"
    pprefix = "/v1/proposals/"
    if path.startswith(pprefix):
        rest = path[len(pprefix):]
    elif path.startswith(sprefix):
        rest = path[len(sprefix):]
    elif path.startswith(prefix):
        rest = path[len(prefix):]
    else:
        raise ApiError("not_found", "route not found", {"path": path})
    if method != "POST":
        raise ApiError("method_not_allowed", "method not allowed",
                       {"method": method})

    def body():
        parsed, raw = body_fn()
        if not isinstance(parsed, dict):
            raise invalid("request body must be a JSON object")
        return parsed, raw

    if path.startswith(pprefix):
        if ":" not in rest or "/" in rest:
            raise ApiError("not_found", "route not found", {"path": path})
        seg, action = rest.rsplit(":", 1)
        if action not in PROPOSAL_ACTIONS:
            raise ApiError("not_found", "route not found", {"path": path})
        pid = parse_proposal_id(unquote(seg))
        b = body()[0]
        return getattr(service, {"get": "get_proposal"}.get(action, action))(pid, b)

    if path.startswith(sprefix):
        if "/" in rest:
            raw_name, tail = rest.rsplit("/", 1)
            sname = unquote(raw_name)
            validate_name(sname)
            body()
            if tail == "versions":
                return service.list_schema_versions(sname)
            return service.get_schema(sname, parse_version_segment(unquote(tail)))
        sname = unquote(rest)
        validate_name(sname)
        return service.create_schema(sname, body()[0])

    if "/" in rest:
        raw_name, tail = rest.rsplit("/", 1)
        if tail.endswith(":activate") and raw_name.endswith("/versions") and \
                raw_name != "/versions":
            raw_name = raw_name[:-len("/versions")]
        name = unquote(raw_name)
        validate_name(name)
        if tail == "schema":
            return service.get_binding(name, body()[0])
        if tail == "proposals:list":
            return service.list_proposals(name, body()[0])
        if tail.endswith(":propose"):
            version = parse_version_segment(unquote(tail[:-len(":propose")]))
            return service.propose(name, version, body()[0])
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
            if action == "bind":
                return service.bind(name, b)
            if action == "validate":
                return service.validate(name, b)
            if action == "policy":
                return service.policy(name, b)
            return service.resolve(name, b)
    name = unquote(rest)
    validate_name(name)
    parsed, raw = body()
    return service.create(name, parsed, raw)


def route_policies(service, rest, b, path):
    def nf():
        return ApiError("not_found", "route not found", {"path": path})
    if rest == "bindings":
        return service.create_policy_binding(b)
    if rest == "bindings:list":
        return service.list_policy_bindings(b)
    if rest == "stack":
        return service.policy_stack(b)
    if rest == "evaluate":
        return service.evaluate_policies(b)
    if rest == "explain":
        return service.explain_violation(b)
    if rest.startswith("bindings/"):
        seg = rest[len("bindings/"):]
        if "/" in seg or ":" not in seg:
            raise nf()
        bid, action = seg.rsplit(":", 1)
        bid = unquote(bid)
        if action == "get":
            return service.get_policy_binding(bid, b)
        if action == "delete":
            return service.delete_policy_binding(bid, b)
        raise nf()
    if rest.startswith("bundles/"):
        seg = rest[len("bundles/"):]
        if seg.endswith("/versions"):
            return service.create_bundle(unquote(seg[:-len("/versions")]), b)
        if seg.endswith("/versions:list"):
            return service.list_bundle_versions(
                unquote(seg[:-len("/versions:list")]), b)
        if seg.endswith(":get") and "/versions/" in seg:
            bname, ver = seg[:-len(":get")].rsplit("/versions/", 1)
            return service.get_bundle_version(unquote(bname),
                                              parse_version_segment(unquote(ver)),
                                              b)
    raise nf()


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
