#!/usr/bin/env python3
"""Versioned JSON configuration service.

Stores JSON configuration objects keyed by (name, scope) with immutable,
monotonically numbered versions, an active-version pointer (activate /
rollback), and include-based inheritance resolved with a deterministic
deep merge.

Standard library only; single process, in-memory, thread-safe.
"""

import argparse
import json
import math
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

MAX_BODY_BYTES = 1024 * 1024
MAX_INCLUDE_DEPTH = 64
MAX_VERSIONS = 10000

ACTIONS = ("versions", "active", "rollback", "resolve", "bind", "validate",
           "policy", "propose", "proposals", "create")


# --------------------------------------------------------------------------
# Errors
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


def unprocessable(message, **details):
    return ApiError(422, "unprocessable", message, details)


def not_found(message, **details):
    return ApiError(404, "not_found", message, details)


def conflict(message, **details):
    return ApiError(409, "conflict", message, details)


# --------------------------------------------------------------------------
# JSON helpers
# --------------------------------------------------------------------------

def _reject_constant(name):
    raise ValueError("invalid JSON constant: %s" % name)


def _parse_float(text):
    value = float(text)
    if math.isinf(value) or math.isnan(value):
        raise ValueError("number out of range")
    return value


def parse_json(raw):
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise invalid("request body is not valid UTF-8")
    if text.startswith("﻿"):
        text = text[1:]
    if not text.strip():
        raise invalid("request body is empty")
    try:
        return json.loads(text, parse_constant=_reject_constant,
                          parse_float=_parse_float)
    except ValueError as exc:
        raise invalid("request body is not valid JSON", reason=str(exc))


def _normalize_numbers(value):
    """Render integral floats as integers (no superfluous '.0')."""
    if isinstance(value, float):
        if value.is_integer() and abs(value) < 1e21:
            return int(value)
        return value
    if isinstance(value, dict):
        return {k: _normalize_numbers(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_numbers(v) for v in value]
    return value


def canonical_dumps(value):
    return json.dumps(_normalize_numbers(value), sort_keys=True,
                      separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False) + "\n"


def deep_copy(value):
    if isinstance(value, dict):
        return {k: deep_copy(v) for k, v in value.items()}
    if isinstance(value, list):
        return [deep_copy(v) for v in value]
    return value


def pointer_escape(key):
    return key.replace("~", "~0").replace("/", "~1")


def deep_merge(left, right, path=""):
    """Merge `right` into a copy of `left` (both dicts); right-most wins."""
    result = dict(left)
    for key, rval in right.items():
        sub = path + "/" + pointer_escape(key)
        if key in result:
            lval = result[key]
            l_obj = isinstance(lval, dict)
            r_obj = isinstance(rval, dict)
            if l_obj and r_obj:
                result[key] = deep_merge(lval, rval, sub)
                continue
            if l_obj != r_obj:
                raise unprocessable(
                    "type conflict while merging at %s" % (sub or "/"),
                    path=sub,
                    reason="type_conflict",
                    left_type=json_type(lval),
                    right_type=json_type(rval))
        result[key] = deep_copy(rval)
    return result


def overlay(base, top):
    """Lenient deep merge: objects merge by key, anything else is replaced."""
    result = deep_copy(base)
    for key, tval in top.items():
        bval = result.get(key)
        if isinstance(bval, dict) and isinstance(tval, dict):
            result[key] = overlay(bval, tval)
        else:
            result[key] = deep_copy(tval)
    return result


def json_type(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    return "object"


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def validate_scope(scope, field="scope", error=invalid):
    if not isinstance(scope, dict):
        raise error("%s must be an object of string to string" % field,
                    field=field)
    for key, val in scope.items():
        if not isinstance(val, str):
            raise error("%s values must be strings" % field,
                        field=field, key=key)
    return scope


def require_scope(body):
    if "scope" not in body:
        raise invalid("scope is required", field="scope")
    return validate_scope(body["scope"])


def scope_key(scope):
    return tuple(sorted(scope.items()))


def validate_include(ref, index):
    field = "includes[%d]" % index
    if not isinstance(ref, dict):
        raise unprocessable("include reference must be an object",
                            field=field)
    unknown = set(ref) - {"name", "scope", "version"}
    if unknown:
        raise unprocessable("include reference has unknown fields",
                            field=field, unknown=sorted(unknown))
    name = ref.get("name")
    if not isinstance(name, str) or name == "":
        raise unprocessable("include reference name must be a non-empty "
                            "string", field=field + ".name")
    if "scope" not in ref:
        raise unprocessable("include reference scope is required",
                            field=field + ".scope")
    validate_scope(ref["scope"], field + ".scope", unprocessable)
    version = ref.get("version")
    if version is not None and (not is_int(version) or version < 1):
        raise unprocessable("include reference version must be a positive "
                            "integer or null", field=field + ".version")


def validate_includes(includes):
    if not isinstance(includes, list):
        raise invalid("includes must be an array", field="includes")
    for i, ref in enumerate(includes):
        validate_include(ref, i)
    return includes


# --------------------------------------------------------------------------
# Raw ingestion (JSON / YAML 1.2 JSON-subset / TOML 1.0)
# --------------------------------------------------------------------------

CONFIG_FORMATS = ("json", "yaml", "toml")
SCHEMA_FORMATS = ("json", "yaml")


class ParseError(Exception):
    def __init__(self, message, reason="parse_error", **extra):
        super().__init__(message)
        self.message = message
        self.reason = reason
        self.extra = extra


def _check_json_value(value, path=""):
    """Ensure a parsed value only contains JSON-representable types."""
    if value is None or isinstance(value, (bool, str)):
        return
    if isinstance(value, int):
        return
    if isinstance(value, float):
        if math.isinf(value) or math.isnan(value):
            raise ParseError("non-finite number at %s" % (path or "/"),
                             "non_json_type", path=path)
        return
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str):
                raise ParseError("mapping keys must be strings",
                                 "non_json_type", path=path)
            _check_json_value(v, path + "/" + pointer_escape(k))
        return
    if isinstance(value, list):
        for i, v in enumerate(value):
            _check_json_value(v, "%s/%d" % (path, i))
        return
    raise ParseError("value of type %s at %s is not JSON-representable"
                     % (type(value).__name__, path or "/"),
                     "non_json_type", path=path)


def _parse_raw_json(text):
    try:
        return json.loads(text, parse_constant=_reject_constant,
                          parse_float=_parse_float)
    except ValueError as exc:
        raise ParseError("invalid JSON: %s" % exc, "invalid_json")


def _parse_raw_toml(text):
    import tomli
    try:
        value = tomli.loads(text)
    except Exception as exc:
        raise ParseError("invalid TOML: %s" % exc, "invalid_toml")
    _check_json_value(value)
    return value


_YAML_NULL = re.compile(r"^(?:~|null|Null|NULL|)$")
_YAML_TRUE = re.compile(r"^(?:true|True|TRUE)$")
_YAML_FALSE = re.compile(r"^(?:false|False|FALSE)$")
_YAML_INT10 = re.compile(r"^[-+]?[0-9]+$")
_YAML_INT8 = re.compile(r"^0o[0-7]+$")
_YAML_INT16 = re.compile(r"^0x[0-9a-fA-F]+$")
_YAML_FLOAT = re.compile(
    r"^[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?$")
_YAML_SPECIAL = re.compile(
    r"^(?:[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$")

_YAML_TAG = "tag:yaml.org,2002:"
_YAML_OK_TAGS = {_YAML_TAG + t for t in
                 ("str", "int", "float", "bool", "null", "map", "seq")}


def _yaml_not_allowed(message, **extra):
    return ParseError(message, "yaml_feature_not_allowed", **extra)


def _yaml_plain_scalar(text):
    if _YAML_NULL.match(text):
        return None
    if _YAML_TRUE.match(text):
        return True
    if _YAML_FALSE.match(text):
        return False
    if _YAML_INT10.match(text):
        return int(text)
    if _YAML_INT8.match(text):
        return int(text[2:], 8)
    if _YAML_INT16.match(text):
        return int(text[2:], 16)
    if _YAML_FLOAT.match(text):
        return float(text)
    if _YAML_SPECIAL.match(text):
        raise ParseError("non-finite number %r is not JSON-representable"
                         % text, "non_json_type")
    return text


def _yaml_tagged_scalar(tag, text):
    kind = tag[len(_YAML_TAG):]
    if kind == "str":
        return text
    value = _yaml_plain_scalar(text)
    if kind == "null" and value is None:
        return None
    if kind == "bool" and isinstance(value, bool):
        return value
    if kind == "int" and is_int(value):
        return value
    if kind == "float" and isinstance(value, (int, float)) \
            and not isinstance(value, bool):
        return float(value)
    raise ParseError("value %r does not match tag !!%s" % (text, kind),
                     "invalid_yaml")


def _parse_raw_yaml(text):
    import yaml
    from yaml import events as ev
    try:
        event_list = list(yaml.parse(text, Loader=yaml.SafeLoader))
    except yaml.YAMLError as exc:
        raise ParseError("invalid YAML: %s" % exc, "invalid_yaml")

    pos = [0]

    def nxt():
        e = event_list[pos[0]]
        pos[0] += 1
        return e

    def check_node(e):
        if isinstance(e, ev.AliasEvent):
            raise _yaml_not_allowed("YAML aliases are not allowed")
        if getattr(e, "anchor", None) is not None:
            raise _yaml_not_allowed("YAML anchors are not allowed")
        tag = getattr(e, "tag", None)
        if tag is not None and tag != "!" and tag not in _YAML_OK_TAGS:
            raise _yaml_not_allowed("custom YAML tags are not allowed",
                                    tag=tag)
        if isinstance(e, ev.MappingStartEvent) and tag is not None \
                and tag != _YAML_TAG + "map":
            raise _yaml_not_allowed("invalid tag on mapping", tag=tag)
        if isinstance(e, ev.SequenceStartEvent) and tag is not None \
                and tag != _YAML_TAG + "seq":
            raise _yaml_not_allowed("invalid tag on sequence", tag=tag)

    def build(e, is_key=False):
        check_node(e)
        if isinstance(e, ev.ScalarEvent):
            tag = e.tag
            if tag is not None and tag != "!":
                if tag in (_YAML_TAG + "map", _YAML_TAG + "seq"):
                    raise _yaml_not_allowed("invalid tag on scalar", tag=tag)
                return _yaml_tagged_scalar(tag, e.value)
            if e.style is None and tag is None:
                if is_key and e.value == "<<":
                    raise _yaml_not_allowed("YAML merge keys are not allowed")
                return _yaml_plain_scalar(e.value)
            return e.value
        if isinstance(e, ev.SequenceStartEvent):
            out = []
            while not isinstance(event_list[pos[0]], ev.SequenceEndEvent):
                out.append(build(nxt()))
            nxt()
            return out
        if isinstance(e, ev.MappingStartEvent):
            out = {}
            while not isinstance(event_list[pos[0]], ev.MappingEndEvent):
                key_event = nxt()
                if not isinstance(key_event, ev.ScalarEvent):
                    check_node(key_event)
                    raise _yaml_not_allowed("mapping keys must be strings")
                key = build(key_event, is_key=True)
                if not isinstance(key, str):
                    raise _yaml_not_allowed("mapping keys must be strings",
                                            key=json.dumps(key))
                if key in out:
                    raise ParseError("duplicate mapping key %r" % key,
                                     "duplicate_key")
                out[key] = build(nxt())
            nxt()
            return out
        raise ParseError("unexpected YAML event", "invalid_yaml")

    docs = []
    while pos[0] < len(event_list):
        e = nxt()
        if isinstance(e, ev.DocumentStartEvent):
            if e.tags:
                raise _yaml_not_allowed("YAML %TAG directives are not "
                                        "allowed")
            docs.append(build(nxt()))
            if not isinstance(nxt(), ev.DocumentEndEvent):
                raise ParseError("malformed YAML document", "invalid_yaml")
    if len(docs) == 0:
        raise ParseError("YAML input contains no document", "invalid_yaml")
    if len(docs) > 1:
        raise ParseError("YAML input must contain a single document",
                         "multiple_documents")
    return docs[0]


def parse_raw(text, fmt, allowed, kind):
    """Parse a raw string; returns the JSON value (numbers normalized)."""
    if fmt not in allowed:
        raise ApiError(415, "unsupported_format",
                       "unsupported raw_format", {
                           "raw_format": fmt,
                           "supported": list(allowed)})
    size = len(text.encode("utf-8"))
    if size > MAX_BODY_BYTES:
        raise ApiError(413, "too_large", "raw %s too large" % kind,
                       {"max_bytes": MAX_BODY_BYTES, "size": size})
    if fmt == "json":
        value = _parse_raw_json(text)
    elif fmt == "yaml":
        value = _parse_raw_yaml(text)
    else:
        value = _parse_raw_toml(text)
    _check_json_value(value)
    return _normalize_numbers(value)


def raw_error_to_api(exc, kind, code="unprocessable"):
    details = {"reason": exc.reason}
    details.update(exc.extra)
    return ApiError(422, code, "could not parse raw %s: %s"
                    % (kind, exc.message), details)


# --------------------------------------------------------------------------
# JSON Schema support
# --------------------------------------------------------------------------

DRAFT_2020_12 = "https://json-schema.org/draft/2020-12/schema"
MAX_SCHEMA_VERSIONS = 1000
_REF_KEYWORDS = ("$ref", "$dynamicRef")


def schema_invalid(message, **details):
    return ApiError(422, "schema_invalid", message, details)


def _walk_schema(node, visit, path=""):
    if isinstance(node, dict):
        visit(node, path)
        for k, v in node.items():
            _walk_schema(v, visit, path + "/" + pointer_escape(k))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            _walk_schema(v, visit, "%s/%d" % (path, i))


def _resolve_pointer(doc, pointer):
    if pointer == "":
        return True
    if not pointer.startswith("/"):
        return False
    cur = doc
    for raw_part in pointer[1:].split("/"):
        part = unquote(raw_part).replace("~1", "/").replace("~0", "~")
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() \
                and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return False
    return True


def check_schema(schema):
    """Validate a schema document as Draft 2020-12, local refs only."""
    from jsonschema import Draft202012Validator
    from jsonschema.exceptions import SchemaError
    if not isinstance(schema, (dict, bool)):
        raise schema_invalid("schema must be a JSON object or boolean",
                             reason="not_a_schema")
    if isinstance(schema, dict) and "$schema" in schema:
        dialect = schema["$schema"]
        if not isinstance(dialect, str) or \
                dialect.rstrip("#") != DRAFT_2020_12:
            raise schema_invalid("only JSON Schema Draft 2020-12 is "
                                 "supported", reason="unsupported_dialect",
                                 dialect=dialect)
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        path = "".join("/" + pointer_escape(str(p))
                       for p in exc.absolute_path)
        raise schema_invalid("schema is not a valid JSON Schema",
                             reason="invalid_schema", path=path,
                             rule=exc.validator, error=exc.message)

    ids = set()
    anchors = set()

    def collect(node, path):
        if isinstance(node.get("$id"), str):
            ids.add(node["$id"].split("#", 1)[0].rstrip("/"))
        for kw in ("$anchor", "$dynamicAnchor"):
            if isinstance(node.get(kw), str):
                anchors.add(node[kw])

    _walk_schema(schema, collect)

    def check_refs(node, path):
        for kw in _REF_KEYWORDS:
            if kw not in node or not isinstance(node[kw], str):
                continue
            ref = node[kw]
            base, _, fragment = ref.partition("#")
            if base and base.rstrip("/") not in ids:
                raise schema_invalid("external $ref is not allowed",
                                     reason="external_ref_not_allowed",
                                     ref=ref, path=path)
            if not base:
                if fragment.startswith("/") or fragment == "":
                    if not _resolve_pointer(schema, fragment):
                        raise schema_invalid("unresolvable $ref",
                                             reason="unresolvable_ref",
                                             ref=ref, path=path)
                elif fragment not in anchors:
                    raise schema_invalid("unresolvable $ref",
                                         reason="unresolvable_ref",
                                         ref=ref, path=path)

    _walk_schema(schema, check_refs)


_RULE_PRIORITY = {"type": 0, "required": 1, "enum": 2, "const": 3,
                  "pattern": 4}


def _schema_type_name(value):
    t = json_type(value)
    if t == "number" and (is_int(value) or
                          (isinstance(value, float) and value.is_integer())):
        return "integer"
    return t


def validate_against(schema, instance, ref):
    """Validate; raise 422 validation_failed with deterministic details."""
    from jsonschema import Draft202012Validator
    try:
        validator = Draft202012Validator(schema)
        errors = list(validator.iter_errors(instance))
    except ApiError:
        raise
    except Exception as exc:
        raise schema_invalid("schema could not be applied",
                             reason="schema_error", error=str(exc),
                             schema_ref=ref)
    if not errors:
        return

    def pointer(err):
        return "".join("/" + pointer_escape(str(p))
                       for p in err.absolute_path)

    def key(err):
        rule = err.validator
        return (pointer(err), _RULE_PRIORITY.get(rule, 100), str(rule),
                err.message)

    err = min(errors, key=key)
    rule = err.validator
    details = {"path": pointer(err), "rule": rule}
    if rule == "type":
        expected = err.validator_value
        details["expected"] = expected
        details["actual"] = _schema_type_name(err.instance)
    else:
        details["message"] = err.message
        if rule in ("enum", "const", "pattern", "minimum", "maximum",
                    "exclusiveMinimum", "exclusiveMaximum", "minLength",
                    "maxLength", "minItems", "maxItems", "minProperties",
                    "maxProperties", "multipleOf", "format"):
            details["expected"] = err.validator_value
        if rule == "required" and isinstance(err.instance, dict) \
                and isinstance(err.validator_value, list):
            missing = [p for p in err.validator_value
                       if p not in err.instance]
            if missing:
                details["missing"] = sorted(missing)
    raise ApiError(422, "validation_failed",
                   "Config does not conform to schema", details)


def parse_schema_ref(value, field="schema_ref"):
    if not isinstance(value, dict):
        raise invalid("%s must be an object" % field, field=field)
    name = value.get("name")
    version = value.get("version")
    if not isinstance(name, str) or name == "":
        raise invalid("%s.name must be a non-empty string" % field,
                      field=field + ".name")
    if not is_int(version) or version < 1:
        raise invalid("%s.version must be a positive integer" % field,
                      field=field + ".version")
    return {"name": name, "version": version}


class SchemaRegistry(object):
    def __init__(self):
        self.schemas = {}  # name -> list of schema documents

    def create(self, name, body):
        has_schema = "schema" in body
        has_raw = "raw_schema" in body
        if has_schema and has_raw:
            raise invalid("provide either schema or raw_schema, not both")
        if not has_schema and not has_raw:
            raise invalid("schema or raw_schema is required",
                          field="schema")
        if has_raw:
            raw = body["raw_schema"]
            if not isinstance(raw, str):
                raise invalid("raw_schema must be a string",
                              field="raw_schema")
            fmt = body.get("raw_format")
            if fmt is None:
                raise invalid("raw_format is required", field="raw_format")
            if not isinstance(fmt, str):
                raise ApiError(415, "unsupported_format",
                               "unsupported raw_format",
                               {"raw_format": fmt,
                                "supported": list(SCHEMA_FORMATS)})
            try:
                schema = parse_raw(raw, fmt, SCHEMA_FORMATS, "schema")
            except ParseError as exc:
                raise raw_error_to_api(exc, "schema", "schema_invalid")
        else:
            schema = body["schema"]
            size = len(json.dumps(schema).encode("utf-8"))
            if size > MAX_BODY_BYTES:
                raise ApiError(413, "too_large", "schema too large",
                               {"max_bytes": MAX_BODY_BYTES, "size": size})
        check_schema(schema)
        versions = self.schemas.setdefault(name, [])
        if len(versions) >= MAX_SCHEMA_VERSIONS:
            raise conflict("maximum number of schema versions reached",
                           name=name, max_versions=MAX_SCHEMA_VERSIONS)
        versions.append(deep_copy(schema))
        return {"name": name, "version": len(versions)}

    def list_versions(self, name):
        versions = self.schemas.get(name)
        if not versions:
            raise not_found("schema not found", name=name)
        return {"name": name,
                "versions": [{"version": i + 1}
                             for i in range(len(versions))]}

    def get(self, name, version):
        versions = self.schemas.get(name)
        if not versions:
            raise not_found("schema not found", name=name)
        if not is_int(version) or not 1 <= version <= len(versions):
            raise not_found("schema version not found", name=name,
                            version=version)
        return {"name": name, "version": version,
                "schema": versions[version - 1]}

    def lookup(self, ref):
        """Return the schema for a ref; 404 if name unknown, 409 if the
        version does not exist."""
        versions = self.schemas.get(ref["name"])
        if not versions:
            raise not_found("schema not found", name=ref["name"])
        if not 1 <= ref["version"] <= len(versions):
            raise conflict("schema version does not exist",
                           name=ref["name"], version=ref["version"])
        return versions[ref["version"] - 1]


# --------------------------------------------------------------------------
# Diffs
# --------------------------------------------------------------------------

_OP_ORDER = {"remove": 0, "replace": 1, "add": 2}


def compact_json(value):
    return canonical_dumps(value)[:-1]


def json_equal(a, b):
    return compact_json(a) == compact_json(b)


def _diff_records(old, new, path, out):
    """Collect (op, path, old, new) records turning `old` into `new`."""
    if isinstance(old, dict) and isinstance(new, dict):
        for key in old:
            sub = path + "/" + pointer_escape(key)
            if key not in new:
                out.append(("remove", sub, old[key], None))
            else:
                _diff_records(old[key], new[key], sub, out)
        for key in new:
            if key not in old:
                out.append(("add", path + "/" + pointer_escape(key), None,
                            new[key]))
        return
    if not json_equal(old, new):
        out.append(("replace", path, old, new))


def diff_records(old, new):
    out = []
    _diff_records(_normalize_numbers(old), _normalize_numbers(new), "", out)
    out.sort(key=lambda r: (r[1], _OP_ORDER[r[0]]))
    return out


def records_to_patch(records):
    patch = []
    for op, path, _old, new in records:
        item = {"op": op, "path": path}
        if op != "remove":
            item["value"] = deep_copy(new)
        patch.append(item)
    return patch


def _include_ref(ref):
    return {"name": ref["name"], "scope": dict(ref["scope"]),
            "version": ref.get("version")}


def includes_diff(old, new):
    ident = lambda r: (r["name"], scope_key(r["scope"]))  # noqa: E731
    a = [ident(r) for r in old]
    b = [ident(r) for r in new]
    n, m = len(a), len(b)
    lcs = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            if a[i] == b[j]:
                lcs[i][j] = lcs[i + 1][j + 1] + 1
            else:
                lcs[i][j] = max(lcs[i + 1][j], lcs[i][j + 1])
    changes = []
    i = j = 0
    while i < n and j < m:
        if a[i] == b[j]:
            ov, nv = old[i].get("version"), new[j].get("version")
            if ov != nv:
                changes.append({"op": "update", "index": j,
                                "from_version": ov, "to_version": nv,
                                "_ref": _include_ref(new[j])})
            i += 1
            j += 1
        elif lcs[i + 1][j] >= lcs[i][j + 1]:
            changes.append({"op": "remove", "index": i,
                            "ref": _include_ref(old[i])})
            i += 1
        else:
            changes.append({"op": "add", "index": j,
                            "ref": _include_ref(new[j])})
            j += 1
    while i < n:
        changes.append({"op": "remove", "index": i,
                        "ref": _include_ref(old[i])})
        i += 1
    while j < m:
        changes.append({"op": "add", "index": j, "ref": _include_ref(new[j])})
        j += 1
    order = {"remove": 0, "update": 1, "add": 2}
    changes.sort(key=lambda c: (c["index"], order[c["op"]]))
    return changes


def human_lines(records, inc_changes):
    deletes, replaces, sets, incs = [], [], [], []
    for op, path, old, new in records:
        if op == "remove":
            deletes.append("DELETE %s" % path)
        elif op == "replace":
            replaces.append("REPLACE %s: %s -> %s"
                            % (path, compact_json(old), compact_json(new)))
        else:
            sets.append("SET %s: %s" % (path, compact_json(new)))
    for c in inc_changes:
        ref = c.get("ref") or c.get("_ref")
        label = "%s@%s" % (ref["name"], compact_json(ref["scope"]))
        if c["op"] == "update":
            incs.append("INCLUDE_UPDATE [%d] %s: %s -> %s"
                        % (c["index"], label, compact_json(c["from_version"]),
                           compact_json(c["to_version"])))
        else:
            incs.append("INCLUDE_%s [%d] %s v=%s"
                        % (c["op"].upper(), c["index"], label,
                           compact_json(ref["version"])))
    return deletes + replaces + sets + incs


def build_diffs(base_cfg, draft_cfg, base_inc, draft_inc, base_res, draft_res):
    raw_records = diff_records(base_cfg, draft_cfg)
    inc = includes_diff(base_inc, draft_inc)
    return {
        "raw_json_patch": records_to_patch(raw_records),
        "resolved_json_patch": records_to_patch(
            diff_records(base_res, draft_res)),
        "includes_changes": [{k: v for k, v in c.items()
                              if not k.startswith("_")} for c in inc],
        "human": human_lines(raw_records, inc),
    }


# --------------------------------------------------------------------------
# Change-management workflow
# --------------------------------------------------------------------------

MAX_PROPOSALS_PER_SERIES = 1000
MAX_REVIEWS_PER_PROPOSAL = 1000
MAX_TITLE_BYTES = 200
MAX_DESCRIPTION_BYTES = 8 * 1024
MAX_LABELS = 32
MAX_LABEL_BYTES = 32
MAX_ACTOR_BYTES = 128
LABEL_RE = re.compile(r"^[a-z0-9._-]+$")
CLOSED_STATUSES = ("merged", "withdrawn", "superseded")
PROPOSAL_STATUSES = ("open", "approved", "rejected", "merged", "withdrawn",
                     "superseded")
DEFAULT_POLICY = {"required_approvals": 2, "allow_author_approval": False,
                  "allowed_reviewers": None}


def policy_violation(message, **details):
    return ApiError(422, "policy_violation", message, details)


def _utf8_len(text):
    return len(text.encode("utf-8"))


def validate_actor(value, field):
    if not isinstance(value, str) or value == "":
        raise invalid("%s must be a non-empty string" % field, field=field)
    if _utf8_len(value) > MAX_ACTOR_BYTES:
        raise invalid("%s is too long" % field, field=field,
                      max_bytes=MAX_ACTOR_BYTES)
    return value


def _optional_text(body, field, limit):
    value = body.get(field)
    if value is None:
        return None
    if not isinstance(value, str):
        raise invalid("%s must be a string" % field, field=field)
    if _utf8_len(value) > limit:
        raise invalid("%s is too long" % field, field=field, max_bytes=limit)
    return value


def _validate_labels(value):
    if value is None:
        return []
    if not isinstance(value, list):
        raise invalid("labels must be an array of strings", field="labels")
    if len(value) > MAX_LABELS:
        raise invalid("too many labels", field="labels",
                      max_items=MAX_LABELS)
    for i, label in enumerate(value):
        if not isinstance(label, str) or not LABEL_RE.match(label) or \
                _utf8_len(label) > MAX_LABEL_BYTES:
            raise invalid("labels must match [a-z0-9._-]+ and be at most "
                          "%d bytes" % MAX_LABEL_BYTES,
                          field="labels[%d]" % i)
    return sorted(value)


class WorkflowMixin(object):

    # -- policy ----------------------------------------------------------

    def _policy(self, name, scope):
        p = self.policies.get((name, scope_key(scope)))
        return deep_copy(p if p is not None else DEFAULT_POLICY)

    def policy(self, name, body):
        scope = require_scope(body)
        fields = ("required_approvals", "allow_author_approval",
                  "allowed_reviewers")
        updating = any(f in body for f in fields)
        with self.lock:
            current = self._policy(name, scope)
            if updating:
                new = dict(current)
                if "required_approvals" in body:
                    ra = body["required_approvals"]
                    if isinstance(ra, float) and ra.is_integer():
                        ra = int(ra)
                    if not is_int(ra) or not 1 <= ra <= 10:
                        raise policy_violation(
                            "required_approvals must be an integer in "
                            "[1, 10]", field="required_approvals",
                            value=body["required_approvals"])
                    new["required_approvals"] = ra
                if "allow_author_approval" in body:
                    aa = body["allow_author_approval"]
                    if aa is None:
                        aa = False
                    if not isinstance(aa, bool):
                        raise policy_violation(
                            "allow_author_approval must be a boolean",
                            field="allow_author_approval")
                    new["allow_author_approval"] = aa
                if "allowed_reviewers" in body:
                    ar = body["allowed_reviewers"]
                    if ar is not None:
                        if not isinstance(ar, list):
                            raise policy_violation(
                                "allowed_reviewers must be an array of "
                                "strings or null", field="allowed_reviewers")
                        for i, actor in enumerate(ar):
                            if not isinstance(actor, str) or actor == "" or \
                                    _utf8_len(actor) > MAX_ACTOR_BYTES:
                                raise policy_violation(
                                    "allowed_reviewers entries must be "
                                    "non-empty strings",
                                    field="allowed_reviewers[%d]" % i)
                        ar = sorted(set(ar))
                    new["allowed_reviewers"] = ar
                self.policies[(name, scope_key(scope))] = new
                current = deep_copy(new)
            out = {"name": name, "scope": scope}
            out.update(current)
            return out

    # -- proposals -------------------------------------------------------

    @staticmethod
    def _view(p):
        return deep_copy({k: v for k, v in p.items()
                          if not k.startswith("_")})

    def _get_proposal(self, pid):
        p = self.proposals.get(pid)
        if p is None:
            raise not_found("proposal not found", proposal_id=pid)
        return p

    def _recompute(self, p):
        approvals = sorted(a for a, r in p["_reviews"].items()
                           if r["decision"] == "approve")
        rejections = sorted(a for a, r in p["_reviews"].items()
                            if r["decision"] == "reject")
        p["tally"] = {
            "approvals": len(approvals),
            "rejections": len(rejections),
            "by_actor": [{"actor": a, "decision": r["decision"],
                          "message": r["message"]}
                         for a, r in sorted(p["_reviews"].items())],
        }
        p["reviews"] = [{"actor": a, "decision": r["decision"],
                         "message": r["message"]}
                        for a, r in sorted(p["_reviews"].items())]
        if p["status"] in CLOSED_STATUSES:
            return
        if rejections:
            p["status"] = "rejected"
        elif len(approvals) >= p["quorum"]["required_approvals"]:
            p["status"] = "approved"
        else:
            p["status"] = "open"

    def propose(self, name, version, body):
        scope = require_scope(body)
        author = validate_actor(body.get("author"), "author")
        title = _optional_text(body, "title", MAX_TITLE_BYTES)
        description = _optional_text(body, "description",
                                     MAX_DESCRIPTION_BYTES)
        labels = _validate_labels(body.get("labels"))
        has_base = "base_version" in body
        base_version = body.get("base_version")
        if isinstance(base_version, float) and base_version.is_integer():
            base_version = int(base_version)
        if base_version is not None and not is_int(base_version):
            raise invalid("base_version must be an integer or null",
                          field="base_version")
        override = self._request_schema_ref(body)
        with self.lock:
            s = self.find(name, scope)
            entry = s.get(version) if s is not None else None
            if entry is None:
                raise conflict("version does not exist for this config",
                               name=name, scope=scope, version=version)
            if s.active == version:
                raise conflict("version is not a draft", name=name,
                               scope=scope, version=version,
                               status="active")
            if not has_base:
                base_version = s.active
            effective_base = base_version
            if s.active is None:
                # Nothing has ever been activated: there is no base to be
                # stale against, so any recorded base anchors to "none".
                effective_base = None
            if effective_base != s.active:
                raise ApiError(409, "stale_base",
                               "base_version does not match the active "
                               "version", {"name": name, "scope": scope,
                                           "base_version": base_version,
                                           "active_version": s.active})
            skey = (name, scope_key(scope))
            ids = self.series_proposals.setdefault(skey, [])
            if len(ids) >= MAX_PROPOSALS_PER_SERIES:
                raise conflict("maximum number of proposals reached",
                               name=name, scope=scope,
                               max_proposals=MAX_PROPOSALS_PER_SERIES)
            ref, schema = self.effective_schema(name, scope, override)
            if ref is not None:
                validate_against(schema, entry["config"], ref)
            draft_resolved = Resolver(self).resolve(name, scope, version, [])
            if ref is not None:
                validate_against(schema, draft_resolved, ref)
            if effective_base is not None:
                base_entry = s.get(effective_base)
                base_cfg = base_entry["config"]
                base_inc = base_entry["includes"]
                base_resolved = Resolver(self).resolve(name, scope,
                                                       effective_base, [])
            else:
                base_cfg, base_inc, base_resolved = {}, [], {}
            diffs = build_diffs(base_cfg, entry["config"], base_inc,
                                entry["includes"], base_resolved,
                                draft_resolved)
            summary, errors = self._evaluate_policies(name, scope, version)
            if errors:
                raise ApiError(422, "policy_violation",
                               "proposal violates organization policies",
                               summary)

            pid = self.next_proposal_id
            self.next_proposal_id += 1
            for other_id in ids:
                other = self.proposals[other_id]
                if other["draft_version"] == version and \
                        other["status"] not in CLOSED_STATUSES:
                    other["status"] = "superseded"
                    other["superseded_by"] = pid
            policy = self._policy(name, scope)
            p = {
                "proposal_id": pid,
                "name": name,
                "scope": dict(scope),
                "draft_version": version,
                "version": version,
                "base_version": base_version,
                "_base": effective_base,
                "author": author,
                "title": title,
                "description": description,
                "labels": labels,
                "status": "open",
                "quorum": policy,
                "diffs": diffs,
                "policy_summary": summary,
                "superseded_by": None,
                "withdraw_reason": None,
                "_reviews": {},
                "_schema_ref": override,
                "_merge_result": None,
            }
            self._recompute(p)
            self.proposals[pid] = p
            ids.append(pid)
            return self._view(p)

    def list_proposals(self, name, body):
        scope = require_scope(body)
        status = body.get("status")
        if status is None:
            status = "any"
        if status != "any" and status not in PROPOSAL_STATUSES:
            raise invalid("invalid status filter", field="status",
                          allowed=list(PROPOSAL_STATUSES) + ["any"])
        with self.lock:
            ids = self.series_proposals.get((name, scope_key(scope)), [])
            items = [self._view(self.proposals[i]) for i in sorted(ids)
                     if status == "any" or
                     self.proposals[i]["status"] == status]
            return {"name": name, "scope": scope, "proposals": items}

    def get_proposal(self, pid, body):
        with self.lock:
            return self._view(self._get_proposal(pid))

    def review(self, pid, body):
        actor = validate_actor(body.get("actor"), "actor")
        decision = body.get("decision")
        if decision not in ("approve", "reject"):
            raise invalid("decision must be 'approve' or 'reject'",
                          field="decision")
        message = body.get("message")
        if message is not None and not isinstance(message, str):
            raise invalid("message must be a string", field="message")
        with self.lock:
            p = self._get_proposal(pid)
            if p["status"] in CLOSED_STATUSES:
                return self._view(p)
            allowed = p["quorum"]["allowed_reviewers"]
            if allowed is not None and actor not in allowed:
                raise policy_violation("actor is not an allowed reviewer",
                                       actor=actor, proposal_id=pid)
            if decision == "approve" and actor == p["author"] and \
                    not p["quorum"]["allow_author_approval"]:
                raise policy_violation("author may not approve their own "
                                       "proposal", actor=actor,
                                       proposal_id=pid)
            if actor not in p["_reviews"] and \
                    len(p["_reviews"]) >= MAX_REVIEWS_PER_PROPOSAL:
                raise conflict("maximum number of reviews reached",
                               proposal_id=pid,
                               max_reviews=MAX_REVIEWS_PER_PROPOSAL)
            p["_reviews"][actor] = {"decision": decision, "message": message}
            self._recompute(p)
            return self._view(p)

    def withdraw(self, pid, body):
        actor = validate_actor(body.get("actor"), "actor")
        reason = body.get("reason")
        if reason is not None and not isinstance(reason, str):
            raise invalid("reason must be a string", field="reason")
        with self.lock:
            p = self._get_proposal(pid)
            if p["status"] in CLOSED_STATUSES:
                return self._view(p)
            if actor != p["author"]:
                raise policy_violation("only the author may withdraw a "
                                       "proposal", actor=actor,
                                       proposal_id=pid)
            p["status"] = "withdrawn"
            p["withdraw_reason"] = reason
            return self._view(p)

    def merge(self, pid, body):
        with self.lock:
            p = self._get_proposal(pid)
            if p["status"] == "merged":
                return deep_copy(p["_merge_result"])
            if p["status"] == "superseded":
                self._check_fresh(p)
            if p["status"] in CLOSED_STATUSES:
                return self._view(p)
            if p["status"] != "approved":
                raise ApiError(409, "approval_required",
                               "proposal is not approved",
                               {"proposal_id": pid, "status": p["status"]})
            return self._merge(p)

    def _check_fresh(self, p):
        s = self.find(p["name"], p["scope"])
        active = s.active if s is not None else None
        if active != p["_base"]:
            raise ApiError(409, "stale_base",
                           "active version changed since the proposal was "
                           "created", {"proposal_id": p["proposal_id"],
                                       "base_version": p["base_version"],
                                       "active_version": active})
        return s, active

    def _merge(self, p):
        name, scope = p["name"], p["scope"]
        pid = p["proposal_id"]
        s, active = self._check_fresh(p)
        version = p["draft_version"]
        if s is None or s.get(version) is None:
            raise ApiError(409, "not_mergeable", "draft version missing",
                           {"proposal_id": pid, "version": version})
        try:
            ref, schema = self.effective_schema(name, scope,
                                                p["_schema_ref"])
            resolved = Resolver(self).resolve(name, scope, version, [])
            if ref is not None:
                validate_against(schema, s.get(version)["config"], ref)
                validate_against(schema, resolved, ref)
        except ApiError as err:
            details = {"proposal_id": pid, "reason": err.code}
            details.update(err.details)
            raise ApiError(409, "not_mergeable",
                           "proposal cannot be merged: %s" % err.message,
                           details)
        summary, errors = self._evaluate_policies(name, scope, version)
        if errors:
            details = dict(summary)
            details["proposal_id"] = pid
            details["reason"] = "policy_violation"
            raise ApiError(409, "not_mergeable",
                           "proposal cannot be merged: organization "
                           "policies failed", details)
        p["policy_summary"] = summary
        s.active = version
        p["status"] = "merged"
        for other_id in self.series_proposals.get(
                (name, scope_key(scope)), []):
            other = self.proposals[other_id]
            if other_id != pid and other["status"] not in CLOSED_STATUSES:
                other["status"] = "superseded"
                other["superseded_by"] = pid
        result = {
            "proposal_id": pid,
            "name": name,
            "scope": dict(scope),
            "version": version,
            "activated_version": version,
            "previous_active": active,
            "active": True,
            "status": "merged",
        }
        p["_merge_result"] = result
        return deep_copy(result)


# --------------------------------------------------------------------------
# Organization guardrails (policy bundles, bindings, evaluation)
# --------------------------------------------------------------------------

MAX_BUNDLES = 500
MAX_BUNDLE_VERSIONS = 200
MAX_BINDINGS = 5000
MAX_MODULE_BYTES = 1024 * 1024
MAX_TARBALL_BYTES = 8 * 1024 * 1024
MAX_GRAPH = 2000
MAX_POLICY_VIOLATIONS = 1000
EVAL_BUDGET_SECONDS = 0.5
DEFAULT_GRAPH_KEYS = ["env", "tenant"]
GUARDRAILS_PKG = ("guardrails",)


def policy_invalid(message, **details):
    return ApiError(422, "policy_invalid", message, details)


def policy_not_found(message, **details):
    return ApiError(404, "policy_not_found", message, details)


def policy_conflict(message, **details):
    return ApiError(409, "policy_conflict", message, details)


def _utc_now():
    import datetime
    return datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")


def _int_like(value):
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _pointer_get(doc, pointer):
    """Return (found, value) for an RFC 6901 pointer."""
    if pointer == "":
        return True, doc
    if not isinstance(pointer, str) or not pointer.startswith("/"):
        return False, None
    cur = doc
    for raw_part in pointer[1:].split("/"):
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and \
                int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return False, None
    return True, cur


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


def _stack_key(b):
    return (-b["priority"], b["bundle"]["name"], b["bundle"]["version"],
            b["binding_id"])


def _stack_entry(b):
    return {"bundle": dict(b["bundle"]), "selector": dict(b["selector"]),
            "graph_keys": list(b["graph_keys"]), "priority": b["priority"]}


def _parse_bundle_ref(value, field="bundle"):
    if not isinstance(value, dict):
        raise invalid("%s must be an object" % field, field=field)
    name = value.get("name")
    version = _int_like(value.get("version"))
    if not isinstance(name, str) or name == "":
        raise invalid("%s.name must be a non-empty string" % field,
                      field=field + ".name")
    if not is_int(version) or version < 1:
        raise invalid("%s.version must be a positive integer" % field,
                      field=field + ".version")
    return {"name": name, "version": version}


def _extract_tarball(b64):
    import base64
    import io
    import tarfile
    if not isinstance(b64, str):
        raise invalid("tarball_b64 must be a string", field="tarball_b64")
    try:
        blob = base64.b64decode(b64.encode("ascii"), validate=False)
    except Exception as exc:
        raise policy_invalid("tarball_b64 is not valid base64",
                             reason="invalid_tarball", error=str(exc))
    if len(blob) > MAX_TARBALL_BYTES:
        raise ApiError(413, "too_large", "bundle tarball too large",
                       {"max_bytes": MAX_TARBALL_BYTES, "size": len(blob)})
    modules = {}
    data = {}
    total = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:*") as tar:
            for member in tar.getmembers():
                raw_name = member.name
                name = raw_name
                while name.startswith("./"):
                    name = name[2:]
                if member.isdir() or name in ("", "."):
                    continue
                parts = name.split("/")
                if raw_name.startswith("/") or ".." in parts:
                    raise policy_invalid("bundle paths must be relative",
                                         reason="invalid_path",
                                         file=raw_name)
                if not member.isfile():
                    raise policy_invalid("bundle may only contain regular "
                                         "files", reason="invalid_member",
                                         file=raw_name)
                base = parts[-1]
                if not (base.endswith(".rego") or base == "data.json"):
                    continue
                total += member.size
                if total > MAX_TARBALL_BYTES:
                    raise ApiError(413, "too_large", "bundle too large",
                                   {"max_bytes": MAX_TARBALL_BYTES})
                content = tar.extractfile(member).read()
                try:
                    text = content.decode("utf-8")
                except UnicodeDecodeError:
                    raise policy_invalid("bundle file is not UTF-8",
                                         reason="invalid_encoding",
                                         file=name)
                if base.endswith(".rego"):
                    modules[name] = text
                else:
                    try:
                        value = json.loads(text, parse_constant=_reject_constant,
                                           parse_float=_parse_float)
                    except ValueError as exc:
                        raise policy_invalid("invalid data.json in bundle",
                                             reason="invalid_data",
                                             file=name, error=str(exc))
                    if not isinstance(value, dict):
                        raise policy_invalid("data.json must contain an "
                                             "object", reason="invalid_data",
                                             file=name)
                    cur = data
                    for p in parts[:-1]:
                        nxt = cur.get(p)
                        if not isinstance(nxt, dict):
                            nxt = {}
                            cur[p] = nxt
                        cur = nxt
                    cur.update(_normalize_numbers(value))
    except ApiError:
        raise
    except Exception as exc:
        raise policy_invalid("tarball could not be read",
                             reason="invalid_tarball", error=str(exc))
    return modules, data


class PolicyMixin(object):

    # -- bundles ---------------------------------------------------------

    def create_bundle(self, bundle_name, body):
        if bundle_name == "":
            raise invalid("bundle name must be non-empty")
        has_mods = body.get("rego_modules") is not None
        has_tar = body.get("tarball_b64") is not None
        if has_mods and has_tar:
            raise invalid("provide either rego_modules or tarball_b64, "
                          "not both", field="rego_modules")
        if not has_mods and not has_tar:
            raise invalid("rego_modules or tarball_b64 is required",
                          field="rego_modules")
        metadata = body.get("metadata")
        if metadata is None:
            metadata = {}
        if not isinstance(metadata, dict):
            raise invalid("metadata must be an object", field="metadata")
        data = body.get("data")
        if data is None:
            data = {}
        if not isinstance(data, dict):
            raise invalid("data must be an object", field="data")
        if has_mods:
            modules = body["rego_modules"]
            if not isinstance(modules, dict):
                raise invalid("rego_modules must be an object of file name "
                              "to source", field="rego_modules")
            for fname, src in modules.items():
                if fname == "" or not isinstance(src, str):
                    raise invalid("rego_modules entries must map non-empty "
                                  "file names to strings",
                                  field="rego_modules", file=fname)
        else:
            modules, tar_data = _extract_tarball(body["tarball_b64"])
            if tar_data:
                data = overlay(tar_data, data)
        size = sum(len(src.encode("utf-8")) for src in modules.values())
        if size > MAX_MODULE_BYTES:
            raise ApiError(413, "too_large", "rego modules too large",
                           {"max_bytes": MAX_MODULE_BYTES, "size": size})
        if not modules:
            raise policy_invalid("bundle contains no rego modules",
                                 reason="no_modules")
        data = _normalize_numbers(data)
        compiled = self._compile_bundle(modules, data)
        with self.lock:
            versions = self.bundles.get(bundle_name)
            if versions is None and len(self.bundles) >= MAX_BUNDLES:
                raise policy_conflict("maximum number of bundles reached",
                                      max_bundles=MAX_BUNDLES)
            if versions is not None and \
                    len(versions) >= MAX_BUNDLE_VERSIONS:
                raise policy_conflict("maximum number of bundle versions "
                                      "reached", bundle_name=bundle_name,
                                      max_versions=MAX_BUNDLE_VERSIONS)
            versions = self.bundles.setdefault(bundle_name, [])
            versions.append({
                "rego_modules": dict(modules),
                "data": deep_copy(data),
                "metadata": deep_copy(_normalize_numbers(metadata)),
                "_compiled": compiled,
            })
            return {"bundle_name": bundle_name, "version": len(versions)}

    @staticmethod
    def _compile_bundle(modules, data):
        import rego_engine as R
        try:
            compiled = R.compile_bundle(modules, data)
        except R.RegoError as exc:
            details = {"reason": "compile_error", "error": exc.message}
            details.update(exc.details)
            raise policy_invalid("policy bundle could not be compiled: %s"
                                 % exc.message, **details)
        except RecursionError:
            raise policy_invalid("policy bundle is too deeply nested",
                                 reason="compile_error")
        missing = []
        for entry in ("deny", "warn"):
            defs = compiled.pkgs.get(GUARDRAILS_PKG, {}).get(entry)
            if not defs or defs[0].kind == "func":
                missing.append("data.guardrails." + entry)
        # A bundle must expose at least one of the entrypoints; a missing
        # one simply contributes no violations of that severity.
        if len(missing) == 2:
            raise policy_invalid("bundle is missing required entrypoints",
                                 reason="missing_entrypoints",
                                 missing=missing)
        # Smoke-evaluate the entrypoints: they must evaluate to arrays.
        probe = {"target": {"name": "", "scope": {}, "version_used": None,
                            "resolved_config": {}, "config": {},
                            "includes": [], "resolution_graph": [],
                            "provenance": []},
                 "graph": {"by_name": {}, "members": []},
                 "now": _utc_now()}
        ev = R.Evaluator(compiled, probe,
                         time.monotonic() + EVAL_BUDGET_SECONDS)
        for entry in ("deny", "warn"):
            try:
                value, is_coll = R.query(ev, ["guardrails", entry])
            except (R.EvalTimeout, R.RegoRuntimeError, RecursionError):
                continue
            if value is not None and not is_coll:
                raise policy_invalid("entrypoint data.guardrails.%s must "
                                     "evaluate to an array" % entry,
                                     reason="entrypoint_not_array",
                                     entrypoint="data.guardrails." + entry)
        return compiled

    def _bundle_versions(self, bundle_name):
        versions = self.bundles.get(bundle_name)
        if not versions:
            raise policy_not_found("policy bundle not found",
                                   bundle_name=bundle_name)
        return versions

    def _bundle(self, name, version):
        versions = self._bundle_versions(name)
        if not is_int(version) or not 1 <= version <= len(versions):
            raise policy_not_found("policy bundle version not found",
                                   bundle_name=name, version=version)
        return versions[version - 1]

    def list_bundle_versions(self, bundle_name, body):
        with self.lock:
            versions = self._bundle_versions(bundle_name)
            return {"bundle_name": bundle_name,
                    "versions": [{"version": i + 1,
                                  "metadata": deep_copy(v["metadata"]),
                                  "modules": sorted(v["rego_modules"])}
                                 for i, v in enumerate(versions)]}

    def get_bundle_version(self, bundle_name, version, body):
        with self.lock:
            b = self._bundle(bundle_name, version)
            return {"bundle_name": bundle_name, "version": version,
                    "rego_modules": dict(b["rego_modules"]),
                    "data": deep_copy(b["data"]),
                    "metadata": deep_copy(b["metadata"])}

    # -- bindings --------------------------------------------------------

    def create_policy_binding(self, body):
        if "bundle" not in body:
            raise invalid("bundle is required", field="bundle")
        ref = _parse_bundle_ref(body["bundle"])
        selector = body.get("selector")
        if not isinstance(selector, dict) or not selector:
            raise invalid("selector must be a non-empty object",
                          field="selector")
        for k, v in selector.items():
            if k == "" or not isinstance(v, str):
                raise invalid("selector must map keys to exact string "
                              "values", field="selector", key=k)
        graph_keys = body.get("graph_keys")
        if graph_keys is None:
            graph_keys = list(DEFAULT_GRAPH_KEYS)
        if not isinstance(graph_keys, list) or \
                any(not isinstance(k, str) or k == "" for k in graph_keys):
            raise invalid("graph_keys must be an array of non-empty strings",
                          field="graph_keys")
        if len(set(graph_keys)) != len(graph_keys):
            raise invalid("graph_keys must not contain duplicates",
                          field="graph_keys")
        priority = _int_like(body.get("priority", 0))
        if priority is None:
            priority = 0
        if not is_int(priority):
            raise invalid("priority must be an integer", field="priority")
        with self.lock:
            self._bundle(ref["name"], ref["version"])
            for b in self.policy_bindings.values():
                if b["bundle"] == ref and b["priority"] == priority and \
                        json_equal(b["selector"], selector):
                    raise policy_conflict(
                        "a binding with the same bundle, selector and "
                        "priority already exists",
                        binding_id=b["binding_id"])
            if len(self.policy_bindings) >= MAX_BINDINGS:
                raise policy_conflict("maximum number of bindings reached",
                                      max_bindings=MAX_BINDINGS)
            bid = self.next_binding_id
            self.next_binding_id += 1
            binding = {"binding_id": bid, "bundle": ref,
                       "selector": dict(selector),
                       "graph_keys": list(graph_keys),
                       "priority": priority}
            self.policy_bindings[bid] = binding
            return deep_copy(binding)

    def list_policy_bindings(self, body):
        with self.lock:
            items = sorted(self.policy_bindings.values(), key=_stack_key)
            return {"bindings": deep_copy(items)}

    def _policy_binding(self, bid):
        b = self.policy_bindings.get(bid)
        if b is None:
            raise policy_not_found("policy binding not found",
                                   binding_id=bid)
        return b

    def get_policy_binding(self, bid, body):
        with self.lock:
            return deep_copy(self._policy_binding(bid))

    def delete_policy_binding(self, bid, body):
        with self.lock:
            b = self._policy_binding(bid)
            del self.policy_bindings[bid]
            out = deep_copy(b)
            out["deleted"] = True
            return out

    def _matching_bindings(self, name, scope):
        return sorted((b for b in self.policy_bindings.values()
                       if _selector_matches(b["selector"], name, scope)),
                      key=_stack_key)

    @staticmethod
    def _target_args(body):
        name = body.get("name")
        if not isinstance(name, str) or name == "":
            raise invalid("name must be a non-empty string", field="name")
        scope = require_scope(body)
        return name, scope

    def policy_stack(self, body):
        name, scope = self._target_args(body)
        with self.lock:
            return {"policy_stack": [_stack_entry(b) for b in
                                     self._matching_bindings(name, scope)]}

    # -- evaluation ------------------------------------------------------

    def _graph(self, target, graph_keys, include_graph):
        """Build the evaluation graph for a binding (caller holds lock)."""
        tname, tscope = target["name"], target["scope"]
        tkey = (tname, scope_key(tscope))
        members = [target]
        truncated = False
        if include_graph:
            for key, s in self.series.items():
                if key == tkey or not s.versions:
                    continue
                if any(s.scope.get(k) != tscope.get(k) for k in graph_keys):
                    continue
                # Active version when there is one; configs that have only
                # drafts so far contribute their latest draft.
                mver = s.active if s.active is not None else len(s.versions)
                try:
                    resolved = Resolver(self).resolve(s.name, s.scope,
                                                      mver, [])
                except ApiError:
                    continue
                members.append({"name": s.name, "scope": dict(s.scope),
                                "version_used": mver,
                                "resolved_config": resolved})
            members.sort(key=lambda m: (m["name"], scope_key(m["scope"])))
            if len(members) > MAX_GRAPH:
                truncated = True
                kept = members[:MAX_GRAPH]
                if not any(m is target for m in kept):
                    kept = kept[:MAX_GRAPH - 1] + [target]
                    kept.sort(key=lambda m: (m["name"],
                                             scope_key(m["scope"])))
                members = kept
        by_name = {}
        for m in members:
            if m["name"] not in by_name:
                by_name[m["name"]] = m
        by_name[tname] = target
        by_name = {k: by_name[k] for k in sorted(by_name)}
        return members, by_name, truncated

    def _evaluate_policies(self, name, scope, version, include_graph=True):
        """Run all matching bindings against (name, scope, version).
        Returns (result, total_error_count). Caller holds the lock."""
        import rego_engine as R
        bindings = self._matching_bindings(name, scope)
        result = {"policy_stack": [_stack_entry(b) for b in bindings],
                  "violations": [],
                  "tally": {"errors": 0, "warnings": 0}}
        if not bindings:
            return result, 0
        s = self.find(name, scope)
        entry = s.get(version)
        resolver = Resolver(self)
        resolved = resolver.resolve(name, scope, version, [])
        target = {"name": name, "scope": dict(scope),
                  "version_used": version, "resolved_config": resolved}
        target_input = {"name": name, "scope": dict(scope),
                        "version_used": version,
                        "resolved_config": resolved,
                        "config": entry["config"],
                        "includes": entry["includes"],
                        "resolution_graph": resolver.graph,
                        "provenance": resolver.graph}
        now = _utc_now()
        deadline = time.monotonic() + EVAL_BUDGET_SECONDS
        graphs = {}
        violations = []
        seen = set()
        graph_truncated = False

        def add(raw, binding, severity, by_name):
            v = self._violation(raw, binding, severity, target, by_name)
            k = compact_json(v)
            if k not in seen:
                seen.add(k)
                violations.append(v)

        def finish(partial=False):
            violations.sort(key=_violation_key)
            errors_total = sum(1 for v in violations
                               if v["severity"] == "error")
            out = dict(result)
            out["violations"] = violations[:MAX_POLICY_VIOLATIONS]
            if len(violations) > MAX_POLICY_VIOLATIONS:
                out["truncated"] = True
            out["tally"] = {
                "errors": sum(1 for v in out["violations"]
                              if v["severity"] == "error"),
                "warnings": sum(1 for v in out["violations"]
                                if v["severity"] == "warn")}
            if graph_truncated:
                out["details"] = {"graph_truncated": True}
            if partial:
                out["partial"] = True
            return out, errors_total

        for binding in bindings:
            gk = tuple(binding["graph_keys"])
            if gk not in graphs:
                graphs[gk] = self._graph(target, binding["graph_keys"],
                                         include_graph)
            members, by_name, trunc = graphs[gk]
            graph_truncated = graph_truncated or trunc
            ref = binding["bundle"]
            compiled = self._bundle(ref["name"], ref["version"])["_compiled"]
            doc = {"target": target_input,
                   "graph": {"by_name": by_name, "members": members,
                             "keys": list(binding["graph_keys"])},
                   "now": now,
                   "policy": {"bundle": dict(ref),
                              "selector": dict(binding["selector"]),
                              "graph_keys": list(binding["graph_keys"]),
                              "priority": binding["priority"]}}
            ev = R.Evaluator(compiled, doc, deadline)
            for entrypoint, severity in (("deny", "error"), ("warn", "warn")):
                try:
                    value, is_coll = R.query(ev, ["guardrails", entrypoint])
                except R.EvalTimeout:
                    partial, _ = finish(partial=True)
                    raise ApiError(408, "evaluation_timeout",
                                   "policy evaluation exceeded the time "
                                   "budget", partial)
                except R.RegoRuntimeError as exc:
                    raise policy_invalid(
                        "policy evaluation failed: %s" % exc.message,
                        reason="runtime_error", bundle=dict(ref),
                        entrypoint="data.guardrails." + entrypoint)
                except RecursionError:
                    raise policy_invalid("policy evaluation failed: "
                                         "recursion too deep",
                                         reason="runtime_error",
                                         bundle=dict(ref))
                if not is_coll or not isinstance(value, list):
                    continue
                for raw in value:
                    add(raw, binding, severity, by_name)
            if time.monotonic() > deadline:
                partial, _ = finish(partial=True)
                raise ApiError(408, "evaluation_timeout",
                               "policy evaluation exceeded the time budget",
                               partial)
        return finish()

    @staticmethod
    def _violation(raw, binding, severity, target, by_name):
        if isinstance(raw, dict):
            rid = raw.get("id", raw.get("rule_id", ""))
            message = raw.get("message", raw.get("msg", ""))
            path = raw.get("path", "")
            tname = raw.get("target", target["name"])
        else:
            rid, path, tname = "", "", target["name"]
            message = raw
        if not isinstance(rid, str):
            rid = compact_json(rid)
        if not isinstance(message, str):
            message = compact_json(message)
        if not isinstance(path, str):
            path = ""
        if isinstance(tname, dict):
            tname = tname.get("name", target["name"])
        if not isinstance(tname, str):
            tname = target["name"]
        member = target if tname == target["name"] else by_name.get(tname)
        if member is not None:
            tref = {"name": member["name"], "scope": dict(member["scope"]),
                    "version_used": member["version_used"]}
        else:
            tref = {"name": tname, "scope": None, "version_used": None}
        evidence = {}
        if isinstance(raw, dict) and isinstance(raw.get("evidence"), dict):
            evidence = deep_copy(raw["evidence"])
        if isinstance(raw, dict):
            for k in ("actual", "expected"):
                if k in raw and k not in evidence:
                    evidence[k] = deep_copy(raw[k])
        if "actual" not in evidence and member is not None and path:
            found, value = _pointer_get(member["resolved_config"], path)
            evidence["actual"] = deep_copy(value) if found else None
        if "expected" not in evidence and \
                isinstance(evidence.get("actual"), bool):
            evidence["expected"] = not evidence["actual"]
        return {"policy": dict(binding["bundle"]), "target": tref,
                "rule_id": rid, "severity": severity, "path": path,
                "message": message, "evidence": evidence}

    def evaluate_policies(self, body):
        name, scope = self._target_args(body)
        version = _int_like(body.get("version"))
        if version is not None and (not is_int(version) or version < 1):
            raise invalid("version must be a positive integer",
                          field="version")
        include_graph = body.get("include_graph", True)
        if include_graph is None:
            include_graph = True
        if not isinstance(include_graph, bool):
            raise invalid("include_graph must be a boolean",
                          field="include_graph")
        override = self._request_schema_ref(body)
        with self.lock:
            s = self.find(name, scope)
            if s is None or not s.versions:
                if not self._matching_bindings(name, scope):
                    return {"policy_stack": [], "violations": [],
                            "tally": {"errors": 0, "warnings": 0}}
                raise not_found("config not found", name=name, scope=scope)
            if version is None:
                version = s.active if s.active is not None \
                    else len(s.versions)
            elif s.get(version) is None:
                raise not_found("version not found", name=name, scope=scope,
                                version=version)
            ref, schema = self.effective_schema(name, scope, override)
            if ref is not None:
                validate_against(schema, s.get(version)["config"], ref)
                validate_against(schema, Resolver(self).resolve(
                    name, scope, version, []), ref)
            result, _ = self._evaluate_policies(name, scope, version,
                                                include_graph)
            return result

    # -- explain ---------------------------------------------------------

    def explain_violation(self, body):
        v = body.get("violation")
        if not isinstance(v, dict):
            raise invalid("violation must be an object", field="violation")
        ref = _parse_bundle_ref(v.get("policy"), "violation.policy")
        target = v.get("target")
        if not isinstance(target, dict):
            raise invalid("violation.target must be an object",
                          field="violation.target")
        tname = target.get("name")
        if not isinstance(tname, str) or tname == "":
            raise invalid("violation.target.name must be a non-empty string",
                          field="violation.target.name")
        tscope = validate_scope(target.get("scope"), "violation.target.scope")
        rule_id = v.get("rule_id")
        if not isinstance(rule_id, str) or rule_id == "":
            raise invalid("violation.rule_id must be a non-empty string",
                          field="violation.rule_id")
        path = v.get("path", "")
        if path is None:
            path = ""
        if not isinstance(path, str):
            raise invalid("violation.path must be a string",
                          field="violation.path")
        version = _int_like(target.get("version_used",
                                       target.get("version")))
        with self.lock:
            bundle = self._bundle(ref["name"], ref["version"])
            s = self.find_or_404(tname, tscope)
            if version is None:
                version = s.active if s.active is not None \
                    else (len(s.versions) or None)
            if version is None or s.get(version) is None:
                raise not_found("version not found", name=tname,
                                scope=tscope, version=version)
            bindings = [b for b in self._matching_bindings(tname, tscope)
                        if b["bundle"] == ref]
            lines = []
            if bindings:
                sel = bindings[0]["selector"]
                lines.append("Selector matched: " + " ".join(
                    "%s=%s" % (k, sel[k]) for k in sorted(sel)))
            else:
                lines.append("Selector matched: none (bundle %s@%d is not "
                             "bound to this target)"
                             % (ref["name"], ref["version"]))
            resolved = Resolver(self).resolve(tname, tscope, version, [])
            found, value = _pointer_get(resolved, path)
            label = "%s@%s" % (tname, "/".join(tscope[k]
                                              for k in sorted(tscope)))
            lines.append("Resolved %s %s = %s"
                         % (label, path or "/",
                            compact_json(value) if found else "undefined"))
            match = None
            if bindings:
                try:
                    result, _ = self._evaluate_policies(tname, tscope,
                                                        version)
                except ApiError:
                    result = {"violations": []}
                for item in result["violations"]:
                    if item["policy"] == ref and \
                            item["rule_id"] == rule_id and \
                            item["target"]["name"] == tname and \
                            (not path or item["path"] == path):
                        match = item
                        break
            custom = self._explain_meta(bundle["data"], rule_id)
            if custom is not None:
                lines.extend(custom)
            elif match is not None and "expected" in match["evidence"]:
                sel = bindings[0]["selector"]
                lines.append("Rule %s expects %s when %s"
                             % (rule_id,
                                compact_json(match["evidence"]["expected"]),
                                " ".join("%s=%s" % (k, sel[k])
                                         for k in sorted(sel))))
            elif match is not None:
                lines.append("Rule %s fired: %s" % (rule_id,
                                                    match["message"]))
            else:
                lines.append("Rule %s did not fire for this target"
                             % rule_id)
            if match is None:
                lines.append("Decision: ALLOW")
            elif match["severity"] == "error":
                lines.append("Decision: DENY (error)")
            else:
                lines.append("Decision: WARN (warn)")
            return {"explain": lines}

    @staticmethod
    def _explain_meta(data, rule_id):
        for container in (data.get("explain"), data.get("rules")):
            if not isinstance(container, dict):
                continue
            meta = container.get(rule_id)
            if isinstance(meta, dict):
                meta = meta.get("explain")
            if isinstance(meta, str):
                return [meta]
            if isinstance(meta, list) and \
                    all(isinstance(x, str) for x in meta):
                return list(meta)
        return None


def _violation_key(v):
    return (v["target"]["name"], v["policy"]["name"], v["policy"]["version"],
            v["rule_id"], v["path"], 0 if v["severity"] == "error" else 1,
            v["message"], compact_json(v))


# --------------------------------------------------------------------------
# Store
# --------------------------------------------------------------------------

class ConfigSeries(object):
    def __init__(self, name, scope):
        self.name = name
        self.scope = dict(scope)
        self.versions = []  # list of dicts {"config":..., "includes":...}
        self.active = None  # int or None
        self.idempotency = {}  # raw body bytes -> version

    def get(self, version):
        if is_int(version) and 1 <= version <= len(self.versions):
            return self.versions[version - 1]
        return None


class Store(WorkflowMixin, PolicyMixin):
    def __init__(self):
        self.lock = threading.RLock()
        self.series = {}
        self.registry = SchemaRegistry()
        self.bindings = {}  # (name, scope_key) -> schema_ref
        self.policies = {}  # (name, scope_key) -> policy dict
        self.proposals = {}  # proposal_id -> proposal dict
        self.series_proposals = {}  # (name, scope_key) -> [proposal_id]
        self.next_proposal_id = 1
        self.bundles = {}  # bundle name -> [bundle version dicts]
        self.policy_bindings = {}  # binding_id -> binding
        self.next_binding_id = 1

    # -- schemas ---------------------------------------------------------

    def create_schema(self, name, body):
        with self.lock:
            return self.registry.create(name, body)

    def list_schema_versions(self, name):
        with self.lock:
            return self.registry.list_versions(name)

    def get_schema(self, name, version):
        with self.lock:
            return self.registry.get(name, version)

    def bind(self, name, body):
        scope = require_scope(body)
        if "schema_ref" not in body:
            raise invalid("schema_ref is required", field="schema_ref")
        ref = parse_schema_ref(body["schema_ref"])
        with self.lock:
            self.registry.lookup(ref)
            self.bindings[(name, scope_key(scope))] = ref
            return {"name": name, "scope": scope, "schema_ref": ref,
                    "active": True}

    def get_binding(self, name, body):
        scope = require_scope(body)
        with self.lock:
            ref = self.bindings.get((name, scope_key(scope)))
            if ref is None:
                raise not_found("no schema bound", name=name, scope=scope)
            return {"name": name, "scope": scope, "schema_ref": dict(ref)}

    @staticmethod
    def _request_schema_ref(body):
        if body.get("schema_ref") is None:
            return None
        return parse_schema_ref(body["schema_ref"])

    def effective_schema(self, name, scope, override):
        """Return (ref, schema) or (None, None). Caller holds the lock."""
        ref = override
        if ref is None:
            ref = self.bindings.get((name, scope_key(scope)))
        if ref is None:
            return None, None
        return dict(ref), self.registry.lookup(ref)

    def find(self, name, scope):
        return self.series.get((name, scope_key(scope)))

    def next_version_for(self, name, body):
        scope = body.get("scope")
        if not isinstance(scope, dict):
            return None
        with self.lock:
            s = self.find(name, scope)
            return 1 if s is None else len(s.versions) + 1

    def find_or_404(self, name, scope):
        s = self.find(name, scope)
        if s is None:
            raise not_found("config not found", name=name, scope=scope)
        return s

    # -- operations ------------------------------------------------------

    def create(self, name, body, raw):
        scope = require_scope(body)
        if any(body.get(k, 0) is None for k in ("config", "raw_config")):
            body = {k: v for k, v in body.items()
                    if not (k in ("config", "raw_config") and v is None)}
        inherits = body.get("inherits_active", False)
        if inherits is None:
            inherits = False
        if not isinstance(inherits, bool):
            raise invalid("inherits_active must be a boolean",
                          field="inherits_active")
        has_config = "config" in body
        has_raw = "raw_config" in body
        has_includes = "includes" in body and body["includes"] is not None
        if has_config and has_raw:
            raise invalid("provide either config or raw_config, not both",
                          field="config")
        if has_config and not isinstance(body["config"], dict):
            raise invalid("config must be a JSON object", field="config")
        submitted = None
        if has_config:
            submitted = _normalize_numbers(body["config"])
        elif has_raw:
            submitted = self._parse_raw_config(body)
            has_config = True
        if has_includes:
            validate_includes(body["includes"])
        override = self._request_schema_ref(body)

        with self.lock:
            series = self.find(name, scope)

            active_entry = None
            if inherits and series is not None and series.active is not None:
                active_entry = series.get(series.active)

            if has_config and active_entry is not None:
                # Inherit omitted fields (at every nesting level) from the
                # active version; the submitted config overrides.
                config = overlay(active_entry["config"], submitted)
            elif has_config:
                config = deep_copy(submitted)
            elif active_entry is not None:
                config = deep_copy(active_entry["config"])
            elif inherits:
                config = {}
            else:
                raise invalid("config is required", field="config")

            if has_includes:
                includes = deep_copy(body["includes"])
            elif active_entry is not None:
                includes = deep_copy(active_entry["includes"])
            else:
                includes = []

            ref, schema = self.effective_schema(name, scope, override)
            if ref is not None:
                validate_against(schema, config, ref)

            if series is None:
                series = ConfigSeries(name, scope)
                self.series[(name, scope_key(scope))] = series
            if len(series.versions) >= MAX_VERSIONS:
                raise conflict("maximum number of versions reached",
                               name=name, scope=scope,
                               max_versions=MAX_VERSIONS)
            series.versions.append({"config": config, "includes": includes})
            version = len(series.versions)
            return self._summary(series, version)

    @staticmethod
    def _parse_raw_config(body):
        raw = body["raw_config"]
        if not isinstance(raw, str):
            raise invalid("raw_config must be a string", field="raw_config")
        fmt = body.get("raw_format")
        if fmt is None:
            raise invalid("raw_format is required", field="raw_format")
        if not isinstance(fmt, str):
            raise ApiError(415, "unsupported_format", "unsupported raw_format",
                           {"raw_format": fmt,
                            "supported": list(CONFIG_FORMATS)})
        try:
            value = parse_raw(raw, fmt, CONFIG_FORMATS, "config")
        except ParseError as exc:
            raise raw_error_to_api(exc, "config")
        if not isinstance(value, dict):
            raise unprocessable("config must be a JSON object",
                                reason="not_an_object",
                                actual=json_type(value))
        return value

    def list_versions(self, name, body):
        scope = require_scope(body)
        with self.lock:
            s = self.find_or_404(name, scope)
            return {
                "name": s.name,
                "scope": s.scope,
                "active_version": s.active,
                "versions": [{"version": i + 1, "active": s.active == i + 1,
                              "status": ("active" if s.active == i + 1
                                         else "draft")}
                             for i in range(len(s.versions))],
            }

    def get_version(self, name, version, body):
        scope = require_scope(body)
        with self.lock:
            s = self.find_or_404(name, scope)
            if s.get(version) is None:
                raise not_found("version not found", name=name,
                                scope=scope, version=version)
            return self._full(s, version)

    def get_active(self, name, body):
        scope = require_scope(body)
        with self.lock:
            s = self.find_or_404(name, scope)
            if s.active is None:
                raise not_found("no active version", name=name, scope=scope)
            return self._full(s, s.active)

    def activate(self, name, version, body):
        scope = require_scope(body)
        pid = self._body_proposal_id(body)
        with self.lock:
            return self._gated_merge(name, scope, version, pid)

    def rollback(self, name, body):
        scope = require_scope(body)
        if "to_version" not in body:
            raise invalid("to_version is required", field="to_version")
        to_version = body["to_version"]
        if not is_int(to_version):
            raise invalid("to_version must be an integer", field="to_version")
        pid = self._body_proposal_id(body)
        with self.lock:
            return self._gated_merge(name, scope, to_version, pid)

    @staticmethod
    def _body_proposal_id(body):
        pid = body.get("proposal_id")
        if pid is None:
            return None
        if not is_int(pid):
            raise invalid("proposal_id must be an integer",
                          field="proposal_id")
        return pid

    def _gated_merge(self, name, scope, version, pid):
        """Activation / rollback: only via an approved, fresh proposal."""
        details = {"name": name, "scope": scope, "version": version}
        if pid is None:
            raise ApiError(409, "approval_required",
                           "an approved proposal is required", details)
        p = self.proposals.get(pid)
        if p is None or p["name"] != name or \
                scope_key(p["scope"]) != scope_key(scope) or \
                p["draft_version"] != version:
            details["proposal_id"] = pid
            raise ApiError(409, "approval_required",
                           "an approved proposal for this version is "
                           "required", details)
        if p["status"] == "merged":
            return deep_copy(p["_merge_result"])
        if p["status"] == "superseded":
            self._check_fresh(p)
        if p["status"] != "approved":
            details["proposal_id"] = pid
            details["status"] = p["status"]
            raise ApiError(409, "approval_required",
                           "proposal is not approved", details)
        return self._merge(p)

    def resolve(self, name, body):
        override = self._request_schema_ref(body)
        with self.lock:
            out = self._resolve(name, body)
            ref, schema = self.effective_schema(name, out["scope"], override)
            if ref is not None:
                validate_against(schema, out["resolved_config"], ref)
                out["validated_against"] = ref
            return out

    def validate(self, name, body):
        scope = require_scope(body)
        override = self._request_schema_ref(body)
        version = body.get("version")
        if version is not None and not is_int(version):
            raise invalid("version must be an integer", field="version")
        mode = body.get("mode")
        if mode is None:
            mode = "resolved"
        if mode not in ("stored", "resolved"):
            raise invalid("mode must be 'stored' or 'resolved'", field="mode")
        with self.lock:
            s = self.find(name, scope)
            if s is None or not s.versions:
                if not self._matching_bindings(name, scope):
                    return {"policy_stack": [], "violations": [],
                            "tally": {"errors": 0, "warnings": 0}}
                raise not_found("config not found", name=name, scope=scope)
            if version is None:
                version = s.active if s.active is not None \
                    else len(s.versions)
            elif s.get(version) is None:
                raise not_found("version not found", name=name, scope=scope,
                                version=version)
            ref, schema = self.effective_schema(name, scope, override)
            if ref is None:
                raise ApiError(404, "schema_not_bound",
                               "no schema bound to this config",
                               {"name": name, "scope": scope})
            if mode == "stored":
                instance = s.get(version)["config"]
            else:
                resolver = Resolver(self)
                instance = resolver.resolve(name, scope, version, [])
            validate_against(schema, instance, ref)
            return {"name": s.name, "scope": s.scope,
                    "version_used": version, "mode": mode, "valid": True,
                    "validated_against": ref}

    def _resolve(self, name, body):
        scope = require_scope(body)
        version = body.get("version")
        if version is not None and not is_int(version):
            raise invalid("version must be an integer", field="version")
        dry_run = body.get("dry_run", False)
        if dry_run is None:
            dry_run = False
        if not isinstance(dry_run, bool):
            raise invalid("dry_run must be a boolean", field="dry_run")

        inline = None
        if dry_run and ("config" in body or "includes" in body):
            config = body.get("config", {})
            if config is None:
                config = {}
            if not isinstance(config, dict):
                raise invalid("config must be a JSON object", field="config")
            includes = body.get("includes")
            if includes is None:
                includes = []
            validate_includes(includes)
            inline = {"config": config, "includes": includes}

        with self.lock:
            resolver = Resolver(self)
            if inline is not None:
                resolved = resolver.resolve_entry(name, scope, None, inline,
                                                  [])
                return {
                    "name": name,
                    "scope": scope,
                    "version_used": None,
                    "resolved_config": resolved,
                    "resolution_graph": resolver.graph,
                }
            s = self.find(name, scope)
            if version is None:
                if s is None or s.active is None:
                    if dry_run:
                        return {
                            "name": name,
                            "scope": scope,
                            "version_used": None,
                            "resolved_config": {},
                            "resolution_graph": [],
                        }
                    raise not_found("config not found", name=name,
                                    scope=scope)
                version = s.active
            else:
                if s is None:
                    raise not_found("config not found", name=name,
                                    scope=scope)
                if s.get(version) is None:
                    raise not_found("version not found", name=name,
                                    scope=scope, version=version)
            resolved = resolver.resolve(name, scope, version, [])
            return {
                "name": s.name,
                "scope": s.scope,
                "version_used": version,
                "resolved_config": resolved,
                "resolution_graph": resolver.graph,
            }

    # -- views -----------------------------------------------------------

    @staticmethod
    def _summary(s, version):
        return {"name": s.name, "scope": s.scope, "version": version,
                "active": s.active == version,
                "status": "active" if s.active == version else "draft"}

    @staticmethod
    def _full(s, version):
        entry = s.get(version)
        out = Store._summary(s, version)
        out["config"] = entry["config"]
        out["includes"] = entry["includes"]
        return out


class Resolver(object):
    def __init__(self, store):
        self.store = store
        self.graph = []
        self.seen = set()
        self.cache = {}

    def resolve(self, name, scope, version, stack):
        s = self.store.find(name, scope)
        entry = s.get(version) if s is not None else None
        if entry is None:
            raise not_found("referenced config version not found",
                            name=name, scope=scope, version=version)
        return self.resolve_entry(name, scope, version, entry, stack)

    def resolve_entry(self, name, scope, version, entry, stack):
        node = (name, scope_key(scope), version)
        if node in self.cache:
            # Already fully resolved during this request: reuse the result.
            return deep_copy(self.cache[node])
        stack = stack + [{"name": name, "scope": scope,
                          "version": version, "key": node}]
        acc = {}
        for ref in entry["includes"]:
            ref_name = ref["name"]
            ref_scope = ref["scope"]
            ref_version = ref.get("version")
            target = self.store.find(ref_name, ref_scope)
            if target is None:
                raise not_found("included config not found",
                                name=ref_name, scope=ref_scope,
                                included_by={"name": name, "scope": scope,
                                             "version": version})
            if ref_version is None:
                if target.active is None:
                    raise not_found("included config has no active version",
                                    name=ref_name, scope=ref_scope)
                ref_version = target.active
            elif target.get(ref_version) is None:
                raise not_found("included config version not found",
                                name=ref_name, scope=ref_scope,
                                version=ref_version)
            ref_node = (ref_name, scope_key(ref_scope), ref_version)
            for i, frame in enumerate(stack):
                if frame["key"] == ref_node:
                    cycle = [{"name": f["name"], "scope": f["scope"],
                              "version": f["version"]} for f in stack[i:]]
                    cycle.append({"name": ref_name, "scope": ref_scope,
                                  "version": ref_version})
                    raise ApiError(409, "cycle_detected",
                                   "include cycle detected",
                                   {"cycle": cycle})
            if len(stack) > MAX_INCLUDE_DEPTH:
                raise unprocessable("maximum include depth exceeded",
                                    reason="max_depth",
                                    max_depth=MAX_INCLUDE_DEPTH)
            included = self.resolve(ref_name, ref_scope, ref_version, stack)
            acc = deep_merge(acc, included)
        acc = deep_merge(acc, entry["config"])
        self.cache[node] = acc
        if node not in self.seen:
            self.seen.add(node)
            self.graph.append({"name": name, "scope": dict(scope),
                               "version_used": version})
        return deep_copy(acc)


# --------------------------------------------------------------------------
# HTTP layer
# --------------------------------------------------------------------------

STORE = Store()

VERSION_RE = re.compile(r"^-?[0-9]+$")


def parse_version_segment(text):
    if not VERSION_RE.match(text):
        raise invalid("version must be an integer", version=text)
    return int(text)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ConfigServer/1.0"

    def log_message(self, fmt, *args):  # quiet
        pass

    def _send(self, status, payload):
        body = canonical_dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_error(self, err):
        self._send(err.status, {"error": {"code": err.code,
                                          "message": err.message,
                                          "details": err.details}})

    def _read_chunked(self):
        data = b""
        while True:
            line = self.rfile.readline(65537)
            try:
                size = int(line.split(b";", 1)[0].strip() or b"0", 16)
            except ValueError:
                raise invalid("invalid chunked encoding")
            if size == 0:
                while True:
                    trailer = self.rfile.readline(65537)
                    if trailer in (b"\r\n", b"\n", b""):
                        break
                return data
            data += self.rfile.read(size)
            self.rfile.readline(65537)
            if len(data) > MAX_BODY_BYTES:
                self.close_connection = True
                raise ApiError(413, "too_large", "request body too large",
                               {"max_bytes": MAX_BODY_BYTES})

    def _read_body(self):
        cached = getattr(self, "_body_cache", None)
        if cached is not None:
            return cached
        self._body_cache = self._read_body_raw()
        return self._body_cache

    def _read_body_raw(self):
        length = self.headers.get("Content-Length")
        if length is None:
            te = (self.headers.get("Transfer-Encoding") or "").lower()
            if "chunked" in te:
                return self._read_chunked()
            return b""
        try:
            n = int(length)
        except ValueError:
            raise invalid("invalid Content-Length header")
        if n < 0:
            raise invalid("invalid Content-Length header")
        if n > MAX_BODY_BYTES:
            # Drain (bounded) so the client sees the response cleanly.
            self.close_connection = True
            remaining = min(n, 16 * MAX_BODY_BYTES)
            while remaining > 0:
                chunk = self.rfile.read(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
            raise ApiError(413, "too_large", "request body too large",
                           {"max_bytes": MAX_BODY_BYTES, "size": n})
        return self.rfile.read(n) if n else b""

    def _handle(self, method):
        self._body_cache = None
        try:
            # Always consume the request body up front so that early errors
            # (unknown route, wrong method, ...) never leave unread bytes on
            # a keep-alive connection.
            self._read_body()
            path = urlsplit(self.path).path
            if path == "/healthz":
                if method != "GET":
                    raise ApiError(405, "method_not_allowed",
                                   "method not allowed")
                self._send(200, {"ok": True})
                return
            prefix = "/v1/configs/"
            if path in ("/v1/configs", "/v1/configs/", "/v1/configs:create"):
                if method != "POST":
                    raise ApiError(405, "method_not_allowed",
                                   "method not allowed", {"method": method})
                raw = self._read_body()
                body = parse_json(raw)
                if not isinstance(body, dict):
                    raise invalid("request body must be a JSON object")
                name = body.get("name")
                if not isinstance(name, str) or name == "":
                    raise invalid("name must be a non-empty string",
                                  field="name")
                self._send(201, STORE.create(name, body, raw))
                return
            schema_prefix = "/v1/schemas/"
            proposal_prefix = "/v1/proposals/"
            policy_prefix = "/v1/policies/"
            if path.startswith(policy_prefix):
                if method != "POST":
                    raise ApiError(405, "method_not_allowed",
                                   "method not allowed", {"method": method})
                raw = self._read_body()
                if not raw.strip():
                    raw = b"{}"
                body = parse_json(raw)
                if not isinstance(body, dict):
                    raise invalid("request body must be a JSON object")
                status, payload = self._dispatch_policy(
                    path[len(policy_prefix):], body)
                self._send(status, payload)
                return
            if path.startswith(schema_prefix):
                prefix = schema_prefix
            elif path.startswith(proposal_prefix):
                prefix = proposal_prefix
            elif not path.startswith(prefix):
                raise not_found("route not found", path=path)
            if method != "POST":
                raise ApiError(405, "method_not_allowed",
                               "method not allowed", {"method": method})
            raw = self._read_body()
            if prefix == proposal_prefix and not raw.strip():
                raw = b"{}"
            body = parse_json(raw)
            if not isinstance(body, dict):
                raise invalid("request body must be a JSON object")
            if prefix == proposal_prefix:
                status, payload = self._dispatch_proposal(
                    path[len(prefix):], body)
            elif prefix == schema_prefix:
                status, payload = self._dispatch_schema(
                    path[len(prefix):], body)
            else:
                query = urlsplit(self.path).query
                if "scope" not in body and query:
                    from urllib.parse import parse_qsl
                    qs = dict(parse_qsl(query))
                    if qs:
                        body = dict(body)
                        body["scope"] = qs
                status, payload = self._dispatch(path[len(prefix):], body,
                                                 raw)
            self._send(status, payload)
        except ApiError as err:
            self._send_error(err)
        except Exception as exc:  # pragma: no cover - safety net
            self._send_error(ApiError(500, "internal",
                                      "internal server error",
                                      {"reason": str(exc)}))

    def _dispatch(self, rest, body, raw):
        segments = rest.split("/")
        if len(segments) == 1:
            seg = segments[0]
            if ":" not in seg and "%3a" in seg.lower():
                seg = re.sub("%3[aA]", ":", seg)
            action = None
            if ":" in seg:
                head, tail = seg.rsplit(":", 1)
                if tail in ACTIONS:
                    seg, action = head, tail
            name = unquote(seg)
            if name == "":
                raise invalid("config name must be non-empty")
            if action is None or action == "create":
                return 201, STORE.create(name, body, raw)
            if action == "versions":
                return 200, STORE.list_versions(name, body)
            if action == "active":
                return 200, STORE.get_active(name, body)
            if action == "rollback":
                return 200, STORE.rollback(name, body)
            if action == "bind":
                return 200, STORE.bind(name, body)
            if action == "validate":
                return 200, STORE.validate(name, body)
            if action == "policy":
                return 200, STORE.policy(name, body)
            if action == "proposals":
                return 200, STORE.list_proposals(name, body)
            if action == "propose":
                version = body.get("version", body.get("draft_version"))
                if isinstance(version, float) and version.is_integer():
                    version = int(version)
                if not is_int(version) or version < 1:
                    raise invalid("version must be a positive integer",
                                  field="version")
                return 201, STORE.propose(name, version, body)
            return 200, STORE.resolve(name, body)
        if len(segments) == 2:
            name = unquote(segments[0])
            if name == "":
                raise invalid("config name must be non-empty")
            vseg = segments[1]
            if vseg in ("", "versions", "versions:create", "drafts",
                        "drafts:create"):
                return 201, STORE.create(name, body, raw)
            if vseg == "versions:list":
                return 200, STORE.list_versions(name, body)
            if vseg == "schema":
                return 200, STORE.get_binding(name, body)
            if vseg in ("proposals:list", "proposals"):
                return 200, STORE.list_proposals(name, body)
            return self._version_action(name, vseg, body)
        if len(segments) == 3 and segments[1] == "versions":
            name = unquote(segments[0])
            if name == "":
                raise invalid("config name must be non-empty")
            return self._version_action(name, segments[2], body)
        raise not_found("route not found")

    @staticmethod
    def _version_action(name, vseg, body):
        vseg = unquote(vseg)
        action = None
        if ":" in vseg:
            vseg, action = vseg.split(":", 1)
        version = parse_version_segment(vseg)
        if action is None or action == "create":
            if action == "create" or (
                    body.get("config") is not None or
                    body.get("raw_config") is not None) and \
                    STORE.next_version_for(name, body) == version:
                return 201, STORE.create(name, body, None)
            return 200, STORE.get_version(name, version, body)
        if action == "activate":
            return 200, STORE.activate(name, version, body)
        if action == "propose":
            return 201, STORE.propose(name, version, body)
        if action in ("resolve", "validate"):
            body = dict(body)
            body["version"] = version
            if action == "resolve":
                return 200, STORE.resolve(name, body)
            return 200, STORE.validate(name, body)
        raise not_found("route not found", action=action)

    def _dispatch_proposal(self, rest, body):
        rest = unquote(rest)
        seg, _, action = rest.partition(":")
        if "/" in seg or not action:
            raise not_found("route not found")
        if not re.match(r"^[0-9]+$", seg):
            raise invalid("proposal_id must be a positive integer",
                          proposal_id=seg)
        pid = int(seg)
        if action == "get":
            return 200, STORE.get_proposal(pid, body)
        if action == "review":
            return 200, STORE.review(pid, body)
        if action == "merge":
            return 200, STORE.merge(pid, body)
        if action == "withdraw":
            return 200, STORE.withdraw(pid, body)
        raise not_found("route not found", action=action)

    @staticmethod
    def _dispatch_policy(rest, body):
        segments = rest.split("/")
        first = unquote(segments[0])
        if len(segments) == 1:
            if first == "bindings":
                return 201, STORE.create_policy_binding(body)
            if first in ("bindings:list",):
                return 200, STORE.list_policy_bindings(body)
            if first == "stack":
                return 200, STORE.policy_stack(body)
            if first == "evaluate":
                return 200, STORE.evaluate_policies(body)
            if first == "explain":
                return 200, STORE.explain_violation(body)
            raise not_found("route not found")
        if first == "bindings" and len(segments) == 2:
            seg, _, action = unquote(segments[1]).partition(":")
            if not re.match(r"^[0-9]+$", seg):
                raise policy_not_found("policy binding not found",
                                       binding_id=seg)
            bid = int(seg)
            if action in ("", "get"):
                return 200, STORE.get_policy_binding(bid, body)
            if action == "delete":
                return 200, STORE.delete_policy_binding(bid, body)
            raise not_found("route not found", action=action)
        if first == "bundles" and len(segments) >= 3:
            name = unquote(segments[1])
            if name == "":
                raise invalid("bundle name must be non-empty")
            tail = unquote(segments[2])
            if len(segments) == 3:
                if tail == "versions":
                    return 201, STORE.create_bundle(name, body)
                if tail == "versions:list":
                    return 200, STORE.list_bundle_versions(name, body)
                raise not_found("route not found")
            if len(segments) == 4 and tail == "versions":
                vseg, _, action = unquote(segments[3]).partition(":")
                if action not in ("", "get"):
                    raise not_found("route not found", action=action)
                if not VERSION_RE.match(vseg):
                    raise invalid("version must be an integer",
                                  version=vseg)
                return 200, STORE.get_bundle_version(name, int(vseg), body)
        raise not_found("route not found")

    def _dispatch_schema(self, rest, body):
        segments = rest.split("/")
        name = unquote(segments[0])
        if name == "":
            raise invalid("schema name must be non-empty")
        if len(segments) == 1:
            return 201, STORE.create_schema(name, body)
        if len(segments) == 2:
            seg = unquote(segments[1])
            if seg == "versions":
                return 200, STORE.list_schema_versions(name)
            return 200, STORE.get_schema(name, parse_version_segment(seg))
        raise not_found("route not found")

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
