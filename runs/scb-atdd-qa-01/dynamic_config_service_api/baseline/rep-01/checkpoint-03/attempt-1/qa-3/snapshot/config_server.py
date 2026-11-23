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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

MAX_BODY_BYTES = 1024 * 1024
MAX_INCLUDE_DEPTH = 64
MAX_VERSIONS = 10000

ACTIONS = ("versions", "active", "rollback", "resolve", "bind", "validate",
           "policy", "propose", "proposals")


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


class Store(WorkflowMixin):
    def __init__(self):
        self.lock = threading.RLock()
        self.series = {}
        self.registry = SchemaRegistry()
        self.bindings = {}  # (name, scope_key) -> schema_ref
        self.policies = {}  # (name, scope_key) -> policy dict
        self.proposals = {}  # proposal_id -> proposal dict
        self.series_proposals = {}  # (name, scope_key) -> [proposal_id]
        self.next_proposal_id = 1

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

    def find_or_404(self, name, scope):
        s = self.find(name, scope)
        if s is None:
            raise not_found("config not found", name=name, scope=scope)
        return s

    # -- operations ------------------------------------------------------

    def create(self, name, body, raw):
        scope = require_scope(body)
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
            s = self.find_or_404(name, scope)
            if version is None:
                if s.active is None:
                    raise not_found("no active version", name=name,
                                    scope=scope)
                version = s.active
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

    def _read_body(self):
        length = self.headers.get("Content-Length")
        if length is None:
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
        try:
            path = urlsplit(self.path).path
            if path == "/healthz":
                if method != "GET":
                    raise ApiError(405, "method_not_allowed",
                                   "method not allowed")
                self._send(200, {"ok": True})
                return
            prefix = "/v1/configs/"
            schema_prefix = "/v1/schemas/"
            proposal_prefix = "/v1/proposals/"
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
            if action is None:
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
        if action is None:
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
