"""Versioned JSON configuration service.

Single-process HTTP/JSON server storing immutable config versions per
(name, scope), with activation/rollback and include-based inheritance.
"""
import argparse
import json
import math
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

try:
    import tomllib
except ImportError:  # Python < 3.11
    import tomli as tomllib

import jsonschema
import yaml
from jsonschema import Draft202012Validator

MAX_BODY = 1024 * 1024
MAX_SCHEMA_VERSIONS = 1000
MAX_INCLUDE_DEPTH = 64
MAX_VERSIONS = 10000


# --------------------------------------------------------------------------
# Errors & canonical JSON
# --------------------------------------------------------------------------

class ApiError(Exception):
    def __init__(self, status, code, message, details=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


def invalid(msg, **details):
    return ApiError(400, "invalid_input", msg, details)


def unprocessable(msg, **details):
    return ApiError(422, "unprocessable", msg, details)


def not_found(msg, **details):
    return ApiError(404, "not_found", msg, details)


def conflict(msg, **details):
    return ApiError(409, "conflict", msg, details)


def _normalize_numbers(value):
    if isinstance(value, dict):
        return {k: _normalize_numbers(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_numbers(v) for v in value]
    if isinstance(value, float) and value.is_integer() and abs(value) < 2 ** 63:
        return int(value)
    return value


def canonical_json(value):
    return (json.dumps(_normalize_numbers(value), sort_keys=True, ensure_ascii=False,
                       separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")


def _reject_constant(name):
    raise ValueError("invalid JSON constant %s" % name)


def parse_body(raw):
    if not raw:
        raise invalid("request body must be a JSON object")
    try:
        text = raw.decode("utf-8")
        if text.startswith("﻿"):
            raise ValueError("BOM not allowed")
        body = json.loads(text, parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError) as exc:
        raise invalid("malformed JSON body: %s" % exc)
    if not isinstance(body, dict):
        raise invalid("request body must be a JSON object")
    return body


# --------------------------------------------------------------------------
# Validation helpers
# --------------------------------------------------------------------------

def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def validate_scope(scope, field="scope", error=invalid):
    if not isinstance(scope, dict):
        raise error("%s must be an object of string to string" % field, field=field)
    for k, v in scope.items():
        if not isinstance(v, str):
            raise error("%s values must be strings" % field, field="%s.%s" % (field, k))
    return scope


def require_scope(body):
    if "scope" not in body:
        raise invalid("scope is required", field="scope")
    return validate_scope(body["scope"])


def scope_key(scope):
    return json.dumps(scope, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def validate_includes(includes):
    if not isinstance(includes, list):
        raise invalid("includes must be a list", field="includes")
    out = []
    for i, ref in enumerate(includes):
        field = "includes[%d]" % i
        if not isinstance(ref, dict):
            raise unprocessable("include reference must be an object", field=field)
        name = ref.get("name")
        if not isinstance(name, str) or not name:
            raise unprocessable("include reference name must be a non-empty string",
                                field=field + ".name")
        if "scope" not in ref:
            raise unprocessable("include reference scope is required", field=field + ".scope")
        validate_scope(ref["scope"], field + ".scope", unprocessable)
        if "version" in ref and ref["version"] is not None:
            v = ref["version"]
            if not is_int(v) or v < 1:
                raise unprocessable("include reference version must be a positive integer or null",
                                    field=field + ".version")
        extra = set(ref) - {"name", "scope", "version"}
        if extra:
            raise unprocessable("unknown include reference fields", field=field,
                                fields=sorted(extra))
        out.append(ref)
    return out


def parse_version(v, field="version"):
    if not is_int(v) or v < 1:
        raise invalid("%s must be a positive integer" % field, field=field)
    return v


# --------------------------------------------------------------------------
# Raw document parsing (JSON / YAML / TOML)
# --------------------------------------------------------------------------

def unsupported_format(fmt, allowed):
    return ApiError(415, "unsupported_format", "unsupported raw_format",
                    {"raw_format": fmt if isinstance(fmt, str) else None,
                     "allowed": list(allowed)})


def _check_json_value(value):
    """Reject values that are not JSON-representable (non-finite floats etc.)."""
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str):
                raise unprocessable("mapping keys must be strings", reason="non_json_type")
            _check_json_value(v)
    elif isinstance(value, list):
        for v in value:
            _check_json_value(v)
    elif isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            raise unprocessable("non-finite numbers are not allowed", reason="non_json_type")
    elif value is None or isinstance(value, (str, bool, int)):
        pass
    else:
        raise unprocessable("value of type %s is not JSON-representable"
                            % type(value).__name__, reason="non_json_type")


def parse_json_text(text):
    try:
        return json.loads(text, parse_constant=_reject_constant)
    except ValueError as exc:
        raise unprocessable("invalid JSON document: %s" % exc, reason="parse_error")


def parse_toml_text(text):
    try:
        value = tomllib.loads(text)
    except Exception as exc:  # tomllib.TOMLDecodeError and friends
        raise unprocessable("invalid TOML document: %s" % exc, reason="parse_error")
    _check_json_value(value)
    return value


_YAML_NULL = re.compile(r"^(?:~|null|Null|NULL|)$")
_YAML_TRUE = re.compile(r"^(?:true|True|TRUE)$")
_YAML_FALSE = re.compile(r"^(?:false|False|FALSE)$")
_YAML_INT10 = re.compile(r"^[-+]?[0-9]+$")
_YAML_INT8 = re.compile(r"^0o[0-7]+$")
_YAML_INT16 = re.compile(r"^0x[0-9a-fA-F]+$")
_YAML_FLOAT = re.compile(r"^[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?$")
_YAML_SPECIAL_FLOAT = re.compile(r"^(?:[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$")


def _yaml_feature(msg):
    return unprocessable(msg, reason="yaml_feature_not_allowed")


def _yaml_plain_scalar(value):
    """YAML 1.2 core schema resolution for plain scalars."""
    if _YAML_NULL.match(value):
        return None
    if _YAML_TRUE.match(value):
        return True
    if _YAML_FALSE.match(value):
        return False
    if _YAML_INT10.match(value):
        return int(value)
    if _YAML_INT8.match(value):
        return int(value[2:], 8)
    if _YAML_INT16.match(value):
        return int(value[2:], 16)
    if _YAML_FLOAT.match(value):
        return float(value)
    if _YAML_SPECIAL_FLOAT.match(value):
        raise unprocessable("non-finite numbers are not allowed", reason="non_json_type")
    return value


def parse_yaml_text(text):
    try:
        events = list(yaml.parse(text, Loader=yaml.SafeLoader))
    except yaml.YAMLError as exc:
        raise unprocessable("invalid YAML document: %s" % exc, reason="parse_error")
    pos = [0]

    def nxt():
        e = events[pos[0]]
        pos[0] += 1
        return e

    def node():
        e = nxt()
        if isinstance(e, yaml.AliasEvent):
            raise _yaml_feature("YAML aliases are not allowed")
        if getattr(e, "anchor", None) is not None:
            raise _yaml_feature("YAML anchors are not allowed")
        if getattr(e, "tag", None) is not None:
            raise _yaml_feature("YAML tags are not allowed")
        if isinstance(e, yaml.ScalarEvent):
            if e.style is None:
                return _yaml_plain_scalar(e.value), True
            return e.value, False
        if isinstance(e, yaml.SequenceStartEvent):
            out = []
            while not isinstance(events[pos[0]], yaml.SequenceEndEvent):
                out.append(node()[0])
            nxt()
            return out, False
        if isinstance(e, yaml.MappingStartEvent):
            out = {}
            while not isinstance(events[pos[0]], yaml.MappingEndEvent):
                key, plain = node()
                if plain and key == "<<":
                    raise _yaml_feature("YAML merge keys are not allowed")
                if not isinstance(key, str):
                    raise _yaml_feature("YAML mapping keys must be strings")
                if key in out:
                    raise unprocessable("duplicate mapping key", reason="duplicate_key",
                                        key=key)
                out[key] = node()[0]
            nxt()
            return out, False
        raise unprocessable("unexpected YAML structure", reason="parse_error")

    nxt()  # StreamStart
    docs = []
    while not isinstance(events[pos[0]], yaml.StreamEndEvent):
        nxt()  # DocumentStart
        if isinstance(events[pos[0]], yaml.DocumentEndEvent):
            docs.append(None)
        else:
            docs.append(node()[0])
        nxt()  # DocumentEnd
    if len(docs) > 1:
        raise unprocessable("multiple YAML documents are not allowed", reason="multiple_documents")
    return docs[0] if docs else None


RAW_PARSERS = {"json": parse_json_text, "yaml": parse_yaml_text, "toml": parse_toml_text}


def parse_raw(raw, fmt, allowed, field):
    if not isinstance(raw, str):
        raise invalid("%s must be a string" % field, field=field)
    if fmt not in allowed:
        raise unsupported_format(fmt, allowed)
    if len(raw.encode("utf-8")) > MAX_BODY:
        raise ApiError(413, "too_large", "%s exceeds 1 MiB" % field, {"max_bytes": MAX_BODY})
    return RAW_PARSERS[fmt](raw)


def parse_raw_config(body):
    value = parse_raw(body.get("raw_config"), body.get("raw_format"),
                      ("json", "yaml", "toml"), "raw_config")
    if not isinstance(value, dict):
        raise unprocessable("config must be a JSON object", reason="not_an_object")
    return _normalize_numbers(value)


# --------------------------------------------------------------------------
# JSON Schema support
# --------------------------------------------------------------------------

def schema_invalid(msg, **details):
    return ApiError(422, "schema_invalid", msg, details)


def _check_refs(schema, path=()):
    if isinstance(schema, dict):
        for k, v in schema.items():
            if k in ("$ref", "$dynamicRef") and isinstance(v, str) and not v.startswith("#"):
                raise schema_invalid("only in-document $ref is allowed",
                                     reason="external_ref_not_allowed",
                                     path=_pointer(path + (k,)), ref=v)
            _check_refs(v, path + (k,))
    elif isinstance(schema, list):
        for i, v in enumerate(schema):
            _check_refs(v, path + (str(i),))


def check_schema(schema):
    if not isinstance(schema, (dict, bool)):
        raise schema_invalid("schema must be an object or boolean", reason="not_a_schema")
    _check_refs(schema)
    try:
        Draft202012Validator.check_schema(schema)
    except jsonschema.exceptions.SchemaError as exc:
        raise schema_invalid("invalid JSON Schema: %s" % exc.message, reason="meta_schema",
                             path=_pointer(tuple(str(p) for p in exc.absolute_path)),
                             rule=exc.validator)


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


def _error_entry(err):
    path = tuple(str(p) for p in err.absolute_path)
    rule = err.validator
    details = {"rule": rule}
    if rule == "type":
        details["expected"] = err.validator_value
        details["actual"] = json_type(err.instance)
    elif rule == "required" and isinstance(err.instance, dict):
        # The failing location is the object lacking the property (instance
        # location), not the non-existent child.
        missing = sorted(k for k in err.validator_value if k not in err.instance)
        details["expected"] = missing[0] if missing else None
        details["actual"] = "missing"
    else:
        vv = err.validator_value
        if vv is None or isinstance(vv, (str, int, float, bool, list)):
            details["expected"] = vv
        inst = err.instance
        details["actual"] = inst if (inst is None or isinstance(inst, (str, int, float, bool))) \
            else json_type(inst)
    details["path"] = _pointer(path)
    details["message"] = err.message
    return details


def validate_against(schema, instance):
    validator = Draft202012Validator(schema)
    best = None
    for err in validator.iter_errors(instance):
        entry = _error_entry(err)
        if best is None or entry["path"] < best["path"]:
            best = entry
    if best is not None:
        raise ApiError(422, "validation_failed", "Config does not conform to schema", best)


def parse_schema_ref(value, field="schema_ref"):
    if not isinstance(value, dict):
        raise invalid("%s must be an object" % field, field=field)
    name, version = value.get("name"), value.get("version")
    if not isinstance(name, str) or not name:
        raise invalid("%s.name must be a non-empty string" % field, field=field + ".name")
    if not is_int(version) or version < 1:
        raise invalid("%s.version must be a positive integer" % field, field=field + ".version")
    return name, version


# --------------------------------------------------------------------------
# Store
# --------------------------------------------------------------------------

class Pair:
    __slots__ = ("versions", "active")

    def __init__(self):
        self.versions = []  # list of {"config": ..., "includes": ...}
        self.active = None


class Store:
    def __init__(self):
        self.lock = threading.RLock()
        self.pairs = {}        # (name, scope_key) -> Pair
        self.idempotency = {}  # (name, raw body bytes) -> (scope_key, version)
        self.schemas = {}      # schema_name -> [schema, ...]
        self.bindings = {}     # (name, scope_key) -> (schema_name, schema_version)

    # -- schemas ---------------------------------------------------------

    def create_schema(self, sname, body):
        has_schema = "schema" in body
        has_raw = "raw_schema" in body
        if has_schema == has_raw:
            raise invalid("exactly one of schema or raw_schema is required", field="schema")
        if has_raw:
            schema = parse_raw(body["raw_schema"], body.get("raw_format"),
                               ("json", "yaml"), "raw_schema")
        else:
            schema = body["schema"]
        check_schema(schema)
        with self.lock:
            versions = self.schemas.setdefault(sname, [])
            if len(versions) >= MAX_SCHEMA_VERSIONS:
                raise conflict("maximum number of schema versions reached",
                               max_versions=MAX_SCHEMA_VERSIONS)
            versions.append(schema)
            return {"name": sname, "version": len(versions)}

    def _schema_versions(self, sname):
        versions = self.schemas.get(sname)
        if not versions:
            raise not_found("schema not found", name=sname)
        return versions

    def list_schema_versions(self, sname):
        with self.lock:
            versions = self._schema_versions(sname)
            return {"name": sname,
                    "versions": [{"version": i + 1} for i in range(len(versions))]}

    def get_schema(self, sname, version):
        with self.lock:
            versions = self._schema_versions(sname)
            if version > len(versions):
                raise not_found("schema version not found", name=sname, version=version)
            return {"name": sname, "version": version, "schema": versions[version - 1]}

    def lookup_schema_ref(self, sname, version):
        """Returns the schema document; 404 for unknown name, 409 for unknown version."""
        versions = self._schema_versions(sname)
        if version > len(versions):
            raise conflict("schema version does not exist", name=sname, version=version)
        return versions[version - 1]

    def effective_schema(self, name, scope, body):
        """Returns ((schema_name, version), schema) or (None, None)."""
        if body.get("schema_ref") is not None:
            ref = parse_schema_ref(body["schema_ref"])
        else:
            ref = self.bindings.get((name, scope_key(scope)))
            if ref is None:
                return None, None
        return ref, self.lookup_schema_ref(*ref)

    def bind(self, name, body):
        scope = require_scope(body)
        if "schema_ref" not in body:
            raise invalid("schema_ref is required", field="schema_ref")
        ref = parse_schema_ref(body["schema_ref"])
        with self.lock:
            self.lookup_schema_ref(*ref)
            self.bindings[(name, scope_key(scope))] = ref
            return {"name": name, "scope": scope,
                    "schema_ref": {"name": ref[0], "version": ref[1]}, "active": True}

    def get_binding(self, name, body):
        scope = require_scope(body)
        with self.lock:
            ref = self.bindings.get((name, scope_key(scope)))
            if ref is None:
                raise not_found("no schema bound", name=name, scope=scope)
            return {"name": name, "scope": scope,
                    "schema_ref": {"name": ref[0], "version": ref[1]}}

    def validate(self, name, body):
        scope = require_scope(body)
        version = body.get("version")
        if version is not None:
            version = parse_version(version)
        mode = body.get("mode")
        if mode is None:
            mode = "resolved"
        if mode not in ("stored", "resolved"):
            raise invalid("mode must be 'stored' or 'resolved'", field="mode")
        if body.get("schema_ref") is not None:
            parse_schema_ref(body["schema_ref"])
        with self.lock:
            pair = self.get_pair(name, scope)
            if version is None:
                if pair.active is None:
                    raise not_found("no active version", name=name, scope=scope)
                version = pair.active
            stored = self.get_version(pair, name, scope, version)
            ref, schema = self.effective_schema(name, scope, body)
            if ref is None:
                raise ApiError(404, "schema_not_bound", "no schema bound to this config",
                               {"name": name, "scope": scope})
            if mode == "stored":
                target = stored["config"]
            else:
                target = Resolver(self).resolve_root(name, scope, version)
            validate_against(schema, target)
            return {"name": name, "scope": scope, "version_used": version, "mode": mode,
                    "valid": True,
                    "validated_against": {"name": ref[0], "version": ref[1]}}

    def get_pair(self, name, scope):
        pair = self.pairs.get((name, scope_key(scope)))
        if pair is None or not pair.versions:
            raise not_found("config not found", name=name, scope=scope)
        return pair

    @staticmethod
    def get_version(pair, name, scope, version):
        if version < 1 or version > len(pair.versions):
            raise not_found("version not found", name=name, scope=scope, version=version)
        return pair.versions[version - 1]

    # -- operations ------------------------------------------------------

    def create(self, name, raw, body):
        scope = require_scope(body)
        inherits = body.get("inherits_active", False)
        if inherits is None:
            inherits = False
        if not isinstance(inherits, bool):
            raise invalid("inherits_active must be a boolean", field="inherits_active")
        has_config = body.get("config") is not None
        has_raw = body.get("raw_config") is not None
        has_includes = body.get("includes") is not None
        config = body.get("config")
        if has_config and has_raw:
            raise invalid("config and raw_config are mutually exclusive", field="raw_config")
        if has_config and not isinstance(config, dict):
            raise invalid("config must be a JSON object", field="config")
        if has_raw:
            config = parse_raw_config(body)
            has_config = True
        if body.get("schema_ref") is not None:
            parse_schema_ref(body["schema_ref"])
        includes = validate_includes(body["includes"]) if has_includes else None
        if not has_config and not inherits:
            raise invalid("config is required", field="config")

        with self.lock:
            idem_key = (name, raw)
            if idem_key in self.idempotency:
                skey, version = self.idempotency[idem_key]
                pair = self.pairs[(name, skey)]
                return {"name": name, "scope": scope, "version": version,
                        "active": pair.active == version}

            key = (name, scope_key(scope))
            pair = self.pairs.get(key)
            if inherits and pair is not None and pair.active is not None:
                base = pair.versions[pair.active - 1]
                if not has_config:
                    config = base["config"]
                else:
                    # inherit omitted config keys from the active version
                    config = overlay(base["config"], config)
                if not has_includes:
                    includes = base["includes"]
            if config is None:
                config = {}
            if includes is None:
                includes = []
            _ref, schema = self.effective_schema(name, scope, body)
            if _ref is not None:
                validate_against(schema, config)
            if pair is None:
                pair = Pair()
                self.pairs[key] = pair
            if len(pair.versions) >= MAX_VERSIONS:
                raise conflict("maximum number of versions reached",
                               max_versions=MAX_VERSIONS)
            pair.versions.append({"config": config, "includes": includes})
            version = len(pair.versions)
            pair.active = version
            self.idempotency[idem_key] = (key[1], version)
            return {"name": name, "scope": scope, "version": version, "active": True}

    def list_versions(self, name, body):
        scope = require_scope(body)
        with self.lock:
            pair = self.get_pair(name, scope)
            return {"name": name, "scope": scope,
                    "versions": [{"version": i + 1, "active": pair.active == i + 1}
                                 for i in range(len(pair.versions))]}

    def raw_version(self, name, version, body):
        scope = require_scope(body)
        with self.lock:
            pair = self.get_pair(name, scope)
            v = self.get_version(pair, name, scope, version)
            return {"name": name, "scope": scope, "version": version,
                    "active": pair.active == version,
                    "config": v["config"], "includes": v["includes"]}

    def active(self, name, body):
        scope = require_scope(body)
        with self.lock:
            pair = self.get_pair(name, scope)
            if pair.active is None:
                raise not_found("no active version", name=name, scope=scope)
            return self.raw_version(name, pair.active, body)

    def activate(self, name, version, body):
        scope = require_scope(body)
        with self.lock:
            pair = self.get_pair(name, scope)
            if version < 1 or version > len(pair.versions):
                raise conflict("version does not exist for this config",
                               name=name, scope=scope, version=version)
            pair.active = version
            return {"name": name, "scope": scope, "version": version, "active": True}

    def rollback(self, name, body):
        scope = require_scope(body)
        if "to_version" not in body:
            raise invalid("to_version is required", field="to_version")
        to_version = parse_version(body["to_version"], "to_version")
        with self.lock:
            pair = self.get_pair(name, scope)
            if to_version < 1 or to_version > len(pair.versions):
                raise conflict("rollback target version does not exist",
                               name=name, scope=scope, to_version=to_version)
            if pair.active is not None and to_version > pair.active:
                raise conflict("rollback target must not be newer than the active version",
                               active_version=pair.active, to_version=to_version)
            pair.active = to_version
            return {"name": name, "scope": scope, "version": to_version, "active": True}

    def resolve(self, name, body):
        scope = require_scope(body)
        version = body.get("version")
        if version is not None:
            version = parse_version(version)
        dry_run = body.get("dry_run", False)
        if dry_run is None:
            dry_run = False
        if not isinstance(dry_run, bool):
            raise invalid("dry_run must be a boolean", field="dry_run")
        with self.lock:
            resolver = Resolver(self)
            if dry_run and ("config" in body or "includes" in body):
                # Resolve a candidate (not stored) version on top of current state.
                config = body.get("config") or {}
                if not isinstance(config, dict):
                    raise invalid("config must be a JSON object", field="config")
                includes = validate_includes(body.get("includes") or [])
                result = resolver.resolve_candidate(name, scope, config, includes)
                version_used = None
            else:
                pair = self.get_pair(name, scope)
                if version is None:
                    if pair.active is None:
                        raise not_found("no active version", name=name, scope=scope)
                    version = pair.active
                self.get_version(pair, name, scope, version)
                result = resolver.resolve_root(name, scope, version)
                version_used = version
            out = {"name": name, "scope": scope, "version_used": version_used,
                   "resolved_config": result,
                   "resolution_graph": [
                       {"name": n, "scope": s, "version_used": v}
                       for (n, _sk, v, s) in resolver.graph]}
            ref, schema = self.effective_schema(name, scope, body)
            if ref is not None:
                validate_against(schema, result)
                out["validated_against"] = {"name": ref[0], "version": ref[1]}
            return out


# --------------------------------------------------------------------------
# Resolution
# --------------------------------------------------------------------------

def _pointer(path):
    return "".join("/" + p.replace("~", "~0").replace("/", "~1") for p in path)


def overlay(left, right):
    """Lenient deep merge used for inherits_active: right wins, objects merge."""
    out = dict(left)
    for k, rv in right.items():
        lv = out.get(k)
        if isinstance(lv, dict) and isinstance(rv, dict):
            out[k] = overlay(lv, rv)
        else:
            out[k] = rv
    return out


def deep_merge(left, right, path=()):
    """Merge right into a copy of left. Both are dicts."""
    out = dict(left)
    for k, rv in right.items():
        if k in out:
            lv = out[k]
            l_obj, r_obj = isinstance(lv, dict), isinstance(rv, dict)
            if l_obj and r_obj:
                out[k] = deep_merge(lv, rv, path + (k,))
                continue
            if l_obj != r_obj:
                raise unprocessable("incompatible types during merge",
                                    path=_pointer(path + (k,)))
        out[k] = rv
    return out


class Resolver:
    def __init__(self, store):
        self.store = store
        self.graph = []     # ordered unique (name, scope_key, version, scope)
        self.seen = set()
        self.cache = {}     # triplet -> (resolved, subgraph list)
        self.stack = []

    def _lookup(self, ref):
        name, scope = ref["name"], ref["scope"]
        pair = self.store.pairs.get((name, scope_key(scope)))
        if pair is None or not pair.versions:
            raise not_found("included config not found", name=name, scope=scope)
        version = ref.get("version")
        if version is None:
            if pair.active is None:
                raise not_found("included config has no active version",
                                name=name, scope=scope)
            version = pair.active
        self.store.get_version(pair, name, scope, version)
        return name, scope, version

    def _record(self, entries):
        for e in entries:
            key = e[:3]
            if key not in self.seen:
                self.seen.add(key)
                self.graph.append(e)

    def _resolve(self, name, scope, version, config, includes):
        """Returns (resolved, ordered subgraph entries)."""
        trip = (name, scope_key(scope), version)
        if trip in self.cache:
            return self.cache[trip]
        if version is not None and trip in self.stack:
            raise ApiError(409, "cycle_detected", "include cycle detected",
                           {"cycle": [{"name": n, "scope": json.loads(sk), "version": v}
                                      for (n, sk, v) in self.stack[self.stack.index(trip):]
                                      + [trip]]})
        if len(self.stack) > MAX_INCLUDE_DEPTH:
            raise unprocessable("include chain too deep", reason="max_depth",
                                max_depth=MAX_INCLUDE_DEPTH)
        self.stack.append(trip)
        acc = {}
        sub = []
        sub_seen = set()
        for ref in includes:
            n, s, v = self._lookup(ref)
            stored = self.store.pairs[(n, scope_key(s))].versions[v - 1]
            resolved, entries = self._resolve(n, s, v, stored["config"], stored["includes"])
            acc = deep_merge(acc, resolved)
            for e in entries:
                if e[:3] not in sub_seen:
                    sub_seen.add(e[:3])
                    sub.append(e)
        acc = deep_merge(acc, config)
        if trip not in sub_seen:
            sub.append((name, trip[1], version, scope))
        self.stack.pop()
        result = (acc, sub)
        if version is not None:
            self.cache[trip] = result
        return result

    def resolve_root(self, name, scope, version):
        stored = self.store.pairs[(name, scope_key(scope))].versions[version - 1]
        resolved, entries = self._resolve(name, scope, version,
                                          stored["config"], stored["includes"])
        self._record(entries)
        return resolved

    def resolve_candidate(self, name, scope, config, includes):
        resolved, entries = self._resolve(name, scope, None, config, includes)
        self._record(entries)
        return resolved


# --------------------------------------------------------------------------
# HTTP layer
# --------------------------------------------------------------------------

STORE = Store()

ROUTE_SIMPLE = re.compile(
    r"^/v1/configs/([^/]+?)(?::(versions|active|rollback|resolve|bind|validate))?$")
ROUTE_BINDING = re.compile(r"^/v1/configs/([^/]+)/schema$")
ROUTE_SCHEMA = re.compile(r"^/v1/schemas/([^/]+)(?:/([^/]+))?$")
ROUTE_VERSION = re.compile(r"^/v1/configs/([^/]+)/([^/:]+)(:activate)?$")


def _name(seg):
    name = unquote(seg)
    if not name:
        raise invalid("name must be a non-empty string", field="name")
    return name


def _path_version(seg):
    try:
        v = int(seg)
    except ValueError:
        raise invalid("version must be a positive integer", field="version")
    if v < 1:
        raise invalid("version must be a positive integer", field="version")
    return v


def dispatch(method, path, raw):
    if path == "/healthz":
        if method != "GET":
            raise ApiError(405, "method_not_allowed", "method not allowed")
        return 200, {"ok": True}
    if not (path.startswith("/v1/configs/") or path.startswith("/v1/schemas/")):
        raise not_found("route not found", path=path)
    if method != "POST":
        raise ApiError(405, "method_not_allowed", "method not allowed")

    m = ROUTE_SCHEMA.match(path)
    if m:
        sname = _name(m.group(1))
        body = parse_body(raw)
        sub = m.group(2)
        if sub is None:
            return 201, STORE.create_schema(sname, body)
        if sub == "versions":
            return 200, STORE.list_schema_versions(sname)
        return 200, STORE.get_schema(sname, _path_version(sub))

    m = ROUTE_BINDING.match(path)
    if m:
        return 200, STORE.get_binding(_name(m.group(1)), parse_body(raw))

    m = ROUTE_VERSION.match(path)
    if m:
        name, version = _name(m.group(1)), _path_version(m.group(2))
        body = parse_body(raw)
        if m.group(3):
            return 200, STORE.activate(name, version, body)
        return 200, STORE.raw_version(name, version, body)

    m = ROUTE_SIMPLE.match(path)
    if m:
        name, action = _name(m.group(1)), m.group(2)
        body = parse_body(raw)
        if action is None:
            return 201, STORE.create(name, raw, body)
        if action == "versions":
            return 200, STORE.list_versions(name, body)
        if action == "active":
            return 200, STORE.active(name, body)
        if action == "rollback":
            return 200, STORE.rollback(name, body)
        if action == "resolve":
            return 200, STORE.resolve(name, body)
        if action == "bind":
            return 200, STORE.bind(name, body)
        if action == "validate":
            return 200, STORE.validate(name, body)
    raise not_found("route not found", path=path)


class Handler(BaseHTTPRequestHandler):
    server_version = "ConfigServer/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # keep stdout/stderr quiet
        pass

    def _send(self, status, payload, close=False):
        data = canonical_json(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        if close:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(data)

    def _send_error(self, err, close=False):
        self._send(err.status, {"error": {"code": err.code, "message": err.message,
                                          "details": err.details}}, close)

    def _read_body(self):
        length = self.headers.get("Content-Length")
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            raise ApiError(400, "invalid_input", "chunked bodies are not supported")
        if length is None:
            return b""
        try:
            length = int(length)
        except ValueError:
            raise invalid("invalid Content-Length")
        if length < 0:
            raise invalid("invalid Content-Length")
        if length > MAX_BODY:
            # drain (bounded) so the client sees the response rather than a reset
            remaining = length
            while remaining > 0:
                chunk = self.rfile.read(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
            raise ApiError(413, "too_large", "request body exceeds 1 MiB",
                           {"max_bytes": MAX_BODY})
        return self.rfile.read(length)

    def _handle(self, method):
        close = False
        try:
            path = self.path.split("?", 1)[0]
            try:
                raw = self._read_body()
            except ApiError:
                close = True
                raise
            status, payload = dispatch(method, path, raw)
            self._send(status, payload)
        except ApiError as err:
            self._send_error(err, close)
        except Exception as exc:  # pragma: no cover
            self._send_error(ApiError(500, "internal", "internal error",
                                      {"type": type(exc).__name__}), True)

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
