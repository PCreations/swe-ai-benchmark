"""Schema registry helpers: schema checking and deterministic validation."""

from urllib.parse import urldefrag, urljoin

import jsonschema
from jsonschema import Draft202012Validator
from referencing import Registry
from referencing.jsonschema import DRAFT202012

DRAFT_2020_12_URIS = {
    "https://json-schema.org/draft/2020-12/schema",
    "https://json-schema.org/draft/2020-12/schema#",
}

_BASE = "https://config-server.invalid/schema"


class SchemaProblem(Exception):
    def __init__(self, message, **details):
        super().__init__(message)
        self.message = message
        self.details = details


def _pointer(parts):
    return "".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in parts)


def _resolve_pointer(doc, fragment):
    if fragment == "":
        return True
    if not fragment.startswith("/"):
        return None  # anchor name; checked separately
    cur = doc
    for raw in fragment[1:].split("/"):
        tok = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, dict) and tok in cur:
            cur = cur[tok]
        elif isinstance(cur, list) and tok.isdigit() and int(tok) < len(cur):
            cur = cur[int(tok)]
        else:
            return False
    return True


_SCHEMA_MAP_KEYS = {"$defs", "definitions", "properties", "patternProperties", "dependentSchemas"}
_SCHEMA_LIST_KEYS = {"allOf", "anyOf", "oneOf", "prefixItems"}


def _walk(schema, base, visit):
    """Visit every subschema with its effective base URI."""
    if not isinstance(schema, dict):
        return
    sid = schema.get("$id")
    if isinstance(sid, str):
        base = urldefrag(urljoin(base, sid))[0]
    visit(schema, base)
    for k, v in schema.items():
        if k in _SCHEMA_MAP_KEYS and isinstance(v, dict):
            for sub in v.values():
                _walk(sub, base, visit)
        elif k in _SCHEMA_LIST_KEYS and isinstance(v, list):
            for sub in v:
                _walk(sub, base, visit)
        elif k in ("enum", "const", "examples", "default", "required"):
            continue
        elif isinstance(v, dict):
            _walk(v, base, visit)
        elif isinstance(v, list):
            for sub in v:
                _walk(sub, base, visit)


def check_schema(schema):
    """Raise SchemaProblem if `schema` is not an acceptable 2020-12 schema."""
    if isinstance(schema, bool):
        return
    if not isinstance(schema, dict):
        raise SchemaProblem("schema must be a JSON object", reason="not_an_object")
    dialect = schema.get("$schema")
    if dialect is not None and dialect not in DRAFT_2020_12_URIS:
        raise SchemaProblem("only JSON Schema Draft 2020-12 is supported",
                            reason="unsupported_dialect", dialect=dialect)
    try:
        Draft202012Validator.check_schema(schema)
    except jsonschema.exceptions.SchemaError as exc:
        raise SchemaProblem("schema is not a valid JSON Schema 2020-12 document",
                            reason="metaschema", path=_pointer(exc.absolute_path),
                            rule=str(exc.validator), error=exc.message)

    ids, anchors, refs = set(), set(), []

    def visit(node, base):
        ids.add(base)
        for akey in ("$anchor", "$dynamicAnchor"):
            a = node.get(akey)
            if isinstance(a, str):
                anchors.add((base, a))
        for rkey in ("$ref", "$dynamicRef"):
            r = node.get(rkey)
            if isinstance(r, str):
                refs.append((base, r))

    _walk(schema, _BASE, visit)
    for base, ref in refs:
        target, fragment = urldefrag(urljoin(base, ref))
        if target not in ids:
            raise SchemaProblem("external $ref is not allowed", reason="external_ref_not_allowed", ref=ref)
        if target == _BASE and fragment.startswith("/"):
            if not _resolve_pointer(schema, fragment):
                raise SchemaProblem("$ref does not resolve within the document",
                                    reason="unresolvable_ref", ref=ref)
        elif fragment and not fragment.startswith("/") and (target, fragment) not in anchors:
            raise SchemaProblem("$ref does not resolve within the document",
                                reason="unresolvable_ref", ref=ref)


def _no_retrieve(uri):
    raise LookupError("remote references are disabled: %s" % uri)


def _json_type(v):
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


def validate(schema, instance):
    """Return None if valid, else a details dict for the chosen error."""
    resource = DRAFT202012.create_resource(schema) if isinstance(schema, dict) else None
    registry = Registry(retrieve=_no_retrieve)
    if resource is not None:
        registry = registry.with_resource(_BASE, resource)
    validator = Draft202012Validator(schema, registry=registry)
    try:
        errors = list(validator.iter_errors(instance))
    except Exception as exc:  # unresolvable refs etc.
        return {"path": "", "rule": "$ref", "reason": "unresolvable_ref", "message": str(exc)}
    if not errors:
        return None
    candidates = []
    for e in errors:
        candidates.append((_pointer(e.absolute_path), str(e.validator), e.message, e))
    candidates.sort(key=lambda c: (c[0], c[1], c[2]))
    path, rule, message, err = candidates[0]
    details = {"path": path, "rule": rule}
    if rule == "type":
        expected = err.validator_value
        details["expected"] = expected
        details["actual"] = _json_type(err.instance)
    elif rule in ("enum", "const"):
        details["expected"] = err.validator_value
        details["actual"] = err.instance
    elif rule == "required":
        missing = [p for p in err.validator_value
                   if isinstance(err.instance, dict) and p not in err.instance]
        details["missing"] = sorted(missing)[0] if missing else None
    elif rule in ("pattern", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
                  "minLength", "maxLength", "minItems", "maxItems", "multipleOf",
                  "minProperties", "maxProperties", "format"):
        details["expected"] = err.validator_value
        details["actual"] = err.instance
    details["message"] = message
    return details
