#!/usr/bin/env python3
"""Versioned JSON configuration service.

Stores immutable config versions per (name, scope), supports activation,
rollback, and resolution of transitive includes with deterministic deep-merge.
Standard library only.
"""
import argparse
import json
import math
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

MAX_BODY_BYTES = 1024 * 1024
MAX_INCLUDE_DEPTH = 64
MAX_VERSIONS = 10000

ACTIONS = ("versions", "active", "rollback", "resolve", "bind", "validate",
           "policy")


# --------------------------------------------------------------------------
# Errors & JSON helpers
# --------------------------------------------------------------------------

class APIError(Exception):
    def __init__(self, status, code, message, details=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


def invalid(message, **details):
    return APIError(400, "invalid_input", message, details)


def not_found(message, **details):
    return APIError(404, "not_found", message, details)


def conflict(message, **details):
    return APIError(409, "conflict", message, details)


def unprocessable(message, **details):
    return APIError(422, "unprocessable", message, details)


def _normalize_numbers(value):
    """Render integral floats as integers (canonical number form)."""
    if isinstance(value, float):
        if value.is_integer() and abs(value) < 1e16:
            return int(value)
        return value
    if isinstance(value, dict):
        return {k: _normalize_numbers(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_numbers(v) for v in value]
    return value


def canonical_json(value):
    return json.dumps(
        _normalize_numbers(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def _reject_constant(name):
    raise ValueError("invalid JSON constant: %s" % name)


def parse_json_body(raw):
    if raw is None or raw.strip() == b"":
        return {}
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise invalid("request body is not valid UTF-8")
    if text.startswith("﻿"):
        text = text[1:]
    try:
        body = json.loads(text, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        raise invalid("request body is not valid JSON", reason=str(exc))
    if not isinstance(body, dict):
        raise invalid("request body must be a JSON object")
    return body


def json_pointer(parts):
    if not parts:
        return ""
    return "".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in parts)


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def validate_scope(scope, field="scope", required=False):
    if scope is None:
        if required:
            raise invalid("%s is required" % field, field=field)
        return {}
    if not isinstance(scope, dict):
        raise invalid("%s must be an object of string to string" % field, field=field)
    for k, v in scope.items():
        if not isinstance(v, str):
            raise invalid(
                "%s values must be strings" % field, field=field, key=k
            )
    return dict(scope)


def validate_name(name):
    if not isinstance(name, str) or name == "":
        raise invalid("name must be a non-empty string", field="name")
    return name


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def validate_includes(includes):
    if includes is None:
        return []
    if not isinstance(includes, list):
        raise invalid("includes must be a list", field="includes")
    for i, ref in enumerate(includes):
        field = "includes[%d]" % i
        if not isinstance(ref, dict):
            raise invalid("include reference must be an object", field=field)
        name = ref.get("name")
        if not isinstance(name, str) or name == "":
            raise invalid(
                "include reference name must be a non-empty string",
                field=field + ".name",
            )
        if "scope" in ref:
            validate_scope(ref["scope"], field=field + ".scope")
        if "version" in ref and ref["version"] is not None:
            v = ref["version"]
            if not is_int(v):
                raise invalid(
                    "include reference version must be an integer or null",
                    field=field + ".version",
                )
            if v < 1:
                raise unprocessable(
                    "include reference version must be >= 1",
                    field=field + ".version",
                )
    return includes


def parse_version_segment(seg):
    try:
        if not seg or not (seg.isdigit() or (seg[0] == "-" and seg[1:].isdigit())):
            raise ValueError
        return int(seg)
    except ValueError:
        raise invalid("version must be an integer", field="version", value=seg)


# --------------------------------------------------------------------------
# Storage
# --------------------------------------------------------------------------

def scope_key(scope):
    return canonical_json(scope)


class ConfigEntry(object):
    __slots__ = ("name", "scope", "versions", "active")

    def __init__(self, name, scope):
        self.name = name
        self.scope = scope
        self.versions = []  # list of dicts {"config":..., "includes":...}
        self.active = None  # active version number


class Store(object):
    def __init__(self):
        self.lock = threading.RLock()
        self.entries = {}  # (name, scope_key) -> ConfigEntry
        self.idempotency = {}  # (name, canonical body) -> (scope_key, version)

    def get(self, name, scope):
        return self.entries.get((name, scope_key(scope)))

    def require(self, name, scope):
        entry = self.get(name, scope)
        if entry is None or not entry.versions:
            raise not_found(
                "config not found", name=name, scope=scope
            )
        return entry

    # ---- operations ----

    def create(self, name, body):
        scope = validate_scope(body.get("scope"))
        inherits = body.get("inherits_active", False)
        if inherits is None:
            inherits = False
        if not isinstance(inherits, bool):
            raise invalid("inherits_active must be a boolean", field="inherits_active")

        has_includes = "includes" in body and body["includes"] is not None
        includes = validate_includes(body.get("includes"))
        schema_ref = validate_schema_ref(body.get("schema_ref"))
        has_config, parsed_config = extract_config(body)
        if not has_config and not inherits:
            if "config" in body:
                raise invalid("config must be a JSON object", field="config")
            raise invalid("config is required", field="config")

        with self.lock:
            key = (name, scope_key(scope))
            entry = self.entries.get(key)
            active_data = None
            if entry is not None and entry.active is not None:
                active_data = entry.versions[entry.active - 1]

            if has_config and inherits and active_data is not None:
                config = _overlay(active_data["config"], parsed_config)
            elif has_config:
                config = parsed_config
            elif inherits and active_data is not None:
                config = active_data["config"]
            else:
                config = {}
            if has_includes:
                stored_includes = includes
            elif inherits and active_data is not None:
                stored_includes = active_data["includes"]
            else:
                stored_includes = []

            _, schema = SCHEMAS.effective(name, scope, schema_ref)
            if schema is not None:
                failure = validate_instance(schema, json.loads(canonical_json(config)))
                if failure is not None:
                    raise validation_failed(failure)

            if entry is None:
                entry = ConfigEntry(name, scope)
            if len(entry.versions) >= MAX_VERSIONS:
                raise conflict(
                    "maximum number of versions reached",
                    name=name, scope=scope, max_versions=MAX_VERSIONS,
                )
            # deep copies via JSON round-trip guarantee immutability
            entry.versions.append({
                "config": json.loads(canonical_json(config)),
                "includes": json.loads(json.dumps(stored_includes)),
            })
            version = len(entry.versions)
            self.entries[key] = entry
            return entry, version, True

    def activate(self, name, scope, version):
        with self.lock:
            entry = self.require(name, scope)
            if not is_int(version) or version < 1 or version > len(entry.versions):
                raise conflict(
                    "version does not exist for this config",
                    name=name, scope=scope, version=version,
                )
            entry.active = version
            return entry, version

    def rollback(self, name, scope, to_version):
        with self.lock:
            entry = self.require(name, scope)
            if to_version < 1 or to_version > len(entry.versions):
                raise conflict(
                    "version does not exist for this config",
                    name=name, scope=scope, to_version=to_version,
                )
            if to_version > entry.active:
                raise conflict(
                    "can only roll back to an earlier or the currently active version",
                    name=name, scope=scope, to_version=to_version,
                    active_version=entry.active,
                )
            entry.active = to_version
            return entry, to_version

    # ---- resolution ----

    def resolve(self, name, scope, version=None, override=None):
        """Resolve (name, scope, version). Returns (version_used, config, graph).

        `override` (dict with config/includes) resolves an ad-hoc root
        without requiring it to be stored (dry run).
        """
        with self.lock:
            graph = []
            seen_in_graph = set()
            memo = {}

            def lookup(n, s, v, ref_path):
                entry = self.get(n, s)
                if entry is None or not entry.versions:
                    raise not_found(
                        "referenced config not found",
                        name=n, scope=s, path=ref_path,
                    )
                if v is None:
                    v = entry.active
                    if v is None:
                        raise not_found(
                            "referenced config has no active version",
                            name=n, scope=s, path=ref_path,
                        )
                if v < 1 or v > len(entry.versions):
                    raise not_found(
                        "referenced config version not found",
                        name=n, scope=s, version=v, path=ref_path,
                    )
                return v, entry.versions[v - 1]

            def walk(n, s, v, data, stack, ref_path):
                ident = (n, scope_key(s), v)
                if ident in stack:
                    cycle = [
                        {"name": x[0], "scope": json.loads(x[1]), "version": x[2]}
                        for x in stack[stack.index(ident):]
                    ] + [{"name": n, "scope": s, "version": v}]
                    raise APIError(
                        409, "cycle_detected", "include cycle detected",
                        {"cycle": cycle},
                    )
                if len(stack) + 1 > MAX_INCLUDE_DEPTH:
                    raise unprocessable(
                        "maximum include depth exceeded",
                        reason="max_depth", max_depth=MAX_INCLUDE_DEPTH,
                    )
                if ident in memo and v is not None:
                    result = memo[ident]
                    # still record provenance of everything merged
                    for g in result[1]:
                        gk = (g["name"], scope_key(g["scope"]), g["version_used"])
                        if gk not in seen_in_graph:
                            seen_in_graph.add(gk)
                            graph.append(g)
                    return result[0]

                stack.append(ident)
                local_graph = []
                acc = {}
                for i, ref in enumerate(data["includes"]):
                    rn = ref["name"]
                    rs = ref.get("scope") or {}
                    rv, rdata = lookup(rn, rs, ref.get("version"), ref_path + [i])
                    sub_graph_start = len(graph)
                    resolved = walk(rn, rs, rv, rdata, stack, ref_path + [i])
                    local_graph.extend(graph[sub_graph_start:])
                    acc = deep_merge(acc, resolved, [])
                acc = deep_merge(acc, data["config"], [])
                stack.pop()

                node = {"name": n, "scope": s, "version_used": v}
                gk = (n, scope_key(s), v)
                if gk not in seen_in_graph:
                    seen_in_graph.add(gk)
                    graph.append(node)
                    local_graph.append(node)
                if v is not None:
                    memo[ident] = (acc, _collect_subgraph(acc, local_graph))
                return acc

            if override is not None:
                data = override
                v_used = version
                if version is not None:
                    # validate the requested version if the config exists
                    entry = self.get(name, scope)
                    if entry is not None and entry.versions:
                        v_used, data = lookup(name, scope, version, [])
            else:
                v_used, data = lookup(name, scope, version, [])
            resolved = walk(name, scope, v_used, data, [], [])
            return v_used, resolved, graph


def _collect_subgraph(_acc, local_graph):
    return list(local_graph)


def deep_merge(left, right, path):
    """Merge `right` on top of `left` (both dicts). Returns a new dict."""
    out = dict(left)
    for k, rv in right.items():
        if k in out:
            lv = out[k]
            l_obj = isinstance(lv, dict)
            r_obj = isinstance(rv, dict)
            if l_obj and r_obj:
                out[k] = deep_merge(lv, rv, path + [k])
                continue
            if l_obj != r_obj:
                p = json_pointer(path + [k])
                raise unprocessable(
                    "incompatible types while merging at %s" % (p or "/"),
                    path=p,
                    left_type=_json_type(lv),
                    right_type=_json_type(rv),
                )
        out[k] = _copy(rv)
    return out


def _overlay(left, right):
    """Lenient deep merge used for inherits_active: right wins, objects merge."""
    out = _copy(left)
    for k, rv in right.items():
        lv = out.get(k)
        if isinstance(lv, dict) and isinstance(rv, dict):
            out[k] = _overlay(lv, rv)
        else:
            out[k] = _copy(rv)
    return out


def _copy(v):
    if isinstance(v, dict):
        return {k: _copy(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_copy(x) for x in v]
    return v


def _json_type(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    return "object"


STORE = Store()


# --------------------------------------------------------------------------
# Raw ingestion (JSON / YAML 1.2 JSON subset / TOML 1.0)
# --------------------------------------------------------------------------

MAX_RAW_BYTES = 1024 * 1024
MAX_SCHEMA_VERSIONS = 1000
CONFIG_FORMATS = ("json", "yaml", "toml")
SCHEMA_FORMATS = ("json", "yaml")


def unsupported_format(fmt, allowed):
    return APIError(415, "unsupported_format", "unsupported raw_format",
                    {"raw_format": fmt, "supported": list(allowed)})


def too_large(field):
    return APIError(413, "too_large", "%s exceeds 1 MiB" % field,
                    {"field": field, "max_bytes": MAX_RAW_BYTES})


def _check_json_native(value, path):
    """Ensure a parsed value only contains JSON-representable types."""
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            raise unprocessable("non-finite number is not representable in JSON",
                                reason="non_json_type", path=json_pointer(path))
        return value
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if not isinstance(k, str):
                raise unprocessable("mapping keys must be strings",
                                    reason="non_json_type", path=json_pointer(path))
            out[k] = _check_json_native(v, path + [k])
        return out
    if isinstance(value, list):
        return [_check_json_native(v, path + [i]) for i, v in enumerate(value)]
    raise unprocessable(
        "value of type %s is not representable in JSON" % type(value).__name__,
        reason="non_json_type", path=json_pointer(path),
    )


def _parse_raw_json(text):
    try:
        return json.loads(text, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        raise unprocessable("raw content is not valid JSON",
                            reason="parse_error", error=str(exc))


def _parse_raw_toml(text):
    try:
        import tomllib as _toml  # Python 3.11+
    except ImportError:  # pragma: no cover
        import tomli as _toml
    try:
        value = _toml.loads(text)
    except (_toml.TOMLDecodeError, ValueError, RecursionError) as exc:
        raise unprocessable("raw content is not valid TOML",
                            reason="parse_error", error=str(exc))
    return _check_json_native(value, [])


# ---- YAML ----

_yaml_loader_cls = None


def _yaml_loader():
    global _yaml_loader_cls
    if _yaml_loader_cls is not None:
        return _yaml_loader_cls
    import re
    import yaml
    from yaml.reader import Reader
    from yaml.scanner import Scanner
    from yaml.parser import Parser
    from yaml.composer import Composer
    from yaml.resolver import BaseResolver

    class Yaml12Resolver(BaseResolver):
        yaml_implicit_resolvers = {}

    # YAML 1.2 core schema
    Yaml12Resolver.add_implicit_resolver(
        "tag:yaml.org,2002:null",
        re.compile(r"^(?:~|null|Null|NULL|)$"),
        ["~", "n", "N", ""])
    Yaml12Resolver.add_implicit_resolver(
        "tag:yaml.org,2002:bool",
        re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
        list("tTfF"))
    Yaml12Resolver.add_implicit_resolver(
        "tag:yaml.org,2002:int",
        re.compile(r"^(?:[-+]?[0-9]+|0o[0-7]+|0x[0-9a-fA-F]+)$"),
        list("-+0123456789"))
    Yaml12Resolver.add_implicit_resolver(
        "tag:yaml.org,2002:float",
        re.compile(r"^(?:[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?"
                   r"|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$"),
        list("-+.0123456789"))

    class Yaml12Loader(Reader, Scanner, Parser, Composer, Yaml12Resolver):
        def __init__(self, stream):
            Reader.__init__(self, stream)
            Scanner.__init__(self)
            Parser.__init__(self)
            Composer.__init__(self)
            Yaml12Resolver.__init__(self)

    _yaml_loader_cls = (yaml, Yaml12Loader)
    return _yaml_loader_cls


_YAML_ALLOWED_TAGS = {
    "tag:yaml.org,2002:str", "tag:yaml.org,2002:int", "tag:yaml.org,2002:float",
    "tag:yaml.org,2002:bool", "tag:yaml.org,2002:null",
    "tag:yaml.org,2002:map", "tag:yaml.org,2002:seq",
}


def _yaml_not_allowed(message, **details):
    details["reason"] = "yaml_feature_not_allowed"
    return unprocessable(message, **details)


def _yaml_scalar(node, path):
    import re
    tag, val = node.tag, node.value
    p = json_pointer(path)
    if tag == "tag:yaml.org,2002:str":
        return val
    if tag == "tag:yaml.org,2002:null":
        if not re.match(r"^(?:~|null|Null|NULL|)$", val):
            raise unprocessable("invalid null scalar", reason="parse_error", path=p)
        return None
    if tag == "tag:yaml.org,2002:bool":
        if val in ("true", "True", "TRUE"):
            return True
        if val in ("false", "False", "FALSE"):
            return False
        raise unprocessable("invalid boolean scalar", reason="parse_error", path=p)
    if tag == "tag:yaml.org,2002:int":
        try:
            if val.startswith("0o"):
                return int(val[2:], 8)
            if val.startswith("0x"):
                return int(val[2:], 16)
            if re.match(r"^[-+]?[0-9]+$", val):
                return int(val, 10)
        except ValueError:
            pass
        raise unprocessable("invalid integer scalar", reason="parse_error", path=p)
    if tag == "tag:yaml.org,2002:float":
        low = val.lower()
        if low in (".inf", "+.inf", "-.inf", ".nan"):
            raise unprocessable("non-finite number is not representable in JSON",
                                reason="non_json_type", path=p)
        try:
            if re.match(r"^[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?$", val):
                f = float(val)
                if math.isinf(f):
                    raise ValueError
                return f
        except ValueError:
            pass
        raise unprocessable("invalid float scalar", reason="parse_error", path=p)
    raise _yaml_not_allowed("custom YAML tags are not allowed", tag=tag, path=p)


def _yaml_node_to_value(node, path, yaml):
    if node.tag not in _YAML_ALLOWED_TAGS:
        raise _yaml_not_allowed("custom YAML tags are not allowed",
                                tag=node.tag, path=json_pointer(path))
    if isinstance(node, yaml.ScalarNode):
        return _yaml_scalar(node, path)
    if isinstance(node, yaml.SequenceNode):
        return [_yaml_node_to_value(n, path + [i], yaml)
                for i, n in enumerate(node.value)]
    if isinstance(node, yaml.MappingNode):
        out = {}
        for knode, vnode in node.value:
            if not isinstance(knode, yaml.ScalarNode):
                raise _yaml_not_allowed("mapping keys must be strings",
                                        path=json_pointer(path))
            if knode.value == "<<" and knode.style is None:
                raise _yaml_not_allowed("YAML merge keys are not allowed",
                                        path=json_pointer(path))
            if knode.tag != "tag:yaml.org,2002:str":
                raise _yaml_not_allowed("mapping keys must be strings",
                                        key=knode.value, path=json_pointer(path))
            key = knode.value
            if key in out:
                raise unprocessable("duplicate mapping key", reason="duplicate_key",
                                    key=key, path=json_pointer(path))
            out[key] = _yaml_node_to_value(vnode, path + [key], yaml)
        return out
    raise _yaml_not_allowed("unsupported YAML node", path=json_pointer(path))


def _parse_raw_yaml(text):
    yaml, Loader = _yaml_loader()
    try:
        # Event pass: reject anchors, aliases and non-core explicit tags.
        for ev in yaml.parse(text, Loader=Loader):
            if isinstance(ev, yaml.AliasEvent):
                raise _yaml_not_allowed("YAML aliases are not allowed")
            if isinstance(ev, (yaml.ScalarEvent, yaml.SequenceStartEvent,
                               yaml.MappingStartEvent)):
                if ev.anchor is not None:
                    raise _yaml_not_allowed("YAML anchors are not allowed")
                tag = ev.tag
                if tag is not None and tag != "!" and tag not in _YAML_ALLOWED_TAGS:
                    raise _yaml_not_allowed("custom YAML tags are not allowed", tag=tag)
        loader = Loader(text)
        try:
            if not loader.check_node():
                node = None
            else:
                node = loader.get_node()
                if loader.check_node():
                    raise unprocessable("multiple YAML documents are not allowed",
                                        reason="multiple_documents")
        finally:
            loader.dispose()
    except yaml.YAMLError as exc:
        raise unprocessable("raw content is not valid YAML",
                            reason="parse_error", error=str(exc))
    except RecursionError:
        raise unprocessable("raw content is nested too deeply", reason="parse_error")
    if node is None:
        return None
    return _yaml_node_to_value(node, [], yaml)


def parse_raw(raw, fmt, field, allowed):
    """Parse a raw string into a canonical JSON value."""
    if not isinstance(fmt, str):
        if fmt is None:
            raise invalid("raw_format is required", field="raw_format")
        raise unsupported_format(fmt, allowed)
    fmt_l = fmt.strip().lower()
    if fmt_l == "yml":
        fmt_l = "yaml"
    if fmt_l not in allowed:
        raise unsupported_format(fmt, allowed)
    if not isinstance(raw, str):
        raise invalid("%s must be a string" % field, field=field)
    if len(raw.encode("utf-8", "surrogatepass")) > MAX_RAW_BYTES:
        raise too_large(field)
    if raw.startswith("﻿"):
        raw = raw[1:]
    if fmt_l == "json":
        value = _parse_raw_json(raw)
    elif fmt_l == "yaml":
        value = _parse_raw_yaml(raw)
    else:
        value = _parse_raw_toml(raw)
    return json.loads(canonical_json(value))


# --------------------------------------------------------------------------
# Schemas
# --------------------------------------------------------------------------

DRAFT_2020_12 = "https://json-schema.org/draft/2020-12/schema"
_NON_SCHEMA_KEYS = ("const", "enum", "default", "examples")


def schema_invalid(message, **details):
    return APIError(422, "schema_invalid", message, details)


def _collect_ids_and_refs(node, ids, refs, path):
    if isinstance(node, dict):
        if isinstance(node.get("$id"), str):
            ids.add(node["$id"].rstrip("#"))
        for k in ("$anchor", "$dynamicAnchor"):
            if isinstance(node.get(k), str):
                ids.add("#" + node[k])
        for k in ("$ref", "$dynamicRef"):
            if k in node:
                refs.append((node[k], path + [k]))
        for k, v in node.items():
            if k in _NON_SCHEMA_KEYS:
                continue
            _collect_ids_and_refs(v, ids, refs, path + [k])
    elif isinstance(node, list):
        for i, v in enumerate(node):
            _collect_ids_and_refs(v, ids, refs, path + [i])


def _resolve_pointer(doc, pointer):
    if pointer == "":
        return True
    if not pointer.startswith("/"):
        return False
    cur = doc
    for raw in pointer[1:].split("/"):
        tok = unquote(raw).replace("~1", "/").replace("~0", "~")
        if isinstance(cur, dict) and tok in cur:
            cur = cur[tok]
        elif isinstance(cur, list) and tok.isdigit() and int(tok) < len(cur):
            cur = cur[int(tok)]
        else:
            return False
    return True


def check_schema(schema):
    from jsonschema import Draft202012Validator
    from jsonschema.exceptions import SchemaError
    if not isinstance(schema, (dict, bool)):
        raise schema_invalid("schema must be a JSON object or boolean",
                             reason="not_an_object")
    if isinstance(schema, dict) and "$schema" in schema:
        dialect = schema["$schema"]
        if not isinstance(dialect, str) or dialect.rstrip("#") != DRAFT_2020_12:
            raise schema_invalid("only JSON Schema Draft 2020-12 is supported",
                                 reason="unsupported_dialect", dialect=dialect)
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise schema_invalid(
            "schema is not a valid JSON Schema 2020-12 document",
            reason="invalid_schema",
            path=json_pointer(list(exc.absolute_path)),
            rule=exc.validator,
            error=exc.message,
        )
    except RecursionError:
        raise schema_invalid("schema is nested too deeply", reason="invalid_schema")
    ids, refs = set(), []
    _collect_ids_and_refs(schema, ids, refs, [])
    root_id = schema.get("$id") if isinstance(schema, dict) else None
    root_id = root_id.rstrip("#") if isinstance(root_id, str) else None
    for ref, rpath in refs:
        if not isinstance(ref, str):
            continue  # already rejected by the metaschema
        if ref.startswith("#"):
            frag = ref[1:]
            if frag.startswith("/") or frag == "":
                ok = _resolve_pointer(schema, frag)
            else:
                ok = ("#" + frag) in ids
            if not ok:
                raise schema_invalid("unresolvable $ref", reason="unresolvable_ref",
                                     ref=ref, path=json_pointer(rpath))
            continue
        base = ref.split("#", 1)[0]
        if base in ids or (root_id is not None and base == root_id):
            continue
        raise schema_invalid("external $ref is not allowed",
                             reason="external_ref_not_allowed",
                             ref=ref, path=json_pointer(rpath))
    # Make sure all references can actually be resolved locally.
    try:
        list(Draft202012Validator(schema).iter_errors({}))
    except RecursionError:
        pass
    except Exception as exc:
        name = type(exc).__name__
        if "Unresolvable" in name or "Unretrievable" in name or "RefResolution" in name:
            raise schema_invalid("unresolvable $ref", reason="unresolvable_ref",
                                 error=str(exc))
        raise schema_invalid("schema cannot be compiled", reason="invalid_schema",
                             error=str(exc))


def _instance_type(v):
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


_RULE_PRIORITY = {"type": 0, "required": 1, "enum": 2, "const": 3, "pattern": 4}


def validate_instance(schema, instance):
    """Return None if valid, else the details dict of the first failure."""
    from jsonschema import Draft202012Validator
    validator = Draft202012Validator(schema)
    best = None
    best_key = None
    try:
        for err in validator.iter_errors(instance):
            path = json_pointer(list(err.absolute_path))
            rule = err.validator
            key = (path, _RULE_PRIORITY.get(rule, 100), rule,
                   json_pointer(list(err.absolute_schema_path)))
            if best_key is None or key < best_key:
                best, best_key = err, key
    except RecursionError:
        return {"path": "", "rule": "recursion", "reason": "schema recursion too deep"}
    if best is None:
        return None
    err = best
    path, rule = best_key[0], best_key[2]
    details = {"path": path, "rule": rule}
    inst = err.instance
    if rule == "type":
        details["expected"] = err.validator_value
        details["actual"] = _instance_type(inst)
    elif rule == "required":
        missing = None
        if isinstance(inst, dict) and isinstance(err.validator_value, list):
            for r in err.validator_value:
                if r not in inst:
                    missing = r
                    break
        details["expected"] = err.validator_value
        details["missing"] = missing
    elif rule in ("additionalProperties", "unevaluatedProperties"):
        if isinstance(inst, dict):
            details["actual"] = _instance_type(inst)
        details["expected"] = err.validator_value
    else:
        details["expected"] = err.validator_value
        details["actual"] = inst if not isinstance(inst, (dict, list)) \
            else _instance_type(inst)
    details["reason"] = err.message
    return details


def validation_failed(details):
    return APIError(422, "validation_failed", "Config does not conform to schema",
                    details)


class SchemaRegistry(object):
    def __init__(self):
        self.lock = threading.RLock()
        self.schemas = {}   # name -> [schema, ...]
        self.bindings = {}  # (config name, scope_key) -> {"name":..., "version":...}

    def create(self, name, schema):
        check_schema(schema)
        with self.lock:
            versions = self.schemas.setdefault(name, [])
            if len(versions) >= MAX_SCHEMA_VERSIONS:
                raise conflict("maximum number of schema versions reached",
                               name=name, max_versions=MAX_SCHEMA_VERSIONS)
            versions.append(json.loads(json.dumps(schema)))
            return len(versions)

    def versions(self, name):
        with self.lock:
            if not self.schemas.get(name):
                raise not_found("schema not found", name=name)
            return list(range(1, len(self.schemas[name]) + 1))

    def get(self, name, version):
        with self.lock:
            versions = self.schemas.get(name)
            if not versions:
                raise not_found("schema not found", name=name)
            if not is_int(version) or version < 1 or version > len(versions):
                raise not_found("schema version not found", name=name, version=version)
            return versions[version - 1]

    def lookup_ref(self, ref):
        """Return schema for a validated schema_ref; 404 / 409 when missing."""
        with self.lock:
            versions = self.schemas.get(ref["name"])
            if not versions:
                raise not_found("schema not found", name=ref["name"])
            v = ref["version"]
            if v < 1 or v > len(versions):
                raise conflict("schema version does not exist",
                               name=ref["name"], version=v)
            return versions[v - 1]

    def bind(self, name, scope, ref):
        with self.lock:
            self.lookup_ref(ref)
            self.bindings[(name, scope_key(scope))] = dict(ref)

    def binding(self, name, scope):
        with self.lock:
            b = self.bindings.get((name, scope_key(scope)))
            return dict(b) if b else None

    def effective(self, name, scope, ref):
        """Return (schema_ref, schema) or (None, None)."""
        with self.lock:
            if ref is None:
                ref = self.binding(name, scope)
                if ref is None:
                    return None, None
            return dict(ref), self.lookup_ref(ref)


SCHEMAS = SchemaRegistry()


def validate_schema_ref(ref, field="schema_ref", required=False):
    if ref is None:
        if required:
            raise invalid("%s is required" % field, field=field)
        return None
    if not isinstance(ref, dict):
        raise invalid("%s must be an object" % field, field=field)
    name = ref.get("name")
    if not isinstance(name, str) or name == "":
        raise invalid("%s.name must be a non-empty string" % field,
                      field=field + ".name")
    version = ref.get("version")
    if not is_int(version):
        raise invalid("%s.version must be an integer" % field,
                      field=field + ".version")
    return {"name": name, "version": version}


def extract_config(body, required=True):
    """Resolve structured `config` or raw `raw_config` into a JSON object.

    Returns (has_config, config). Raises on conflicts / parse errors.
    """
    has_raw = body.get("raw_config") is not None
    has_config = body.get("config") is not None
    if has_raw and has_config:
        raise invalid("specify only one of config or raw_config", field="config")
    if has_raw:
        value = parse_raw(body["raw_config"], body.get("raw_format"),
                          "raw_config", CONFIG_FORMATS)
        if not isinstance(value, dict):
            raise unprocessable("config must be a JSON object",
                                reason="not_an_object", field="raw_config",
                                actual=_json_type(value))
        return True, value
    if has_config:
        if not isinstance(body["config"], dict):
            raise invalid("config must be a JSON object", field="config")
        return True, json.loads(canonical_json(body["config"]))
    return False, None


# --------------------------------------------------------------------------
# Change-management workflow
# --------------------------------------------------------------------------

MAX_PROPOSALS_PER_IDENTITY = 1000
MAX_REVIEWS_PER_PROPOSAL = 1000
MAX_TITLE_BYTES = 200
MAX_DESCRIPTION_BYTES = 8 * 1024
MAX_LABELS = 32
MAX_LABEL_BYTES = 32
MAX_ACTOR_BYTES = 128
PROPOSAL_STATUSES = ("open", "approved", "rejected", "merged", "withdrawn",
                     "superseded")
CLOSED_STATUSES = ("merged", "withdrawn", "superseded")
DEFAULT_POLICY = {"required_approvals": 2, "allow_author_approval": False,
                  "allowed_reviewers": None}


def approval_required(message, **details):
    return APIError(409, "approval_required", message, details)


def stale_base(message, **details):
    return APIError(409, "stale_base", message, details)


def not_mergeable(message, **details):
    return APIError(409, "not_mergeable", message, details)


def policy_violation(message, **details):
    return APIError(422, "policy_violation", message, details)


def _utf8_len(s):
    return len(s.encode("utf-8", "surrogatepass"))


def validate_actor(value, field):
    if not isinstance(value, str) or value == "":
        raise invalid("%s must be a non-empty string" % field, field=field)
    if _utf8_len(value) > MAX_ACTOR_BYTES:
        raise invalid("%s exceeds %d bytes" % (field, MAX_ACTOR_BYTES),
                      field=field, max_bytes=MAX_ACTOR_BYTES)
    return value


def _optional_text(body, field, max_bytes):
    value = body.get(field)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise invalid("%s must be a string" % field, field=field)
    if _utf8_len(value) > max_bytes:
        raise invalid("%s exceeds %d bytes" % (field, max_bytes),
                      field=field, max_bytes=max_bytes)
    return value


def _validate_labels(labels):
    import re
    if labels is None:
        return []
    if not isinstance(labels, list):
        raise invalid("labels must be a list of strings", field="labels")
    if len(labels) > MAX_LABELS:
        raise invalid("too many labels", field="labels", max_items=MAX_LABELS)
    for i, label in enumerate(labels):
        field = "labels[%d]" % i
        if not isinstance(label, str):
            raise invalid("label must be a string", field=field)
        if _utf8_len(label) > MAX_LABEL_BYTES:
            raise invalid("label exceeds %d bytes" % MAX_LABEL_BYTES, field=field)
        if not re.match(r"^[a-z0-9._-]+\Z", label):
            raise invalid("label must match [a-z0-9._-]+", field=field, label=label)
    return sorted(labels)


# ---- diffs ----

def _canon_eq(a, b):
    return canonical_json(a) == canonical_json(b)


def _diff_values(old, new, path, ops):
    if isinstance(old, dict) and isinstance(new, dict):
        for k in old:
            if k not in new:
                ops.append({"op": "remove", "path": json_pointer(path + [k])})
        for k, nv in new.items():
            if k not in old:
                ops.append({"op": "add", "path": json_pointer(path + [k]),
                            "value": _copy(nv)})
            else:
                _diff_values(old[k], nv, path + [k], ops)
        return
    if not _canon_eq(old, new):
        ops.append({"op": "replace", "path": json_pointer(path),
                    "value": _copy(new), "_old": _copy(old)})


_OP_ORDER = {"remove": 0, "replace": 1, "add": 2}


def json_patch(old, new):
    ops = []
    _diff_values(old, new, [], ops)
    ops.sort(key=lambda o: (o["path"], _OP_ORDER[o["op"]]))
    return ops


def _norm_ref(ref):
    return {"name": ref["name"], "scope": dict(ref.get("scope") or {}),
            "version": ref.get("version")}


def includes_diff(old, new):
    old = [_norm_ref(r) for r in old]
    new = [_norm_ref(r) for r in new]
    ident = lambda r: (r["name"], scope_key(r["scope"]))
    a = [ident(r) for r in old]
    b = [ident(r) for r in new]
    n, m = len(a), len(b)
    # LCS on include identity
    lcs = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            if a[i] == b[j]:
                lcs[i][j] = lcs[i + 1][j + 1] + 1
            else:
                lcs[i][j] = max(lcs[i + 1][j], lcs[i][j + 1])
    changes = []
    i = j = 0
    while i < n or j < m:
        if i < n and j < m and a[i] == b[j]:
            if old[i]["version"] != new[j]["version"]:
                changes.append({"op": "update", "index": j,
                                "from_version": old[i]["version"],
                                "to_version": new[j]["version"],
                                "_ref": new[j]})
            i += 1
            j += 1
        elif j < m and (i >= n or lcs[i][j + 1] >= lcs[i + 1][j]):
            changes.append({"op": "add", "index": j, "ref": new[j]})
            j += 1
        else:
            changes.append({"op": "remove", "index": i, "ref": old[i]})
            i += 1
    order = {"remove": 0, "update": 1, "add": 2}
    changes.sort(key=lambda c: (c["index"], order[c["op"]]))
    return changes


def _cj(v):
    return canonical_json(v)


def human_diff(raw_patch, inc_changes):
    deletes, replaces, sets, incs = [], [], [], []
    for op in raw_patch:
        if op["op"] == "remove":
            deletes.append((op["path"], "DELETE %s" % op["path"]))
        elif op["op"] == "replace":
            replaces.append((op["path"], "REPLACE %s: %s -> %s" % (
                op["path"], _cj(op["_old"]), _cj(op["value"]))))
        else:
            sets.append((op["path"], "SET %s: %s" % (op["path"], _cj(op["value"]))))
    for c in inc_changes:
        if c["op"] == "update":
            r = c["_ref"]
            line = "INCLUDE_UPDATE [%d] %s@%s: %s -> %s" % (
                c["index"], r["name"], _cj(r["scope"]),
                _cj(c["from_version"]), _cj(c["to_version"]))
        else:
            r = c["ref"]
            line = "INCLUDE_%s [%d] %s@%s v=%s" % (
                "ADD" if c["op"] == "add" else "REMOVE", c["index"],
                r["name"], _cj(r["scope"]), _cj(r["version"]))
        incs.append(line)
    out = []
    for group in (deletes, replaces, sets):
        out.extend(line for _, line in sorted(group))
    out.extend(incs)  # already sorted by index
    return out


def _strip_private(ops):
    return [{k: v for k, v in o.items() if not k.startswith("_")} for o in ops]


def compute_diffs(base_data, base_resolved, draft_data, draft_resolved):
    raw = json_patch(base_data["config"], draft_data["config"])
    resolved = json_patch(base_resolved, draft_resolved)
    inc = includes_diff(base_data["includes"], draft_data["includes"])
    return {
        "raw_json_patch": _strip_private(raw),
        "resolved_json_patch": _strip_private(resolved),
        "includes_changes": _strip_private(inc),
        "human": human_diff(raw, inc),
    }


def _norm_base(v):
    # base_version 0 is accepted as an alias for "no active version"
    return None if v == 0 else v


# ---- workflow store ----

class Workflow(object):
    def __init__(self, store):
        self.store = store
        self.policies = {}     # (name, scope_key) -> policy dict
        self.proposals = {}    # id -> proposal dict
        self.by_identity = {}  # (name, scope_key) -> [ids]
        self.next_id = 1

    def policy(self, name, scope):
        p = self.policies.get((name, scope_key(scope)))
        return dict(p) if p else dict(DEFAULT_POLICY)

    def set_policy(self, name, scope, body):
        with self.store.lock:
            current = self.policy(name, scope)
            if "required_approvals" in body:
                ra = body["required_approvals"]
                if not is_int(ra) or ra < 1 or ra > 10:
                    raise policy_violation(
                        "required_approvals must be an integer in [1, 10]",
                        field="required_approvals", value=ra)
                current["required_approvals"] = ra
            if "allow_author_approval" in body:
                aa = body["allow_author_approval"]
                if aa is None:
                    aa = False
                if not isinstance(aa, bool):
                    raise invalid("allow_author_approval must be a boolean",
                                  field="allow_author_approval")
                current["allow_author_approval"] = aa
            if "allowed_reviewers" in body:
                ar = body["allowed_reviewers"]
                if ar is not None:
                    if not isinstance(ar, list):
                        raise invalid("allowed_reviewers must be a list or null",
                                      field="allowed_reviewers")
                    for i, a in enumerate(ar):
                        validate_actor(a, "allowed_reviewers[%d]" % i)
                    ar = sorted(set(ar))
                current["allowed_reviewers"] = ar
            self.policies[(name, scope_key(scope))] = current
            return dict(current)

    # -- helpers --

    def _get(self, pid):
        prop = self.proposals.get(pid)
        if prop is None:
            raise not_found("proposal not found", proposal_id=pid)
        return prop

    @staticmethod
    def snapshot(prop):
        return {k: v for k, v in prop.items() if not k.startswith("_")}

    @classmethod
    def doc(cls, prop):
        """Single-proposal response: the proposal document itself."""
        return json.loads(canonical_json(cls.snapshot(prop)))

    @staticmethod
    def _recompute(prop):
        reviews = prop["_reviews"]
        approvals = sorted(a for a, r in reviews.items() if r["decision"] == "approve")
        rejections = sorted(a for a, r in reviews.items() if r["decision"] == "reject")
        prop["tally"] = {
            "approvals": len(approvals),
            "rejections": len(rejections),
            "by_actor": [
                {"actor": a, "decision": reviews[a]["decision"],
                 "message": reviews[a]["message"]}
                for a in sorted(reviews)
            ],
        }
        if prop["status"] in CLOSED_STATUSES:
            return
        if rejections:
            prop["status"] = "rejected"
        elif len(approvals) >= prop["quorum"]["required_approvals"]:
            prop["status"] = "approved"
        else:
            prop["status"] = "open"

    def _resolve_version(self, name, scope, version, error_fn=None):
        try:
            _, resolved, _ = self.store.resolve(name, scope, version, None)
        except APIError as exc:
            if error_fn is None:
                raise
            raise error_fn(exc)
        return json.loads(canonical_json(resolved))

    # -- operations --

    def propose(self, name, version, body):
        scope = validate_scope(body.get("scope"))
        author = validate_actor(body.get("author"), "author")
        title = _optional_text(body, "title", MAX_TITLE_BYTES)
        description = _optional_text(body, "description", MAX_DESCRIPTION_BYTES)
        labels = _validate_labels(body.get("labels"))
        has_base = "base_version" in body
        base_version = body.get("base_version")
        if base_version is not None and not is_int(base_version):
            raise invalid("base_version must be an integer or null",
                          field="base_version")
        schema_ref = validate_schema_ref(body.get("schema_ref"))
        with self.store.lock:
            entry = self.store.require(name, scope)
            if version < 1 or version > len(entry.versions):
                raise conflict("version does not exist for this config",
                               name=name, scope=scope, version=version)
            if entry.active == version:
                raise conflict("version is not a draft",
                               name=name, scope=scope, version=version,
                               status=version_status(entry, version))
            if not has_base:
                base_version = entry.active
            if _norm_base(base_version) != entry.active:
                raise stale_base("base_version does not match the active version",
                                 base_version=base_version,
                                 active_version=entry.active)
            key = (name, scope_key(scope))
            ids = self.by_identity.setdefault(key, [])
            if len(ids) >= MAX_PROPOSALS_PER_IDENTITY:
                raise conflict("maximum number of proposals reached",
                               name=name, scope=scope,
                               max_proposals=MAX_PROPOSALS_PER_IDENTITY)
            draft_data = entry.versions[version - 1]
            draft_resolved = self._resolve_version(name, scope, version)
            ref, schema = SCHEMAS.effective(name, scope, schema_ref)
            if schema is not None:
                for inst in (draft_data["config"], draft_resolved):
                    failure = validate_instance(schema, json.loads(canonical_json(inst)))
                    if failure is not None:
                        raise validation_failed(failure)
            if entry.active is None:
                base_data = {"config": {}, "includes": []}
                base_resolved = {}
            else:
                base_data = entry.versions[base_version - 1]
                base_resolved = self._resolve_version(name, scope, base_version)
            diffs = compute_diffs(base_data, base_resolved, draft_data, draft_resolved)

            # supersede earlier non-closed proposals for the same draft
            for oid in ids:
                other = self.proposals[oid]
                if (other["draft_version"] == version
                        and other["status"] not in CLOSED_STATUSES):
                    other["status"] = "superseded"

            pid = self.next_id
            self.next_id += 1
            prop = {
                "proposal_id": pid,
                "name": name,
                "scope": dict(scope),
                "draft_version": version,
                "base_version": base_version,
                "author": author,
                "title": title,
                "description": description,
                "labels": labels,
                "status": "open",
                "quorum": self.policy(name, scope),
                "diffs": diffs,
                "_reviews": {},
                "_schema_ref": schema_ref,
                "_draft_fp": canonical_json(draft_data),
            }
            self._recompute(prop)
            self.proposals[pid] = prop
            ids.append(pid)
            return self.doc(prop)

    def list(self, name, scope, status):
        with self.store.lock:
            ids = self.by_identity.get((name, scope_key(scope)), [])
            out = []
            for pid in sorted(ids):
                prop = self.proposals[pid]
                if status == "any" or prop["status"] == status:
                    out.append(self.snapshot(prop))
            return out

    def get(self, pid):
        with self.store.lock:
            return self.doc(self._get(pid))

    def review(self, pid, body):
        actor = validate_actor(body.get("actor"), "actor")
        decision = body.get("decision")
        if decision not in ("approve", "reject"):
            raise invalid("decision must be 'approve' or 'reject'", field="decision")
        message = body.get("message")
        if message is None:
            message = ""
        if not isinstance(message, str):
            raise invalid("message must be a string", field="message")
        with self.store.lock:
            prop = self._get(pid)
            if prop["status"] in CLOSED_STATUSES:
                return self.doc(prop)
            quorum = prop["quorum"]
            allowed = quorum["allowed_reviewers"]
            if allowed is not None and actor not in allowed:
                raise policy_violation("actor is not an allowed reviewer",
                                       actor=actor, proposal_id=pid)
            if (decision == "approve" and actor == prop["author"]
                    and not quorum["allow_author_approval"]):
                raise policy_violation("author may not approve their own proposal",
                                       actor=actor, proposal_id=pid)
            reviews = prop["_reviews"]
            if actor not in reviews and len(reviews) >= MAX_REVIEWS_PER_PROPOSAL:
                raise conflict("maximum number of reviews reached",
                               proposal_id=pid,
                               max_reviews=MAX_REVIEWS_PER_PROPOSAL)
            reviews[actor] = {"decision": decision, "message": message}
            self._recompute(prop)
            return self.doc(prop)

    def withdraw(self, pid, body):
        actor = validate_actor(body.get("actor"), "actor")
        reason = body.get("reason")
        if reason is not None and not isinstance(reason, str):
            raise invalid("reason must be a string", field="reason")
        with self.store.lock:
            prop = self._get(pid)
            if prop["status"] in CLOSED_STATUSES:
                return self.doc(prop)
            if actor != prop["author"]:
                raise policy_violation("only the author may withdraw a proposal",
                                       actor=actor, proposal_id=pid)
            prop["status"] = "withdrawn"
            prop["withdraw_reason"] = reason if reason is not None else ""
            return self.doc(prop)

    def merge(self, pid):
        with self.store.lock:
            prop = self._get(pid)
            if prop["status"] == "merged":
                return 200, prop["_merge_result"]
            if prop["status"] in CLOSED_STATUSES:
                return 200, self.doc(prop)
            if prop["status"] != "approved":
                raise approval_required("proposal is not approved",
                                        proposal_id=pid, status=prop["status"])
            name, scope = prop["name"], prop["scope"]
            entry = self.store.get(name, scope)
            active = entry.active if entry is not None else None
            if active != _norm_base(prop["base_version"]):
                raise stale_base("active version no longer matches base_version",
                                 proposal_id=pid,
                                 base_version=prop["base_version"],
                                 active_version=active)
            version = prop["draft_version"]
            if (entry is None or version > len(entry.versions)
                    or canonical_json(entry.versions[version - 1]) != prop["_draft_fp"]):
                raise not_mergeable("draft version is missing or changed",
                                    proposal_id=pid, version=version)

            def fail(exc):
                return not_mergeable("resolution failed: %s" % exc.message,
                                     proposal_id=pid, code=exc.code,
                                     **exc.details)
            resolved = self._resolve_version(name, scope, version, fail)
            try:
                ref, schema = SCHEMAS.effective(name, scope, prop["_schema_ref"])
            except APIError as exc:
                raise fail(exc)
            if schema is not None:
                failure = validate_instance(schema, resolved)
                if failure is not None:
                    details = dict(failure)
                    details["proposal_id"] = pid
                    raise not_mergeable("resolved config does not conform to schema",
                                        **details)
            entry.active = version
            prop["status"] = "merged"
            result = {
                "proposal_id": pid,
                "name": name,
                "scope": dict(scope),
                "activated_version": version,
                "previous_active": active,
                "status": "merged",
                "base_version": prop["base_version"],
                "draft_version": version,
            }
            prop["_merge_result"] = result
            for oid in self.by_identity.get((name, scope_key(scope)), []):
                other = self.proposals[oid]
                if oid != pid and other["status"] not in CLOSED_STATUSES:
                    other["status"] = "superseded"
            return 200, result


WORKFLOW = Workflow(STORE)


def _parse_proposal_id(seg):
    if not seg.isdigit():
        raise invalid("proposal_id must be a positive integer",
                      field="proposal_id", value=seg)
    return int(seg)


def handle_policy(name, body):
    scope = validate_scope(body.get("scope"))
    keys = ("required_approvals", "allow_author_approval", "allowed_reviewers")
    if any(k in body for k in keys):
        policy = WORKFLOW.set_policy(name, scope, body)
    else:
        with STORE.lock:
            policy = WORKFLOW.policy(name, scope)
    out = {"name": name, "scope": scope}
    out.update(policy)
    return 200, out


def handle_list_proposals(name, body):
    scope = validate_scope(body.get("scope"))
    status = body.get("status")
    if status is None:
        status = "any"
    if status != "any" and status not in PROPOSAL_STATUSES:
        raise invalid("invalid status filter", field="status", value=status)
    return 200, {"name": name, "scope": scope,
                 "proposals": WORKFLOW.list(name, scope, status)}


def route_proposals(rest, body_raw):
    if "/" in rest or ":" not in rest:
        raise not_found("route not found")
    seg, _, action = unquote(rest).rpartition(":")
    pid = _parse_proposal_id(seg)
    body = parse_json_body(body_raw)
    if action == "get":
        return 200, WORKFLOW.get(pid)
    if action == "review":
        return 200, WORKFLOW.review(pid, body)
    if action == "withdraw":
        return 200, WORKFLOW.withdraw(pid, body)
    if action == "merge":
        return WORKFLOW.merge(pid)
    raise not_found("route not found", action=action)


# --------------------------------------------------------------------------
# Handlers
# --------------------------------------------------------------------------

def handle_create(name, body):
    entry, version, created = STORE.create(name, body)
    return 201, {
        "name": entry.name,
        "scope": entry.scope,
        "version": version,
        "status": version_status(entry, version),
        "active": entry.active == version,
    }


def version_status(entry, version):
    return "active" if entry.active == version else "draft"


def handle_versions(name, body):
    scope = validate_scope(body.get("scope"))
    with STORE.lock:
        entry = STORE.require(name, scope)
        versions = [
            {"version": i + 1, "active": entry.active == i + 1,
             "status": version_status(entry, i + 1)}
            for i in range(len(entry.versions))
        ]
        return 200, {"name": name, "scope": entry.scope, "versions": versions}


def _raw_version(entry, version):
    data = entry.versions[version - 1]
    return {
        "name": entry.name,
        "scope": entry.scope,
        "version": version,
        "status": version_status(entry, version),
        "active": entry.active == version,
        "config": data["config"],
        "includes": data["includes"],
    }


def handle_get_version(name, version, body):
    scope = validate_scope(body.get("scope"))
    with STORE.lock:
        entry = STORE.require(name, scope)
        if version < 1 or version > len(entry.versions):
            raise not_found(
                "version not found", name=name, scope=scope, version=version
            )
        return 200, _raw_version(entry, version)


def handle_active(name, body):
    scope = validate_scope(body.get("scope"))
    with STORE.lock:
        entry = STORE.require(name, scope)
        if entry.active is None:
            raise not_found("config has no active version", name=name, scope=scope)
        return 200, _raw_version(entry, entry.active)


def _activation_proposal(name, scope, version, body):
    pid = body.get("proposal_id")
    if pid is None:
        raise approval_required("an approved proposal is required",
                                name=name, scope=scope, version=version)
    if isinstance(pid, str) and pid.isdigit():
        pid = int(pid)
    if not is_int(pid):
        raise invalid("proposal_id must be an integer", field="proposal_id")
    with STORE.lock:
        prop = WORKFLOW.proposals.get(pid)
        if (prop is None or prop["name"] != name
                or scope_key(prop["scope"]) != scope_key(scope)
                or (version is not None and prop["draft_version"] != version)):
            raise approval_required(
                "proposal does not reference this config version",
                name=name, scope=scope, version=version, proposal_id=pid)
        if prop["status"] == "merged":
            return 200, prop["_merge_result"]
        if prop["status"] != "approved":
            raise approval_required("proposal is not approved",
                                    proposal_id=pid, status=prop["status"])
        return WORKFLOW.merge(pid)


def handle_activate(name, version, body):
    scope = validate_scope(body.get("scope"))
    return _activation_proposal(name, scope, version, body)


def handle_rollback(name, body):
    scope = validate_scope(body.get("scope"))
    to_version = body.get("to_version")
    if to_version is not None and not is_int(to_version):
        raise invalid("to_version must be an integer", field="to_version")
    return _activation_proposal(name, scope, to_version, body)


def handle_resolve(name, body):
    scope = validate_scope(body.get("scope"))
    version = body.get("version")
    if version is not None and (not is_int(version)):
        raise invalid("version must be an integer", field="version")
    dry_run = body.get("dry_run", False)
    if dry_run is None:
        dry_run = False
    if not isinstance(dry_run, bool):
        raise invalid("dry_run must be a boolean", field="dry_run")
    schema_ref = validate_schema_ref(body.get("schema_ref"))

    override = None
    if dry_run:
        has_config, parsed_config = extract_config(body)
        has_includes = body.get("includes") is not None
        includes = validate_includes(body.get("includes"))
        with STORE.lock:
            entry = STORE.get(name, scope)
            exists = entry is not None and bool(entry.versions)
            if has_config or has_includes or not exists:
                base = None
                if exists:
                    idx = (version if version and 1 <= version <= len(entry.versions)
                           else entry.active)
                    if idx is not None:
                        base = entry.versions[idx - 1]
                override = {
                    "config": parsed_config if has_config
                    else (base["config"] if base else {}),
                    "includes": includes if has_includes
                    else (base["includes"] if base else []),
                }
                if has_config or has_includes:
                    version = None
            v_used, resolved, graph = STORE.resolve(name, scope, version, override)
    else:
        v_used, resolved, graph = STORE.resolve(name, scope, version, None)
    ref, schema = SCHEMAS.effective(name, scope, schema_ref)
    if schema is not None:
        failure = validate_instance(schema, json.loads(canonical_json(resolved)))
        if failure is not None:
            raise validation_failed(failure)
    out = {
        "name": name,
        "scope": scope,
        "version_used": v_used,
        "resolved_config": resolved,
        "resolution_graph": graph,
    }
    if ref is not None:
        out["validated_against"] = ref
    return 200, out


def handle_validate(name, body):
    scope = validate_scope(body.get("scope"))
    version = body.get("version")
    if version is not None and not is_int(version):
        raise invalid("version must be an integer", field="version")
    mode = body.get("mode")
    if mode is None:
        mode = "resolved"
    if mode not in ("stored", "resolved"):
        raise invalid("mode must be 'stored' or 'resolved'", field="mode")
    schema_ref = validate_schema_ref(body.get("schema_ref"))
    with STORE.lock:
        entry = STORE.require(name, scope)
        v_used = entry.active if version is None else version
        if v_used is None:
            raise not_found("config has no active version", name=name, scope=scope)
        if v_used < 1 or v_used > len(entry.versions):
            raise not_found("version not found", name=name, scope=scope,
                            version=v_used)
        if mode == "stored":
            instance = entry.versions[v_used - 1]["config"]
        else:
            v_used, instance, _ = STORE.resolve(name, scope, v_used, None)
    ref, schema = SCHEMAS.effective(name, scope, schema_ref)
    if schema is None:
        raise APIError(404, "schema_not_bound",
                       "no schema bound to this config and no schema_ref given",
                       {"name": name, "scope": scope})
    failure = validate_instance(schema, json.loads(canonical_json(instance)))
    if failure is not None:
        raise validation_failed(failure)
    return 200, {
        "name": name,
        "scope": scope,
        "version_used": v_used,
        "mode": mode,
        "valid": True,
        "validated_against": ref,
    }


def handle_bind(name, body):
    scope = validate_scope(body.get("scope"))
    ref = validate_schema_ref(body.get("schema_ref"), required=True)
    SCHEMAS.bind(name, scope, ref)
    return 200, {"name": name, "scope": scope, "schema_ref": ref, "active": True}


def handle_get_binding(name, body):
    scope = validate_scope(body.get("scope"))
    ref = SCHEMAS.binding(name, scope)
    if ref is None:
        raise not_found("no schema bound to this config", name=name, scope=scope)
    return 200, {"name": name, "scope": scope, "schema_ref": ref}


def handle_create_schema(schema_name, body):
    has_schema = "schema" in body and body["schema"] is not None
    has_raw = "raw_schema" in body and body["raw_schema"] is not None
    if has_schema and has_raw:
        raise invalid("specify only one of schema or raw_schema", field="schema")
    if has_raw:
        schema = parse_raw(body["raw_schema"], body.get("raw_format"),
                           "raw_schema", SCHEMA_FORMATS)
    elif has_schema:
        schema = body["schema"]
    else:
        raise invalid("schema or raw_schema is required", field="schema")
    version = SCHEMAS.create(schema_name, schema)
    return 201, {"name": schema_name, "version": version}


def handle_schema_versions(schema_name, body):
    versions = SCHEMAS.versions(schema_name)
    return 200, {"name": schema_name,
                 "versions": [{"version": v} for v in versions]}


def handle_get_schema(schema_name, version, body):
    schema = SCHEMAS.get(schema_name, version)
    return 200, {"name": schema_name, "version": version, "schema": schema}


def route_schemas(rest, body_raw):
    segments = rest.split("/")
    name = unquote(segments[0])
    if name == "":
        raise invalid("schema name must be a non-empty string", field="name")
    body = parse_json_body(body_raw)
    if len(segments) == 1:
        return handle_create_schema(name, body)
    if len(segments) == 2:
        seg = unquote(segments[1])
        if seg == "versions":
            return handle_schema_versions(name, body)
        return handle_get_schema(name, parse_version_segment(seg), body)
    raise not_found("route not found")


def route(method, path, body_raw):
    path = urlsplit(path).path
    if method == "GET" and path.rstrip("/") == "/healthz":
        return 200, {"ok": True}
    schema_prefix = "/v1/schemas/"
    if path.startswith(schema_prefix):
        if method != "POST":
            raise APIError(405, "method_not_allowed", "method not allowed",
                           {"method": method})
        return route_schemas(path[len(schema_prefix):], body_raw)
    proposals_prefix = "/v1/proposals/"
    if path.startswith(proposals_prefix):
        if method != "POST":
            raise APIError(405, "method_not_allowed", "method not allowed",
                           {"method": method})
        return route_proposals(path[len(proposals_prefix):], body_raw)
    prefix = "/v1/configs/"
    if not path.startswith(prefix):
        raise not_found("route not found", path=path)
    if method != "POST":
        raise APIError(405, "method_not_allowed", "method not allowed",
                       {"method": method})
    rest = path[len(prefix):]
    segments = rest.split("/")
    if len(segments) == 1:
        seg = segments[0]
        action = None
        if ":" in seg:
            base, _, act = seg.rpartition(":")
            if act in ACTIONS:
                seg, action = base, act
        name = validate_name(unquote(seg))
        body = parse_json_body(body_raw)
        if action is None:
            return handle_create(name, body)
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
    if len(segments) == 2:
        name = validate_name(unquote(segments[0]))
        vseg = unquote(segments[1])
        if vseg == "schema":
            return handle_get_binding(name, parse_json_body(body_raw))
        if vseg == "proposals:list":
            return handle_list_proposals(name, parse_json_body(body_raw))
        if vseg.endswith(":propose"):
            version = parse_version_segment(vseg[: -len(":propose")])
            body = parse_json_body(body_raw)
            return 201, WORKFLOW.propose(name, version, body)
        if vseg.endswith(":resolve"):
            version = parse_version_segment(vseg[: -len(":resolve")])
            body = parse_json_body(body_raw)
            body["version"] = version
            return handle_resolve(name, body)
        activate = False
        if vseg.endswith(":activate"):
            vseg = vseg[: -len(":activate")]
            activate = True
        version = parse_version_segment(vseg)
        body = parse_json_body(body_raw)
        if activate:
            return handle_activate(name, version, body)
        return handle_get_version(name, version, body)
    if len(segments) == 3 and unquote(segments[1]) == "versions":
        name = validate_name(unquote(segments[0]))
        vseg = unquote(segments[2])
        if vseg.endswith(":propose"):
            version = parse_version_segment(vseg[: -len(":propose")])
            body = parse_json_body(body_raw)
            return 201, WORKFLOW.propose(name, version, body)
        if vseg.endswith(":resolve"):
            version = parse_version_segment(vseg[: -len(":resolve")])
            body = parse_json_body(body_raw)
            body["version"] = version
            return handle_resolve(name, body)
        activate = vseg.endswith(":activate")
        if activate:
            vseg = vseg[: -len(":activate")]
        version = parse_version_segment(vseg)
        body = parse_json_body(body_raw)
        if activate:
            return handle_activate(name, version, body)
        return handle_get_version(name, version, body)
    raise not_found("route not found", path=path)


def error_body(err):
    return {"error": {"code": err.code, "message": err.message,
                      "details": err.details}}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ConfigServer/1.0"

    def log_message(self, fmt, *args):  # quiet
        pass

    def _send(self, status, payload, close=False):
        data = (canonical_json(payload) + "\n").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        if close:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(data)

    def _handle(self):
        try:
            length_hdr = self.headers.get("Content-Length")
            body_raw = b""
            if length_hdr:
                try:
                    length = int(length_hdr)
                    if length < 0:
                        raise ValueError
                except ValueError:
                    raise invalid("invalid Content-Length header")
                if length > MAX_BODY_BYTES:
                    self._send(413, error_body(APIError(
                        413, "too_large", "request body exceeds 1 MiB",
                        {"max_bytes": MAX_BODY_BYTES})), close=True)
                    return
                body_raw = self.rfile.read(length)
            status, payload = route(self.command, self.path, body_raw)
            self._send(status, payload)
        except APIError as err:
            self._send(err.status, error_body(err))
        except Exception as exc:  # pragma: no cover
            traceback.print_exc()
            self._send(500, error_body(APIError(
                500, "internal", "internal server error",
                {"reason": str(exc)})))

    do_GET = _handle
    do_POST = _handle
    do_PUT = _handle
    do_DELETE = _handle
    do_PATCH = _handle


def main(argv=None):
    parser = argparse.ArgumentParser(description="Versioned config service")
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
