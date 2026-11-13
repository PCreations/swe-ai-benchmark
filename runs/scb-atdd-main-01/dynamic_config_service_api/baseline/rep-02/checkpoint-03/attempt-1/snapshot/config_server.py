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
            resolved = self._resolve_version(name, scope, version)
            self._validate_effective(name, scope, req_ref, config)
            self._validate_effective(name, scope, req_ref, resolved)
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
            resolved = self._resolve_version(p.name, p.scope, v)
            self._validate_effective(p.name, p.scope, p.schema_ref, resolved)
        except ApiError as e:
            details = {"proposal_id": p.pid, "reason": e.code}
            details.update(e.details)
            raise ApiError("not_mergeable", "merge validation failed: " +
                           e.message, details)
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
# Handlers
# --------------------------------------------------------------------------

class Service(WorkflowMixin):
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
