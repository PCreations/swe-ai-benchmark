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

import policy_layer

MAX_BODY = 1024 * 1024
MAX_SCHEMA_VERSIONS = 1000
MAX_INCLUDE_DEPTH = 64
MAX_VERSIONS = 10000
MAX_PROPOSALS = 1000
MAX_REVIEWS = 1000
MAX_TITLE_BYTES = 200
MAX_DESCRIPTION_BYTES = 8 * 1024
MAX_LABELS = 32
MAX_LABEL_BYTES = 32
MAX_ACTOR_BYTES = 128
LABEL_RE = re.compile(r"^[a-z0-9._-]+$")
DEFAULT_POLICY = {"required_approvals": 2, "allow_author_approval": False,
                  "allowed_reviewers": None}
CLOSED_STATUSES = ("merged", "withdrawn", "superseded")
PROPOSAL_STATUSES = ("open", "approved", "rejected", "merged", "withdrawn", "superseded")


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


def approval_required(msg, **details):
    return ApiError(409, "approval_required", msg, details)


def stale_base(msg, **details):
    return ApiError(409, "stale_base", msg, details)


def policy_violation(msg, **details):
    return ApiError(422, "policy_violation", msg, details)


def compact_json(value):
    return json.dumps(_normalize_numbers(value), sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), allow_nan=False)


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
    __slots__ = ("versions", "active", "merged", "proposals")

    def __init__(self):
        self.versions = []  # list of {"config": ..., "includes": ...}
        self.active = None
        self.merged = set()   # versions that have ever been activated (non-draft)
        self.proposals = []   # proposal ids, ascending


class Store(policy_layer.PolicyMixin):
    def __init__(self):
        self.lock = threading.RLock()
        self._init_policies()
        self.pairs = {}        # (name, scope_key) -> Pair
        self.policies = {}     # (name, scope_key) -> policy dict
        self.proposals = {}    # proposal_id -> proposal dict
        self.next_proposal_id = 1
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
            return {"name": name, "scope": scope, "version": version,
                    "status": "draft", "active": False}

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
        pid = body.get("proposal_id")
        with self.lock:
            pair = self.get_pair(name, scope)
            return self._activate_via_proposal(name, scope, pair, version, pid)

    def rollback(self, name, body):
        scope = require_scope(body)
        if "to_version" not in body:
            raise invalid("to_version is required", field="to_version")
        to_version = parse_version(body["to_version"], "to_version")
        pid = body.get("proposal_id")
        with self.lock:
            pair = self.get_pair(name, scope)
            return self._activate_via_proposal(name, scope, pair, to_version, pid)

    def _activate_via_proposal(self, name, scope, pair, version, pid):
        if pid is None or not is_int(pid):
            raise approval_required("activation requires an approved proposal",
                                    name=name, scope=scope, version=version)
        prop = self.proposals.get(pid)
        if (prop is None or prop["name"] != name
                or scope_key(prop["scope"]) != scope_key(scope)
                or prop["draft_version"] != version):
            raise approval_required("no matching proposal for this version",
                                    proposal_id=pid, version=version)
        if prop["status"] == "merged":
            return prop["merge_result"]
        if prop["status"] != "approved":
            raise approval_required("proposal is not approved",
                                    proposal_id=pid, status=prop["status"])
        return self._merge(prop)

    # -- policies --------------------------------------------------------

    def policy(self, name, body):
        scope = require_scope(body)
        key = (name, scope_key(scope))
        setting = any(k in body for k in DEFAULT_POLICY)
        with self.lock:
            current = dict(self.policies.get(key, DEFAULT_POLICY))
            if setting:
                new = dict(current)
                if "required_approvals" in body:
                    ra = body["required_approvals"]
                    if not is_int(ra) or not 1 <= ra <= 10:
                        raise policy_violation("required_approvals must be an integer in [1, 10]",
                                               field="required_approvals")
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
                            raise invalid("allowed_reviewers must be a list or null",
                                          field="allowed_reviewers")
                        for a in ar:
                            check_actor(a, "allowed_reviewers")
                        ar = sorted(set(ar))
                    new["allowed_reviewers"] = ar
                self.policies[key] = new
                current = new
            out = {"name": name, "scope": scope}
            out.update(current)
            return out

    # -- proposals -------------------------------------------------------

    def propose(self, name, version, body):
        scope = require_scope(body)
        author = check_actor(body.get("author"), "author")
        title = body.get("title")
        if title is not None:
            if not isinstance(title, str):
                raise invalid("title must be a string", field="title")
            if len(title.encode("utf-8")) > MAX_TITLE_BYTES:
                raise invalid("title exceeds 200 bytes", field="title")
        description = body.get("description")
        if description is not None:
            if not isinstance(description, str):
                raise invalid("description must be a string", field="description")
            if len(description.encode("utf-8")) > MAX_DESCRIPTION_BYTES:
                raise invalid("description exceeds 8 KiB", field="description")
        labels = body.get("labels")
        if labels is None:
            labels = []
        if not isinstance(labels, list):
            raise invalid("labels must be a list", field="labels")
        if len(labels) > MAX_LABELS:
            raise invalid("too many labels", field="labels", max_items=MAX_LABELS)
        for lab in labels:
            if (not isinstance(lab, str) or not LABEL_RE.match(lab)
                    or len(lab.encode("utf-8")) > MAX_LABEL_BYTES):
                raise invalid("labels must match [a-z0-9._-]+ and be at most 32 bytes",
                              field="labels")
        labels = sorted(set(labels))
        has_base = "base_version" in body
        base_version = body.get("base_version")
        # 0 (like null) denotes "no active version yet"; versions are 1-based.
        if base_version is not None and (not is_int(base_version) or base_version < 0):
            raise invalid("base_version must be a non-negative integer or null",
                          field="base_version")
        with self.lock:
            pair = self.get_pair(name, scope)
            if version > len(pair.versions):
                raise conflict("version does not exist for this config",
                               name=name, scope=scope, version=version)
            if version in pair.merged or pair.active == version:
                raise conflict("version is not a draft", name=name, scope=scope,
                               version=version)
            if not has_base:
                base_version = pair.active
            if (base_version or None) != pair.active:
                raise stale_base("base_version does not match the active version",
                                 base_version=base_version, active_version=pair.active)
            if len(pair.proposals) >= MAX_PROPOSALS:
                raise conflict("maximum number of proposals reached",
                               max_proposals=MAX_PROPOSALS)
            draft = pair.versions[version - 1]
            resolver = Resolver(self)
            draft_resolved = resolver.resolve_root(name, scope, version)
            ref, schema = self.effective_schema(name, scope, body)
            if ref is not None:
                validate_against(schema, draft["config"])
                validate_against(schema, draft_resolved)
            policy_summary = self.run_policies(
                name, scope, version, draft_resolved,
                [{"name": n, "scope": s, "version_used": v} for (n, _k, v, s) in resolver.graph])
            if policy_summary["tally"]["errors"]:
                raise policy_violation("proposal violates organization policies",
                                       **policy_summary)
            if not base_version:
                base_cfg, base_inc, base_resolved = {}, [], {}
            else:
                base = pair.versions[base_version - 1]
                base_cfg, base_inc = base["config"], base["includes"]
                try:
                    base_resolved = Resolver(self).resolve_root(name, scope, base_version)
                except ApiError:
                    base_resolved = {}
            diffs = build_diffs(base_cfg, draft["config"], base_inc, draft["includes"],
                                base_resolved, draft_resolved)
            # supersede earlier non-closed proposals for the same draft
            for opid in pair.proposals:
                other = self.proposals[opid]
                if other["draft_version"] == version and other["status"] not in CLOSED_STATUSES:
                    other["status"] = "superseded"
            pid = self.next_proposal_id
            self.next_proposal_id += 1
            policy = dict(self.policies.get((name, scope_key(scope)), DEFAULT_POLICY))
            prop = {
                "proposal_id": pid, "name": name, "scope": scope,
                "draft_version": version, "base_version": base_version,
                "author": author, "title": title, "description": description,
                "labels": labels, "status": "open", "quorum": policy,
                "reviews": {}, "diffs": diffs, "merge_result": None,
                "withdraw_reason": None, "policy_summary": policy_summary,
            }
            self.proposals[pid] = prop
            pair.proposals.append(pid)
            return proposal_doc(prop)

    def _get_proposal(self, pid):
        prop = self.proposals.get(pid)
        if prop is None:
            raise not_found("proposal not found", proposal_id=pid)
        return prop

    def get_proposal(self, pid, body):
        with self.lock:
            return proposal_doc(self._get_proposal(pid))

    def list_proposals(self, name, body):
        scope = require_scope(body)
        status = body.get("status")
        if status is None:
            status = "any"
        if status != "any" and status not in PROPOSAL_STATUSES:
            raise invalid("invalid status filter", field="status")
        with self.lock:
            pair = self.pairs.get((name, scope_key(scope)))
            ids = pair.proposals if pair is not None else []
            items = [proposal_doc(self.proposals[i]) for i in sorted(ids)
                     if status == "any" or self.proposals[i]["status"] == status]
            return {"name": name, "scope": scope, "proposals": items}

    def review(self, pid, body):
        actor = check_actor(body.get("actor"), "actor")
        decision = body.get("decision")
        if decision not in ("approve", "reject"):
            raise invalid("decision must be 'approve' or 'reject'", field="decision")
        message = body.get("message")
        if message is not None and not isinstance(message, str):
            raise invalid("message must be a string", field="message")
        with self.lock:
            prop = self._get_proposal(pid)
            if prop["status"] in CLOSED_STATUSES:
                return proposal_doc(prop)
            q = prop["quorum"]
            if q["allowed_reviewers"] is not None and actor not in q["allowed_reviewers"]:
                raise policy_violation("actor is not an allowed reviewer", actor=actor)
            if decision == "approve" and actor == prop["author"] \
                    and not q["allow_author_approval"]:
                raise policy_violation("author may not approve their own proposal",
                                       actor=actor)
            if actor not in prop["reviews"] and len(prop["reviews"]) >= MAX_REVIEWS:
                raise conflict("maximum number of reviews reached", max_reviews=MAX_REVIEWS)
            prop["reviews"][actor] = {"decision": decision, "message": message}
            recompute_status(prop)
            return proposal_doc(prop)

    def withdraw(self, pid, body):
        actor = check_actor(body.get("actor"), "actor")
        reason = body.get("reason")
        if reason is not None and not isinstance(reason, str):
            raise invalid("reason must be a string", field="reason")
        with self.lock:
            prop = self._get_proposal(pid)
            if prop["status"] in CLOSED_STATUSES:
                return proposal_doc(prop)
            if actor != prop["author"]:
                raise policy_violation("only the author may withdraw a proposal", actor=actor)
            prop["status"] = "withdrawn"
            prop["withdraw_reason"] = reason
            return proposal_doc(prop)

    def merge(self, pid, body):
        with self.lock:
            prop = self._get_proposal(pid)
            if prop["status"] == "merged":
                return prop["merge_result"]
            if prop["status"] in CLOSED_STATUSES:
                return proposal_doc(prop)
            if prop["status"] != "approved":
                raise approval_required("proposal is not approved",
                                        proposal_id=pid, status=prop["status"])
            return self._merge(prop)

    def _merge(self, prop):
        name, scope = prop["name"], prop["scope"]
        pair = self.pairs[(name, scope_key(scope))]
        if pair.active != (prop["base_version"] or None):
            raise stale_base("active version changed since the proposal was created",
                             base_version=prop["base_version"], active_version=pair.active)
        version = prop["draft_version"]
        if version > len(pair.versions):
            raise ApiError(409, "not_mergeable", "draft version no longer exists",
                           {"version": version})
        try:
            resolved = Resolver(self).resolve_root(name, scope, version)
            ref, schema = self.effective_schema(name, scope, {})
            if ref is not None:
                validate_against(schema, resolved)
        except ApiError as err:
            details = {"reason": err.code}
            details.update(err.details)
            raise ApiError(409, "not_mergeable", "merge validation failed", details)
        result = self.run_policies(name, scope, version, resolved)
        if result["tally"]["errors"]:
            details = dict(result)
            details["reason"] = "policy_violation"
            raise ApiError(409, "not_mergeable", "policy violations block the merge", details)
        previous = pair.active
        pair.active = version
        pair.merged.add(version)
        prop["status"] = "merged"
        prop["merge_result"] = {
            "name": name, "scope": scope, "proposal_id": prop["proposal_id"],
            "activated_version": version, "previous_active": previous,
            "status": "merged", "version": version, "active": True,
        }
        for opid in pair.proposals:
            other = self.proposals[opid]
            if opid != prop["proposal_id"] and other["status"] not in CLOSED_STATUSES:
                other["status"] = "superseded"
        return prop["merge_result"]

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
# Workflow helpers (actors, proposals, diffs)
# --------------------------------------------------------------------------

def check_actor(value, field):
    if not isinstance(value, str) or not value:
        raise invalid("%s must be a non-empty string" % field, field=field)
    if len(value.encode("utf-8")) > MAX_ACTOR_BYTES:
        raise invalid("%s exceeds 128 bytes" % field, field=field)
    return value


def recompute_status(prop):
    if prop["status"] in CLOSED_STATUSES:
        return
    approvals = sum(1 for r in prop["reviews"].values() if r["decision"] == "approve")
    rejections = sum(1 for r in prop["reviews"].values() if r["decision"] == "reject")
    if rejections:
        prop["status"] = "rejected"
    elif approvals >= prop["quorum"]["required_approvals"]:
        prop["status"] = "approved"
    else:
        prop["status"] = "open"


def proposal_doc(prop):
    reviews = prop["reviews"]
    by_actor = []
    for actor in sorted(reviews):
        entry = {"actor": actor, "decision": reviews[actor]["decision"]}
        if reviews[actor]["message"] is not None:
            entry["message"] = reviews[actor]["message"]
        by_actor.append(entry)
    doc = {
        "proposal_id": prop["proposal_id"], "name": prop["name"], "scope": prop["scope"],
        "draft_version": prop["draft_version"], "base_version": prop["base_version"],
        "author": prop["author"], "title": prop["title"],
        "description": prop["description"], "labels": prop["labels"],
        "status": prop["status"], "quorum": prop["quorum"],
        "tally": {
            "approvals": sum(1 for e in by_actor if e["decision"] == "approve"),
            "rejections": sum(1 for e in by_actor if e["decision"] == "reject"),
            "by_actor": by_actor,
        },
        "diffs": prop["diffs"],
    }
    # Optional string metadata is omitted when not supplied (never null).
    for key in ("title", "description"):
        if doc[key] is None:
            del doc[key]
    if prop["withdraw_reason"] is not None:
        doc["withdraw_reason"] = prop["withdraw_reason"]
    if prop.get("policy_summary") is not None:
        doc["policy_summary"] = prop["policy_summary"]
    return doc


def _same(a, b):
    return compact_json(a) == compact_json(b)


_OP_ORDER = {"remove": 0, "replace": 1, "add": 2}


def json_patch(old, new):
    ops = []

    def walk(a, b, path):
        for k in set(a) | set(b):
            p = path + (k,)
            if k not in b:
                ops.append({"op": "remove", "path": _pointer(p), "_old": a[k]})
            elif k not in a:
                ops.append({"op": "add", "path": _pointer(p), "value": b[k]})
            elif isinstance(a[k], dict) and isinstance(b[k], dict):
                walk(a[k], b[k], p)
            elif not _same(a[k], b[k]):
                ops.append({"op": "replace", "path": _pointer(p), "value": b[k],
                            "_old": a[k]})

    walk(old, new, ())
    ops.sort(key=lambda o: (o["path"], _OP_ORDER[o["op"]]))
    return ops


def _strip(ops):
    return [{k: v for k, v in o.items() if not k.startswith("_")} for o in ops]


def _ref_out(ref):
    return {"name": ref["name"], "scope": ref["scope"], "version": ref.get("version")}


def includes_changes(old, new):
    changes = []
    for i in range(max(len(old), len(new))):
        a = old[i] if i < len(old) else None
        b = new[i] if i < len(new) else None
        if a is not None and b is not None:
            if a["name"] == b["name"] and scope_key(a["scope"]) == scope_key(b["scope"]):
                if a.get("version") != b.get("version"):
                    changes.append({"op": "update", "index": i, "ref": _ref_out(b),
                                    "from_version": a.get("version"),
                                    "to_version": b.get("version")})
                continue
            changes.append({"op": "remove", "index": i, "ref": _ref_out(a)})
            changes.append({"op": "add", "index": i, "ref": _ref_out(b)})
        elif a is not None:
            changes.append({"op": "remove", "index": i, "ref": _ref_out(a)})
        else:
            changes.append({"op": "add", "index": i, "ref": _ref_out(b)})
    return changes


def human_lines(ops, inc_changes):
    cats = {"remove": 0, "replace": 1, "add": 2}
    lines = []
    for o in ops:
        if o["op"] == "remove":
            text = "DELETE %s" % o["path"]
        elif o["op"] == "replace":
            text = "REPLACE %s: %s -> %s" % (o["path"], compact_json(o["_old"]),
                                             compact_json(o["value"]))
        else:
            text = "SET %s: %s" % (o["path"], compact_json(o["value"]))
        lines.append(((cats[o["op"]], o["path"], 0), text))
    inc_order = {"remove": 0, "update": 1, "add": 2}
    for c in inc_changes:
        ref = c["ref"]
        ident = "%s@%s" % (ref["name"], compact_json(ref["scope"]))
        if c["op"] == "update":
            text = "INCLUDE_UPDATE [%d] %s: %s -> %s" % (
                c["index"], ident, compact_json(c["from_version"]),
                compact_json(c["to_version"]))
        else:
            text = "INCLUDE_%s [%d] %s v=%s" % (
                c["op"].upper(), c["index"], ident, compact_json(ref.get("version")))
        lines.append(((3, "", c["index"], inc_order[c["op"]]), text))
    lines.sort(key=lambda x: x[0])
    return [t for _k, t in lines]


def build_diffs(base_cfg, draft_cfg, base_inc, draft_inc, base_resolved, draft_resolved):
    raw_ops = json_patch(base_cfg, draft_cfg)
    resolved_ops = json_patch(base_resolved, draft_resolved)
    inc = includes_changes(base_inc, draft_inc)
    out_inc = []
    for c in inc:
        if c["op"] == "update":
            out_inc.append({"op": "update", "index": c["index"],
                            "from_version": c["from_version"], "to_version": c["to_version"]})
        else:
            out_inc.append(c)
    return {
        "raw_json_patch": _normalize_numbers(_strip(raw_ops)),
        "resolved_json_patch": _normalize_numbers(_strip(resolved_ops)),
        "includes_changes": out_inc,
        "human": human_lines(raw_ops, inc),
    }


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

policy_layer.set_api(sys.modules[__name__])
STORE = Store()

ROUTE_SIMPLE = re.compile(
    r"^/v1/configs/([^/:]+)(?::(versions|active|rollback|resolve|bind|validate|policy|create))?$")
ROUTE_BINDING = re.compile(r"^/v1/configs/([^/:]+)/schema$")
ROUTE_SCHEMA = re.compile(r"^/v1/schemas/([^/]+)(?:/([^/]+))?$")
ROUTE_VERSION = re.compile(r"^/v1/configs/([^/:]+)/([^/:]+)(?::(activate|propose))?$")
ROUTE_VERSIONS_ACTIVATE = re.compile(
    r"^/v1/configs/([^/:]+)/versions/([^/:]+)(?::(activate|propose))?$")
ROUTE_VERSIONS_CREATE = re.compile(r"^/v1/configs/([^/:]+)/versions(?::create)?$")
ROUTE_PROPOSALS_LIST = re.compile(r"^/v1/configs/([^/:]+)/proposals:list$")
ROUTE_BUNDLE_VERSIONS = re.compile(r"^/v1/policies/bundles/([^/:]+)/versions(:list)?$")
ROUTE_BUNDLE_GET = re.compile(r"^/v1/policies/bundles/([^/:]+)/versions/([^/:]+):get$")
ROUTE_PROPOSAL = re.compile(r"^/v1/proposals/([^/:]+):(get|review|merge|withdraw)$")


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
    if not (path.startswith("/v1/configs/") or path.startswith("/v1/schemas/")
            or path.startswith("/v1/proposals/") or path.startswith("/v1/policies/")):
        raise not_found("route not found", path=path)
    if method != "POST":
        raise ApiError(405, "method_not_allowed", "method not allowed")

    if path.startswith("/v1/policies/"):
        return dispatch_policies(path, raw)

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

    m = ROUTE_PROPOSAL.match(path)
    if m:
        pid = _path_version(m.group(1))
        body = parse_body(raw)
        action = m.group(2)
        if action == "get":
            return 200, STORE.get_proposal(pid, body)
        if action == "review":
            return 200, STORE.review(pid, body)
        if action == "merge":
            return 200, STORE.merge(pid, body)
        return 200, STORE.withdraw(pid, body)

    m = ROUTE_PROPOSALS_LIST.match(path)
    if m:
        return 200, STORE.list_proposals(_name(m.group(1)), parse_body(raw))

    m = ROUTE_VERSIONS_ACTIVATE.match(path)
    if m:
        name, version = _name(m.group(1)), _path_version(m.group(2))
        body = parse_body(raw)
        if m.group(3) == "activate":
            return 200, STORE.activate(name, version, body)
        if m.group(3) == "propose":
            return 201, STORE.propose(name, version, body)
        return 200, STORE.raw_version(name, version, body)

    m = ROUTE_VERSIONS_CREATE.match(path)
    if m:
        # collection-style version creation, same as POST /v1/configs/{name}
        return 201, STORE.create(_name(m.group(1)), raw, parse_body(raw))

    m = ROUTE_VERSION.match(path)
    if m:
        name, version = _name(m.group(1)), _path_version(m.group(2))
        body = parse_body(raw)
        if m.group(3) == "activate":
            return 200, STORE.activate(name, version, body)
        if m.group(3) == "propose":
            return 201, STORE.propose(name, version, body)
        return 200, STORE.raw_version(name, version, body)

    m = ROUTE_SIMPLE.match(path)
    if m:
        name, action = _name(m.group(1)), m.group(2)
        body = parse_body(raw)
        if action is None or action == "create":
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
        if action == "policy":
            return 200, STORE.policy(name, body)
    raise not_found("route not found", path=path)


def dispatch_policies(path, raw):
    m = ROUTE_BUNDLE_VERSIONS.match(path)
    if m:
        bname = _name(m.group(1))
        body = parse_body(raw)
        if m.group(2):
            return 200, STORE.list_bundle_versions(bname, body)
        return 201, STORE.create_bundle(bname, body)
    m = ROUTE_BUNDLE_GET.match(path)
    if m:
        bname = _name(m.group(1))
        body = parse_body(raw)
        try:
            version = int(m.group(2))
        except ValueError:
            raise ApiError(404, "policy_not_found", "bundle version not found",
                           {"bundle": bname, "version": m.group(2)})
        return 200, STORE.get_bundle_version(bname, version, body)
    if path == "/v1/policies/bindings":
        return 201, STORE.create_policy_binding(parse_body(raw))
    if path == "/v1/policies/bindings:list":
        return 200, STORE.list_policy_bindings(parse_body(raw))
    if path == "/v1/policies/stack":
        return 200, STORE.policy_stack(parse_body(raw))
    if path == "/v1/policies/evaluate":
        return 200, STORE.evaluate_policies(parse_body(raw))
    if path == "/v1/policies/explain":
        return 200, STORE.explain_violation(parse_body(raw))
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
