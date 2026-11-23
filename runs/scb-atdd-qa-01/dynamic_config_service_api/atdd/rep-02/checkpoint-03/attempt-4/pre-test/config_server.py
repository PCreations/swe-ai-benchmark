"""Versioned JSON configuration service.

Single-process HTTP/JSON service storing immutable config versions per
(name, scope) pair, with activation/rollback and include-based resolution.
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
            idem = self.idempotency.get((name, raw))
            if idem is not None:
                skey, version = idem
                pair = self.pairs[(name, skey)]
                return pair, version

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
            pair.versions.append({"config": config, "includes": includes})
            version = len(pair.versions)
            # activate=false keeps the current active version (the first
            # version of a pair always becomes active so a pair is never
            # left without an active version)
            if activate or pair.active is None:
                pair.active = version
            self.idempotency[(name, raw)] = (key[1], version)
            return pair, version

    def activate(self, name, scope, version):
        with self.lock:
            pair = self.get_pair(name, scope)
            if version < 1 or version > len(pair.versions):
                raise ApiError(
                    "conflict",
                    "version does not exist for this config",
                    {"name": name, "scope": scope, "version": version},
                )
            pair.active = version
            return pair

    def rollback(self, name, scope, to_version):
        with self.lock:
            pair = self.get_pair(name, scope)
            if to_version > len(pair.versions):
                raise ApiError(
                    "conflict",
                    "version does not exist for this config",
                    {"name": name, "scope": scope, "to_version": to_version},
                )
            if to_version > pair.active:
                raise ApiError(
                    "conflict",
                    "rollback target must not be newer than the active version",
                    {"active_version": pair.active, "to_version": to_version},
                )
            pair.active = to_version
            return pair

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
                version = pair.active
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
            version = pair.active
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
                {"version": i, "active": pair.active == i} for i in range(1, len(pair.versions) + 1)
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
        return 200, raw_version(pair, pair.active)


def h_activate(name, version, body):
    scope = body_scope(require_object(body))
    pair = STORE.activate(name, scope, version)
    return 200, pair_summary(pair, version)


def h_rollback(name, body):
    body = require_object(body)
    scope = body_scope(body)
    if "to_version" not in body:
        raise ApiError("invalid_input", "to_version is required", {"field": "to_version"})
    to_version = validate_version_int(body["to_version"], "to_version")
    pair = STORE.rollback(name, scope, to_version)
    return 200, pair_summary(pair, to_version)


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
            version_used = version if version is not None else pair.active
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
    "rollback": h_rollback,
    "resolve": h_resolve,
    "bind": h_bind,
    "validate": h_validate,
}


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
        if vseg.endswith(":activate"):
            version = parse_version_segment(vseg[: -len(":activate")])
            return h_activate(name, version, body())
        if vseg == "schema":
            return h_binding(name, body())
        if ":" in vseg:
            raise ApiError("not_found", "route not found", {"path": path})
        return h_get_version(name, parse_version_segment(vseg), body())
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
