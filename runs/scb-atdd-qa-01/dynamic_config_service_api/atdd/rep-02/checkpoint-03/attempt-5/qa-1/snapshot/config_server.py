"""Versioned JSON configuration service.

Single-process HTTP/JSON service storing immutable config versions per
(name, scope) pair, include-based resolution, schemas, and a proposal/review
workflow that gates activation behind an approval quorum.
"""

import argparse
import copy
import datetime
import json
import math
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

import jsonschema
import referencing.exceptions
import yaml
from jsonschema import Draft202012Validator

try:  # Python 3.11+
    import tomllib
except ImportError:  # pragma: no cover
    import tomli as tomllib

MAX_BODY = 1024 * 1024
MAX_SCHEMA_VERSIONS = 1000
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


# --------------------------------------------------------------------------- raw parsing


def _unprocessable(message, reason, **extra):
    details = {"reason": reason}
    details.update(extra)
    return ApiError("unprocessable", message, details)


def _yaml_feature(feature):
    return _unprocessable(
        "YAML feature not allowed: %s" % feature, "yaml_feature_not_allowed", feature=feature
    )


def parse_raw_json(text):
    try:
        return json.loads(text, parse_constant=_reject_constant, parse_float=_finite_float)
    except ApiError:
        raise
    except (ValueError, RecursionError) as exc:
        raise _unprocessable("raw JSON is invalid", "invalid_json", error=str(exc))


def _finite_float(text):
    value = float(text)
    if not math.isfinite(value):
        raise _unprocessable("number is not representable", "non_json_type", value=text)
    return value


_YAML_TAG = "tag:yaml.org,2002:"
_YAML_CORE_SCALAR_TAGS = {_YAML_TAG + t for t in ("str", "int", "float", "bool", "null")}
_Y_NULL = re.compile(r"^(?:~|null|Null|NULL|)$")
_Y_TRUE = re.compile(r"^(?:true|True|TRUE)$")
_Y_FALSE = re.compile(r"^(?:false|False|FALSE)$")
_Y_INT10 = re.compile(r"^[-+]?[0-9]+$")
_Y_INT8 = re.compile(r"^0o[0-7]+$")
_Y_INT16 = re.compile(r"^0x[0-9a-fA-F]+$")
_Y_FLOAT = re.compile(r"^[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?$")
_Y_SPECIAL_FLOAT = re.compile(r"^(?:[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$")


def _yaml_resolve_plain(value):
    """YAML 1.2 core schema resolution of a plain scalar."""
    if _Y_NULL.match(value):
        return None
    if _Y_TRUE.match(value):
        return True
    if _Y_FALSE.match(value):
        return False
    if _Y_INT10.match(value):
        return int(value)
    if _Y_INT8.match(value):
        return int(value[2:], 8)
    if _Y_INT16.match(value):
        return int(value[2:], 16)
    if _Y_FLOAT.match(value):
        return float(value)
    if _Y_SPECIAL_FLOAT.match(value):
        raise _unprocessable("YAML value is not representable in JSON", "non_json_type", value=value)
    return value


def _yaml_scalar(ev):
    tag = ev.tag
    if tag is not None and tag != "!":
        if tag not in _YAML_CORE_SCALAR_TAGS:
            raise _yaml_feature("tag")
        if tag == _YAML_TAG + "str":
            return ev.value
        value = _yaml_resolve_plain(ev.value)
        expected = {
            "int": lambda v: isinstance(v, int) and not isinstance(v, bool),
            "float": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
            "bool": lambda v: isinstance(v, bool),
            "null": lambda v: v is None,
        }[tag[len(_YAML_TAG):]]
        if not expected(value):
            raise _unprocessable("YAML scalar does not match its tag", "invalid_yaml", tag=tag)
        if tag == _YAML_TAG + "float":
            value = float(value)
        return value
    if tag is None and ev.implicit[0] and ev.style is None:
        return _yaml_resolve_plain(ev.value)
    return ev.value


def _yaml_build(events, i):
    ev = events[i]
    if isinstance(ev, yaml.AliasEvent):
        raise _yaml_feature("alias")
    if getattr(ev, "anchor", None) is not None:
        raise _yaml_feature("anchor")
    if isinstance(ev, yaml.ScalarEvent):
        return _yaml_scalar(ev), i + 1
    if isinstance(ev, yaml.SequenceStartEvent):
        if ev.tag not in (None, "!", _YAML_TAG + "seq"):
            raise _yaml_feature("tag")
        out = []
        i += 1
        while not isinstance(events[i], yaml.SequenceEndEvent):
            item, i = _yaml_build(events, i)
            out.append(item)
        return out, i + 1
    if isinstance(ev, yaml.MappingStartEvent):
        if ev.tag not in (None, "!", _YAML_TAG + "map"):
            raise _yaml_feature("tag")
        out = {}
        i += 1
        while not isinstance(events[i], yaml.MappingEndEvent):
            kev = events[i]
            if (
                isinstance(kev, yaml.ScalarEvent)
                and kev.value == "<<"
                and kev.tag is None
                and kev.style is None
            ):
                raise _yaml_feature("merge_key")
            if not isinstance(kev, (yaml.ScalarEvent, yaml.AliasEvent)):
                raise _yaml_feature("non_string_key")
            key, i = _yaml_build(events, i)
            if not isinstance(key, str):
                raise _yaml_feature("non_string_key")
            if key in out:
                raise _unprocessable("duplicate YAML mapping key", "duplicate_key", key=key)
            value, i = _yaml_build(events, i)
            out[key] = value
        return out, i + 1
    raise _unprocessable("unexpected YAML structure", "invalid_yaml")


def parse_raw_yaml(text):
    try:
        events = list(yaml.parse(text, Loader=yaml.SafeLoader))
    except yaml.YAMLError as exc:
        raise _unprocessable("raw YAML is invalid", "invalid_yaml", error=str(exc))
    docs = []
    i = 0
    try:
        while i < len(events):
            ev = events[i]
            if isinstance(ev, yaml.DocumentStartEvent):
                value, i = _yaml_build(events, i + 1)
                docs.append(value)
            i += 1
    except RecursionError:
        raise _unprocessable("raw YAML is nested too deeply", "invalid_yaml")
    if len(docs) > 1:
        raise _unprocessable("raw YAML must contain a single document", "multiple_documents")
    return docs[0] if docs else None


def _toml_check(value, path):
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        raise _unprocessable(
            "TOML value is not representable in JSON", "non_json_type", path=json_pointer(path)
        )
    if isinstance(value, float) and not math.isfinite(value):
        raise _unprocessable(
            "TOML value is not representable in JSON", "non_json_type", path=json_pointer(path)
        )
    if isinstance(value, dict):
        for k, v in value.items():
            _toml_check(v, path + [k])
    elif isinstance(value, list):
        for idx, v in enumerate(value):
            _toml_check(v, path + [str(idx)])


def parse_raw_toml(text):
    try:
        data = tomllib.loads(text)
    except (tomllib.TOMLDecodeError, RecursionError) as exc:
        raise _unprocessable("raw TOML is invalid", "invalid_toml", error=str(exc))
    _toml_check(data, [])
    return data


RAW_PARSERS = {"json": parse_raw_json, "yaml": parse_raw_yaml, "toml": parse_raw_toml}


def parse_raw(raw, fmt, allowed, field):
    if fmt is None:
        raise ApiError("invalid_input", "raw_format is required", {"field": "raw_format"})
    if not isinstance(fmt, str) or fmt not in allowed:
        raise ApiError(
            "unsupported_format",
            "unsupported raw_format",
            {"raw_format": fmt, "supported": list(allowed)},
        )
    if not isinstance(raw, str):
        raise ApiError("invalid_input", "%s must be a string" % field, {"field": field})
    if len(raw.encode("utf-8")) > MAX_BODY:
        raise ApiError("too_large", "%s exceeds 1 MiB" % field, {"max_bytes": MAX_BODY})
    return _normalize_numbers(RAW_PARSERS[fmt](raw))


# --------------------------------------------------------------------------- json schema


def _json_type(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "integer" if value.is_integer() else "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    return "object"


def _resolve_local_pointer(doc, fragment):
    node = doc
    if fragment == "":
        return True
    if not fragment.startswith("/"):
        return True  # plain-name anchor; resolved by the validator
    for part in fragment[1:].split("/"):
        part = unquote(part).replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        else:
            return False
    return True


def _check_refs(doc, node):
    if isinstance(node, dict):
        for k, v in node.items():
            if k in ("$ref", "$dynamicRef") and isinstance(v, str):
                if not v.startswith("#"):
                    raise ApiError(
                        "schema_invalid",
                        "only in-document $ref is allowed",
                        {"reason": "external_ref_not_allowed", "ref": v},
                    )
                if not _resolve_local_pointer(doc, v[1:]):
                    raise ApiError(
                        "schema_invalid",
                        "unresolvable $ref",
                        {"reason": "unresolvable_ref", "ref": v},
                    )
            _check_refs(doc, v)
    elif isinstance(node, list):
        for v in node:
            _check_refs(doc, v)


def check_schema(schema):
    if not isinstance(schema, (dict, bool)):
        raise ApiError(
            "schema_invalid", "schema must be a JSON object or boolean", {"reason": "not_an_object"}
        )
    try:
        Draft202012Validator.check_schema(schema)
    except jsonschema.exceptions.SchemaError as exc:
        raise ApiError(
            "schema_invalid",
            "schema is not a valid JSON Schema 2020-12 document",
            {
                "reason": "metaschema",
                "path": json_pointer([str(p) for p in exc.absolute_path]),
                "rule": str(exc.validator),
                "message": exc.message,
            },
        )
    except RecursionError:
        raise ApiError("schema_invalid", "schema is nested too deeply", {"reason": "too_deep"})
    _check_refs(schema, schema)


def validate_against(schema, instance):
    """Raise validation_failed with the lexicographically smallest failing path."""
    try:
        errors = list(Draft202012Validator(schema).iter_errors(instance))
    except (jsonschema.exceptions.SchemaError, referencing.exceptions.Unresolvable) as exc:
        raise ApiError("schema_invalid", "schema could not be applied", {"reason": str(exc)})
    if not errors:
        return
    best = None
    for err in errors:
        path = json_pointer([str(p) for p in err.absolute_path])
        key = (path, str(err.validator), err.message)
        if best is None or key < best[0]:
            best = (key, err)
    (path, rule, message), err = best
    details = {"path": path, "rule": rule}
    if rule == "type":
        details["expected"] = err.validator_value
        details["actual"] = _json_type(err.instance)
    elif rule == "required" and isinstance(err.instance, dict):
        missing = sorted(p for p in err.validator_value if p not in err.instance)
        if missing:
            details["missing"] = missing[0]
    else:
        details["reason"] = message
    raise ApiError("validation_failed", "Config does not conform to schema", details)


def validate_schema_ref(ref, field="schema_ref"):
    if not isinstance(ref, dict):
        raise ApiError("invalid_input", "%s must be an object" % field, {"field": field})
    unknown = set(ref) - {"name", "version"}
    if unknown:
        raise ApiError(
            "invalid_input", "unknown fields in %s" % field, {"field": field, "unknown": sorted(unknown)}
        )
    name = validate_name(ref.get("name"), field + ".name")
    version = validate_version_int(ref.get("version"), field + ".version")
    return {"name": name, "version": version}


# --------------------------------------------------------------------------- store


def require_active(pair):
    if pair.active is None:
        raise ApiError(
            "not_found",
            "config has no active version",
            {"name": pair.name, "scope": pair.scope},
        )
    return pair.active


def version_status(pair, version):
    if pair.active == version:
        return "active"
    if pair.versions[version - 1].get("merged"):
        return "inactive"
    return "draft"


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
        self.schemas = {}  # schema_name -> [schema, ...] (index = version - 1)
        self.bindings = {}  # (name, scope_key) -> {"name":..., "version":...}

    # ---- schemas

    def add_schema(self, name, schema):
        with self.lock:
            versions = self.schemas.setdefault(name, [])
            if len(versions) >= MAX_SCHEMA_VERSIONS:
                raise ApiError(
                    "conflict",
                    "maximum number of schema versions reached",
                    {"name": name, "max_versions": MAX_SCHEMA_VERSIONS},
                )
            versions.append(copy.deepcopy(schema))
            return len(versions)

    def schema_versions(self, name):
        with self.lock:
            versions = self.schemas.get(name)
            if not versions:
                raise ApiError("not_found", "schema not found", {"name": name})
            return len(versions)

    def get_schema(self, name, version, missing_version_code="not_found"):
        with self.lock:
            versions = self.schemas.get(name)
            if not versions:
                raise ApiError("not_found", "schema not found", {"name": name})
            if version < 1 or version > len(versions):
                raise ApiError(
                    missing_version_code,
                    "schema version not found",
                    {"name": name, "version": version},
                )
            return versions[version - 1]

    def bind(self, name, scope, ref):
        with self.lock:
            self.get_schema(ref["name"], ref["version"], "conflict")
            self.bindings[(name, scope_key(scope))] = dict(ref)

    def get_binding(self, name, scope):
        with self.lock:
            ref = self.bindings.get((name, scope_key(scope)))
            return dict(ref) if ref else None

    def effective_schema(self, name, scope, body):
        """Return (ref, schema) or (None, None)."""
        with self.lock:
            if body.get("schema_ref") is not None:
                ref = validate_schema_ref(body["schema_ref"])
            else:
                ref = self.get_binding(name, scope)
                if ref is None:
                    return None, None
            return ref, self.get_schema(ref["name"], ref["version"])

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
            body = require_object(body)
            unknown = set(body) - {
                "scope",
                "config",
                "includes",
                "inherits_active",
                "raw_config",
                "raw_format",
                "schema_ref",
                "activate",
            }
            if unknown:
                raise ApiError("invalid_input", "unknown fields in body", {"unknown": sorted(unknown)})
            if "scope" not in body:
                raise ApiError("invalid_input", "scope is required", {"field": "scope"})
            scope = validate_scope(body["scope"])
            inherits = body.get("inherits_active", False)
            activate = body.get("activate", True)
            if not isinstance(activate, bool):
                raise ApiError("invalid_input", "activate must be a boolean", {"field": "activate"})
            if not isinstance(inherits, bool):
                raise ApiError("invalid_input", "inherits_active must be a boolean", {"field": "inherits_active"})

            if "raw_config" in body or "raw_format" in body:
                if "config" in body:
                    raise ApiError(
                        "invalid_input",
                        "config and raw_config are mutually exclusive",
                        {"field": "raw_config"},
                    )
                if "raw_config" not in body:
                    raise ApiError("invalid_input", "raw_config is required", {"field": "raw_config"})
                parsed = parse_raw(
                    body["raw_config"], body.get("raw_format"), ("json", "yaml", "toml"), "raw_config"
                )
                if not isinstance(parsed, dict):
                    raise ApiError(
                        "unprocessable",
                        "parsed config must be a JSON object",
                        {"reason": "not_an_object", "actual": _json_type(parsed)},
                    )
                body = dict(body)
                body["config"] = parsed

            schema_ref, schema = self.effective_schema(name, scope, body)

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

            if schema_ref is not None:
                validate_against(schema, _normalize_numbers(config))

            if pair is None:
                pair = Pair(name, scope)
                self.pairs[key] = pair
            if len(pair.versions) >= MAX_VERSIONS:
                raise ApiError(
                    "conflict",
                    "maximum number of versions reached",
                    {"name": name, "scope": scope, "max_versions": MAX_VERSIONS},
                )
            # every new version is an inactive draft; activation only
            # happens through an approved proposal (the legacy `activate`
            # flag is accepted but ignored)
            pair.versions.append({"config": config, "includes": includes, "merged": False})
            version = len(pair.versions)
            return pair, version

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
                version = require_active(pair)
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
            version = require_active(pair)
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
        "status": version_status(pair, version),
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
                {"version": i, "active": pair.active == i, "status": version_status(pair, i)}
                for i in range(1, len(pair.versions) + 1)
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
        return 200, raw_version(pair, require_active(pair))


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
    schema_ref, schema = STORE.effective_schema(name, scope, body)
    out = {
        "name": name,
        "scope": scope,
        "version_used": version_used,
        "resolved_config": resolved,
        "resolution_graph": graph,
    }
    if schema_ref is not None:
        validate_against(schema, _normalize_numbers(resolved))
        out["validated_against"] = schema_ref
    return 200, out


def h_bind(name, body):
    body = require_object(body)
    scope = body_scope(body)
    if "schema_ref" not in body:
        raise ApiError("invalid_input", "schema_ref is required", {"field": "schema_ref"})
    ref = validate_schema_ref(body["schema_ref"])
    STORE.bind(name, scope, ref)
    return 200, {"name": name, "scope": scope, "schema_ref": ref, "active": True}


def h_binding(name, body):
    scope = body_scope(require_object(body))
    ref = STORE.get_binding(name, scope)
    if ref is None:
        raise ApiError("not_found", "no schema bound", {"name": name, "scope": scope})
    return 200, {"name": name, "scope": scope, "schema_ref": ref}


def h_validate(name, body):
    body = require_object(body)
    scope = body_scope(body)
    version = body.get("version")
    if version is not None:
        version = validate_version_int(version, "version")
    mode = body.get("mode", "resolved")
    if mode is None:
        mode = "resolved"
    if mode not in ("stored", "resolved"):
        raise ApiError("invalid_input", "mode must be 'stored' or 'resolved'", {"field": "mode"})
    with STORE.lock:
        pair = STORE.get_pair(name, scope)
        if version is not None:
            STORE.get_version(pair, version)
        schema_ref, schema = STORE.effective_schema(name, scope, body)
        if schema_ref is None:
            raise ApiError(
                "schema_not_bound", "no schema bound to this config", {"name": name, "scope": scope}
            )
        if mode == "stored":
            version_used = version if version is not None else require_active(pair)
            instance = pair.versions[version_used - 1]["config"]
        else:
            version_used, instance, _ = STORE.resolve(name, scope, version, None)
    validate_against(schema, _normalize_numbers(instance))
    return 200, {
        "name": name,
        "scope": scope,
        "version_used": version_used,
        "mode": mode,
        "valid": True,
        "validated_against": schema_ref,
    }


SINGLE_ACTIONS = {
    "versions": h_versions,
    "active": h_active,
    "resolve": h_resolve,
    "bind": h_bind,
    "validate": h_validate,
}


# --------------------------------------------------------------------------- change management

MAX_PROPOSALS_PER_PAIR = 1000
MAX_REVIEWS_PER_PROPOSAL = 1000
MAX_TITLE_BYTES = 200
MAX_DESCRIPTION_BYTES = 8 * 1024
MAX_LABELS = 32
MAX_LABEL_BYTES = 32
MAX_ACTOR_BYTES = 128
LABEL_RE = re.compile(r"^[a-z0-9._-]+$")
CLOSED_STATUSES = ("merged", "withdrawn", "superseded")
PROPOSAL_STATUSES = ("open", "approved", "rejected", "merged", "withdrawn", "superseded")
DEFAULT_POLICY = {"required_approvals": 2, "allow_author_approval": False, "allowed_reviewers": None}


def _utf8_len(s):
    return len(s.encode("utf-8"))


def compact_json(value):
    return canonical_json(value)[:-1].decode("utf-8")


def validate_actor(value, field):
    if not isinstance(value, str) or value == "":
        raise ApiError("invalid_input", "%s must be a non-empty string" % field, {"field": field})
    if _utf8_len(value) > MAX_ACTOR_BYTES:
        raise ApiError(
            "invalid_input",
            "%s exceeds %d bytes" % (field, MAX_ACTOR_BYTES),
            {"field": field, "max_bytes": MAX_ACTOR_BYTES},
        )
    return value


def _optional_text(body, field, limit):
    value = body.get(field)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ApiError("invalid_input", "%s must be a string" % field, {"field": field})
    if _utf8_len(value) > limit:
        raise ApiError(
            "invalid_input", "%s exceeds %d bytes" % (field, limit), {"field": field, "max_bytes": limit}
        )
    return value


def validate_labels(labels):
    if labels is None:
        return []
    if not isinstance(labels, list):
        raise ApiError("invalid_input", "labels must be a list", {"field": "labels"})
    if len(labels) > MAX_LABELS:
        raise ApiError(
            "invalid_input", "too many labels", {"field": "labels", "max_items": MAX_LABELS}
        )
    for i, label in enumerate(labels):
        field = "labels[%d]" % i
        if not isinstance(label, str) or not LABEL_RE.match(label):
            raise ApiError("invalid_input", "labels must match [a-z0-9._-]+", {"field": field})
        if _utf8_len(label) > MAX_LABEL_BYTES:
            raise ApiError(
                "invalid_input", "label too long", {"field": field, "max_bytes": MAX_LABEL_BYTES}
            )
    return sorted(set(labels))


def _policy_violation(message, **details):
    return ApiError("policy_violation", message, details)


def validate_policy_fields(body, current):
    policy = dict(current)
    if "required_approvals" in body:
        n = body["required_approvals"]
        if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= 10:
            raise _policy_violation(
                "required_approvals must be an integer in [1, 10]", field="required_approvals"
            )
        policy["required_approvals"] = n
    if "allow_author_approval" in body:
        v = body["allow_author_approval"]
        if not isinstance(v, bool):
            raise _policy_violation(
                "allow_author_approval must be a boolean", field="allow_author_approval"
            )
        policy["allow_author_approval"] = v
    if "allowed_reviewers" in body:
        v = body["allowed_reviewers"]
        if v is not None:
            if not isinstance(v, list):
                raise _policy_violation(
                    "allowed_reviewers must be a list of actors or null", field="allowed_reviewers"
                )
            for i, actor in enumerate(v):
                if (
                    not isinstance(actor, str)
                    or actor == ""
                    or _utf8_len(actor) > MAX_ACTOR_BYTES
                ):
                    raise _policy_violation(
                        "allowed_reviewers entries must be non-empty strings",
                        field="allowed_reviewers[%d]" % i,
                    )
            v = sorted(set(v))
        policy["allowed_reviewers"] = v
    return policy


# ---- diffs


def _same(a, b):
    return canonical_json(a) == canonical_json(b)


def json_diff(old, new, path=None):
    """Return list of (op, path_parts, old_value, new_value)."""
    path = path or []
    ops = []
    for k in set(old) | set(new):
        p = path + [k]
        if k not in new:
            ops.append(("remove", p, old[k], None))
        elif k not in old:
            ops.append(("add", p, None, new[k]))
        else:
            ov, nv = old[k], new[k]
            if isinstance(ov, dict) and isinstance(nv, dict):
                ops.extend(json_diff(ov, nv, p))
            elif not _same(ov, nv):
                ops.append(("replace", p, ov, nv))
    return ops


_OP_ORDER = {"remove": 0, "replace": 1, "add": 2}


def json_patch(old, new):
    raw_ops = json_diff(old, new)
    ops = [(json_pointer(p), op, ov, nv) for op, p, ov, nv in raw_ops]
    ops.sort(key=lambda t: (t[0], _OP_ORDER[t[1]]))
    patch = []
    for ptr, op, ov, nv in ops:
        entry = {"op": op, "path": ptr}
        if op != "remove":
            entry["value"] = _normalize_numbers(copy.deepcopy(nv))
        patch.append(entry)
    return raw_ops, patch


def _ref_key(ref):
    return (ref["name"], scope_key(ref.get("scope", {})))


def _ref_out(ref):
    return {"name": ref["name"], "scope": dict(ref.get("scope", {})), "version": ref.get("version")}


def includes_diff(old, new):
    n, m = len(old), len(new)
    lcs = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            if _ref_key(old[i]) == _ref_key(new[j]):
                lcs[i][j] = lcs[i + 1][j + 1] + 1
            else:
                lcs[i][j] = max(lcs[i + 1][j], lcs[i][j + 1])
    changes = []
    i = j = 0
    while i < n or j < m:
        if i < n and j < m and _ref_key(old[i]) == _ref_key(new[j]):
            fv, tv = old[i].get("version"), new[j].get("version")
            if fv != tv:
                changes.append(
                    {"op": "update", "index": j, "from_version": fv, "to_version": tv,
                     "_ref": _ref_out(new[j])}
                )
            i += 1
            j += 1
        elif j < m and (i >= n or lcs[i][j + 1] >= lcs[i + 1][j]):
            changes.append({"op": "add", "index": j, "ref": _ref_out(new[j])})
            j += 1
        else:
            changes.append({"op": "remove", "index": i, "ref": _ref_out(old[i])})
            i += 1
    order = {"remove": 0, "update": 1, "add": 2}
    changes.sort(key=lambda c: (c["index"], order[c["op"]]))
    return changes


def human_diff(raw_ops, inc_changes):
    deletes, replaces, sets = [], [], []
    for op, parts, ov, nv in raw_ops:
        ptr = json_pointer(parts)
        if op == "remove":
            deletes.append((ptr, "DELETE %s" % ptr))
        elif op == "replace":
            replaces.append((ptr, "REPLACE %s: %s -> %s" % (ptr, compact_json(ov), compact_json(nv))))
        else:
            sets.append((ptr, "SET %s: %s" % (ptr, compact_json(nv))))
    lines = [l for group in (deletes, replaces, sets) for _, l in sorted(group)]
    for c in inc_changes:
        ref = c.get("ref") or c["_ref"]
        ident = "%s@%s" % (ref["name"], compact_json(ref["scope"]))
        if c["op"] == "add":
            lines.append("INCLUDE_ADD [%d] %s v=%s" % (c["index"], ident, compact_json(ref["version"])))
        elif c["op"] == "remove":
            lines.append("INCLUDE_REMOVE [%d] %s v=%s" % (c["index"], ident, compact_json(ref["version"])))
        else:
            lines.append(
                "INCLUDE_UPDATE [%d] %s: %s -> %s"
                % (c["index"], ident, compact_json(c["from_version"]), compact_json(c["to_version"]))
            )
    return lines


# ---- workflow store


class Workflow:
    def __init__(self, store):
        self.store = store
        self.lock = store.lock
        self.policies = {}  # (name, scope_key) -> policy
        self.proposals = {}  # id -> proposal doc (internal)
        self.by_pair = {}  # (name, scope_key) -> [ids]
        self.next_id = 1

    def get_policy(self, name, scope):
        return dict(self.policies.get((name, scope_key(scope)), DEFAULT_POLICY))

    def policy(self, name, body):
        body = require_object(body)
        scope = body_scope(body)
        with self.lock:
            current = self.get_policy(name, scope)
            if any(k in body for k in DEFAULT_POLICY):
                current = validate_policy_fields(body, current)
                self.policies[(name, scope_key(scope))] = current
            out = {"name": name, "scope": scope}
            out.update(current)
            return out

    def _get(self, pid):
        prop = self.proposals.get(pid)
        if prop is None:
            raise ApiError("not_found", "proposal not found", {"proposal_id": pid})
        return prop

    @staticmethod
    def snapshot(prop):
        out = copy.deepcopy(prop)
        out.pop("_merge_result", None)
        out.pop("_schema_ref", None)
        return out

    def get(self, pid):
        with self.lock:
            return self.snapshot(self._get(pid))

    def list(self, name, body):
        body = require_object(body)
        scope = body_scope(body)
        status = body.get("status", "any")
        if status is None:
            status = "any"
        if status != "any" and status not in PROPOSAL_STATUSES:
            raise ApiError("invalid_input", "invalid status filter", {"field": "status"})
        with self.lock:
            ids = self.by_pair.get((name, scope_key(scope)), [])
            props = [self.proposals[i] for i in ids]
            if status != "any":
                props = [p for p in props if p["status"] == status]
            return {
                "name": name,
                "scope": scope,
                "proposals": [self.snapshot(p) for p in sorted(props, key=lambda p: p["proposal_id"])],
            }

    def _validate_schema(self, name, scope, schema_ref_body, config, resolved):
        body = {"schema_ref": schema_ref_body} if schema_ref_body is not None else {}
        ref, schema = self.store.effective_schema(name, scope, body)
        if ref is not None:
            if config is not None:
                validate_against(schema, _normalize_numbers(config))
            validate_against(schema, _normalize_numbers(resolved))
        return ref

    def propose(self, name, version, body):
        body = require_object(body)
        if "scope" not in body:
            raise ApiError("invalid_input", "scope is required", {"field": "scope"})
        scope = validate_scope(body["scope"])
        author = validate_actor(body.get("author"), "author")
        title = _optional_text(body, "title", MAX_TITLE_BYTES)
        description = _optional_text(body, "description", MAX_DESCRIPTION_BYTES)
        labels = validate_labels(body.get("labels"))
        base_version = body.get("base_version")
        if base_version is not None:
            if isinstance(base_version, bool) or not isinstance(base_version, int):
                raise ApiError("invalid_input", "base_version must be an integer", {"field": "base_version"})
            if base_version < 0:
                raise ApiError("invalid_input", "base_version must be >= 0", {"field": "base_version"})
        # 0 (or null/omitted) means "no active version yet"
        effective_base = base_version or None
        schema_ref_body = body.get("schema_ref")
        if schema_ref_body is not None:
            schema_ref_body = validate_schema_ref(schema_ref_body)
        with self.lock:
            key = (name, scope_key(scope))
            pair = self.store.pairs.get(key)
            if pair is None or version < 1 or version > len(pair.versions):
                raise ApiError(
                    "conflict",
                    "version does not exist for this config",
                    {"name": name, "scope": scope, "version": version},
                )
            if version_status(pair, version) != "draft":
                raise ApiError(
                    "conflict",
                    "version is not a draft",
                    {"name": name, "scope": scope, "version": version,
                     "status": version_status(pair, version)},
                )
            if effective_base != pair.active:
                raise ApiError(
                    "stale_base",
                    "base_version does not match the active version",
                    {"base_version": base_version, "active_version": pair.active},
                )
            data = pair.versions[version - 1]
            _, resolved, _ = self.store.resolve(name, scope, version)
            self._validate_schema(name, scope, schema_ref_body, data["config"], resolved)
            ids = self.by_pair.setdefault(key, [])
            if len(ids) >= MAX_PROPOSALS_PER_PAIR:
                raise ApiError(
                    "conflict",
                    "maximum number of proposals reached",
                    {"name": name, "scope": scope, "max_proposals": MAX_PROPOSALS_PER_PAIR},
                )

            if effective_base is None:
                base_config, base_includes, base_resolved = {}, [], {}
            else:
                bdata = pair.versions[effective_base - 1]
                base_config, base_includes = bdata["config"], bdata["includes"]
                try:
                    _, base_resolved, _ = self.store.resolve(name, scope, effective_base)
                except ApiError:
                    base_resolved = {}
            raw_ops, raw_patch = json_patch(base_config, data["config"])
            _, resolved_patch = json_patch(base_resolved, resolved)
            inc = includes_diff(base_includes, data["includes"])
            human = human_diff(raw_ops, inc)
            for c in inc:
                c.pop("_ref", None)

            # supersede earlier non-closed proposals for the same draft
            for pid in ids:
                other = self.proposals[pid]
                if other["draft_version"] == version and other["status"] not in CLOSED_STATUSES:
                    other["status"] = "superseded"

            pid = self.next_id
            self.next_id += 1
            prop = {
                "proposal_id": pid,
                "name": name,
                "scope": scope,
                "draft_version": version,
                "base_version": base_version,
                "author": author,
                "title": title,
                "description": description,
                "labels": labels,
                "status": "open",
                "quorum": self.get_policy(name, scope),
                "tally": {"approvals": 0, "rejections": 0, "by_actor": []},
                "diffs": {
                    "raw_json_patch": raw_patch,
                    "resolved_json_patch": resolved_patch,
                    "includes_changes": inc,
                    "human": human,
                },
                "_schema_ref": schema_ref_body,
            }
            self.proposals[pid] = prop
            ids.append(pid)
            return self.snapshot(prop)

    @staticmethod
    def _recompute(prop):
        entries = prop["tally"]["by_actor"]
        approvals = sum(1 for e in entries if e["decision"] == "approve")
        rejections = sum(1 for e in entries if e["decision"] == "reject")
        prop["tally"]["approvals"] = approvals
        prop["tally"]["rejections"] = rejections
        if rejections:
            prop["status"] = "rejected"
        elif approvals >= prop["quorum"]["required_approvals"]:
            prop["status"] = "approved"
        else:
            prop["status"] = "open"

    def review(self, pid, body):
        body = require_object(body)
        actor = validate_actor(body.get("actor"), "actor")
        decision = body.get("decision")
        if decision not in ("approve", "reject"):
            raise ApiError(
                "invalid_input", "decision must be 'approve' or 'reject'", {"field": "decision"}
            )
        message = body.get("message")
        if message is not None and not isinstance(message, str):
            raise ApiError("invalid_input", "message must be a string", {"field": "message"})
        with self.lock:
            prop = self._get(pid)
            if prop["status"] in CLOSED_STATUSES:
                return self.snapshot(prop)
            quorum = prop["quorum"]
            allowed = quorum["allowed_reviewers"]
            if allowed is not None and actor not in allowed:
                raise _policy_violation(
                    "actor is not an allowed reviewer", actor=actor, proposal_id=pid
                )
            if decision == "approve" and actor == prop["author"] and not quorum["allow_author_approval"]:
                raise _policy_violation(
                    "author may not approve their own proposal", actor=actor, proposal_id=pid
                )
            entries = prop["tally"]["by_actor"]
            existing = [e for e in entries if e["actor"] == actor]
            if not existing and len(entries) >= MAX_REVIEWS_PER_PROPOSAL:
                raise ApiError(
                    "conflict",
                    "maximum number of reviews reached",
                    {"proposal_id": pid, "max_reviews": MAX_REVIEWS_PER_PROPOSAL},
                )
            entry = {"actor": actor, "decision": decision, "message": message}
            entries = [e for e in entries if e["actor"] != actor] + [entry]
            entries.sort(key=lambda e: e["actor"])
            prop["tally"]["by_actor"] = entries
            self._recompute(prop)
            return self.snapshot(prop)

    def withdraw(self, pid, body):
        body = require_object(body)
        actor = validate_actor(body.get("actor"), "actor")
        reason = body.get("reason")
        if reason is not None and not isinstance(reason, str):
            raise ApiError("invalid_input", "reason must be a string", {"field": "reason"})
        with self.lock:
            prop = self._get(pid)
            if prop["status"] in CLOSED_STATUSES:
                return self.snapshot(prop)
            if actor != prop["author"]:
                raise _policy_violation(
                    "only the author may withdraw a proposal", actor=actor, proposal_id=pid
                )
            prop["status"] = "withdrawn"
            prop["withdraw_reason"] = reason
            return self.snapshot(prop)

    def merge(self, pid, missing_code="not_found"):
        """Return (merged, body). `merged` False means a closed snapshot was returned."""
        with self.lock:
            prop = self.proposals.get(pid)
            if prop is None:
                raise ApiError(missing_code, "proposal not found", {"proposal_id": pid})
            if prop["status"] == "merged":
                return True, copy.deepcopy(prop["_merge_result"])
            if prop["status"] in CLOSED_STATUSES:
                return False, self.snapshot(prop)
            if prop["status"] != "approved":
                raise ApiError(
                    "approval_required",
                    "proposal is not approved",
                    {"proposal_id": pid, "status": prop["status"]},
                )
            name, scope, version = prop["name"], prop["scope"], prop["draft_version"]
            pair = self.store.pairs.get((name, scope_key(scope)))
            if pair is None or version > len(pair.versions):
                raise ApiError("not_mergeable", "draft version no longer exists", {"proposal_id": pid})
            if pair.active != (prop["base_version"] or None):
                raise ApiError(
                    "stale_base",
                    "active version changed since the proposal was opened",
                    {"base_version": prop["base_version"], "active_version": pair.active,
                     "proposal_id": pid},
                )
            if version_status(pair, version) != "draft":
                raise ApiError(
                    "not_mergeable", "draft version is no longer a draft", {"proposal_id": pid}
                )
            try:
                _, resolved, _ = self.store.resolve(name, scope, version)
                self._validate_schema(name, scope, prop["_schema_ref"], None, resolved)
            except ApiError as e:
                details = {"proposal_id": pid, "reason": e.code}
                details.update(e.details)
                raise ApiError("not_mergeable", "proposal cannot be merged: " + e.message, details)
            previous = pair.active
            pair.active = version
            pair.versions[version - 1]["merged"] = True
            prop["status"] = "merged"
            result = {
                "proposal_id": pid,
                "name": name,
                "scope": scope,
                "activated_version": version,
                "previous_active": previous,
                "status": "merged",
            }
            prop["_merge_result"] = result
            for other_id in self.by_pair.get((name, scope_key(scope)), []):
                other = self.proposals[other_id]
                if other_id != pid and other["status"] not in CLOSED_STATUSES:
                    other["status"] = "superseded"
            return True, copy.deepcopy(result)

    def activate_with_proposal(self, name, scope, version, proposal_id, target_field="version"):
        if isinstance(proposal_id, bool) or not isinstance(proposal_id, int):
            raise ApiError(
                "approval_required",
                "an approved proposal_id is required",
                {"name": name, "scope": scope, target_field: version},
            )
        with self.lock:
            prop = self.proposals.get(proposal_id)
            if (
                prop is None
                or prop["name"] != name
                or scope_key(prop["scope"]) != scope_key(scope)
                or prop["draft_version"] != version
            ):
                raise ApiError(
                    "approval_required",
                    "no matching proposal for this version",
                    {"name": name, "scope": scope, target_field: version, "proposal_id": proposal_id},
                )
            if prop["status"] == "merged":
                return copy.deepcopy(prop["_merge_result"])
            if prop["status"] != "approved":
                raise ApiError(
                    "approval_required",
                    "proposal is not approved",
                    {"proposal_id": proposal_id, "status": prop["status"]},
                )
            _, result = self.merge(proposal_id)
            return result


WORKFLOW = Workflow(STORE)


def h_policy(name, body):
    return 200, WORKFLOW.policy(name, body)


def h_activate(name, version, body):
    body = require_object(body)
    scope = body_scope(body)
    return 200, WORKFLOW.activate_with_proposal(name, scope, version, body.get("proposal_id"))


def h_rollback(name, body):
    body = require_object(body)
    scope = body_scope(body)
    if "to_version" not in body:
        raise ApiError("invalid_input", "to_version is required", {"field": "to_version"})
    to_version = validate_version_int(body["to_version"], "to_version")
    return 200, WORKFLOW.activate_with_proposal(
        name, scope, to_version, body.get("proposal_id"), "to_version"
    )


def h_propose(name, version, body):
    return 201, WORKFLOW.propose(name, version, body)


def h_list_proposals(name, body):
    return 200, WORKFLOW.list(name, body)


def h_proposal_get(pid, body):
    require_object(body)
    return 200, WORKFLOW.get(pid)


def h_proposal_review(pid, body):
    return 200, WORKFLOW.review(pid, body)


def h_proposal_withdraw(pid, body):
    return 200, WORKFLOW.withdraw(pid, body)


def h_proposal_merge(pid, body):
    require_object(body)
    _, result = WORKFLOW.merge(pid)
    return 200, result


PROPOSAL_ACTIONS = {
    "get": h_proposal_get,
    "review": h_proposal_review,
    "withdraw": h_proposal_withdraw,
    "merge": h_proposal_merge,
}


def route_proposals(path, rest, body):
    if "/" not in rest:
        head, sep, action = rest.rpartition(":")
        if sep and action in PROPOSAL_ACTIONS and head.isdigit():
            return PROPOSAL_ACTIONS[action](int(head), body())
    raise ApiError("not_found", "route not found", {"path": path})


SINGLE_ACTIONS["rollback"] = h_rollback
SINGLE_ACTIONS["policy"] = h_policy


def h_create_schema(name, body):
    body = require_object(body)
    has_schema = "schema" in body
    has_raw = "raw_schema" in body or "raw_format" in body
    if has_schema == has_raw:
        raise ApiError(
            "invalid_input",
            "exactly one of schema or raw_schema must be provided",
            {"field": "schema"},
        )
    if has_schema:
        schema = body["schema"]
    else:
        if "raw_schema" not in body:
            raise ApiError("invalid_input", "raw_schema is required", {"field": "raw_schema"})
        schema = parse_raw(body["raw_schema"], body.get("raw_format"), ("json", "yaml"), "raw_schema")
    check_schema(schema)
    version = STORE.add_schema(name, schema)
    return 201, {"name": name, "version": version}


def h_list_schemas(name, body):
    require_object(body)
    count = STORE.schema_versions(name)
    return 200, {"name": name, "versions": [{"version": v} for v in range(1, count + 1)]}


def h_get_schema(name, version, body):
    require_object(body)
    schema = STORE.get_schema(name, version)
    return 200, {"name": name, "version": version, "schema": schema}


def route_schemas(path, segs, body):
    if len(segs) == 1 and segs[0]:
        return h_create_schema(validate_name(segs[0]), body())
    if len(segs) == 2 and segs[0]:
        name, sub = segs
        if sub == "versions":
            return h_list_schemas(name, body())
        return h_get_schema(name, parse_version_segment(sub), body())
    raise ApiError("not_found", "route not found", {"path": path})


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

    def body():
        if not raw.strip():
            return {}
        return parse_json(raw)

    schema_prefix = "/v1/schemas/"
    if method == "POST" and path.startswith(schema_prefix):
        segs = [unquote(s) for s in path[len(schema_prefix):].split("/")]
        return route_schemas(path, segs, body)

    proposals_prefix = "/v1/proposals/"
    if method == "POST" and path.startswith(proposals_prefix):
        return route_proposals(path, unquote(path[len(proposals_prefix):]), body)

    prefix = "/v1/configs/"
    if method != "POST" or not path.startswith(prefix):
        raise ApiError("not_found", "route not found", {"path": path})
    segs = path[len(prefix):].split("/")
    segs = [unquote(s) for s in segs]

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
        if vseg == "proposals:list":
            return h_list_proposals(name, body())
        if vseg.endswith(":propose"):
            version = parse_version_segment(vseg[: -len(":propose")])
            return h_propose(name, version, body())
        if vseg.endswith(":activate"):
            version = parse_version_segment(vseg[: -len(":activate")])
            return h_activate(name, version, body())
        if vseg == "schema":
            return h_binding(name, body())
        if ":" in vseg:
            raise ApiError("not_found", "route not found", {"path": path})
        return h_get_version(name, parse_version_segment(vseg), body())
    if len(segs) == 3 and segs[0] and segs[1] == "versions" and segs[2].endswith(":activate"):
        version = parse_version_segment(segs[2][: -len(":activate")])
        return h_activate(segs[0], version, body())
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
