"""Minimal, dependency-free JSON Schema (Draft 7) validator.

Produces errors as (json_pointer, message) tuples with jsonschema-like messages.
"""
import math
import re
from urllib.parse import unquote

TYPE_CHECKS = {
    "null": lambda v: v is None,
    "boolean": lambda v: isinstance(v, bool),
    "integer": lambda v: (isinstance(v, int) and not isinstance(v, bool))
    or (isinstance(v, float) and math.isfinite(v) and v.is_integer()),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "string": lambda v: isinstance(v, str),
    "array": lambda v: isinstance(v, list),
    "object": lambda v: isinstance(v, dict),
}


class SchemaDefinitionError(Exception):
    pass


def _pointer(path):
    return "".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in path)


def _r(value):
    return repr(value)


def _equal(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_equal(a[k], b[k]) for k in a)
    return type(a) is type(b) and a == b


def _regex(pattern):
    try:
        return re.compile(pattern)
    except re.error as exc:
        raise SchemaDefinitionError("invalid regex %r: %s" % (pattern, exc))


class Validator:
    def __init__(self, schema):
        if not isinstance(schema, (dict, bool)):
            raise SchemaDefinitionError("schema must be an object or boolean")
        self.root = schema

    def _resolve(self, ref):
        if not ref.startswith("#"):
            raise SchemaDefinitionError("unsupported $ref %r (only local refs)" % ref)
        frag = unquote(ref[1:])
        node = self.root
        if frag in ("", "/"):
            return node
        if not frag.startswith("/"):
            raise SchemaDefinitionError("unsupported $ref %r" % ref)
        for tok in frag[1:].split("/"):
            tok = tok.replace("~1", "/").replace("~0", "~")
            if isinstance(node, dict) and tok in node:
                node = node[tok]
            elif isinstance(node, list) and tok.isdigit() and int(tok) < len(node):
                node = node[int(tok)]
            else:
                raise SchemaDefinitionError("unresolvable $ref %r" % ref)
        return node

    def errors(self, instance):
        out = []
        self._validate(instance, self.root, [], out, 0)
        return [(_pointer(p), m) for p, m in out]

    def is_valid(self, instance, schema, depth):
        errs = []
        self._validate(instance, schema, [], errs, depth)
        return not errs

    def _validate(self, inst, schema, path, out, depth):
        if depth > 200:
            raise SchemaDefinitionError("schema recursion too deep")
        if schema is True:
            return
        if schema is False:
            out.append((path, "False schema does not allow %s" % _r(inst)))
            return
        if not isinstance(schema, dict):
            raise SchemaDefinitionError("subschema must be an object or boolean")
        if "$ref" in schema:  # Draft 7: siblings of $ref are ignored
            self._validate(inst, self._resolve(schema["$ref"]), path, out, depth + 1)
            return
        d = depth + 1

        if "type" in schema:
            types = schema["type"]
            types = types if isinstance(types, list) else [types]
            for t in types:
                if t not in TYPE_CHECKS:
                    raise SchemaDefinitionError("unknown type %r" % (t,))
            if not any(TYPE_CHECKS[t](inst) for t in types):
                desc = ", ".join(_r(t) for t in types)
                out.append((path, "%s is not of type %s" % (_r(inst), desc)))
        if "enum" in schema:
            if not any(_equal(inst, e) for e in schema["enum"]):
                out.append((path, "%s is not one of %s" % (_r(inst), _r(schema["enum"]))))
        if "const" in schema and not _equal(inst, schema["const"]):
            out.append((path, "%s was expected" % _r(schema["const"])))

        is_num = TYPE_CHECKS["number"](inst)
        if is_num:
            if "minimum" in schema and inst < schema["minimum"]:
                out.append((path, "%s is less than the minimum of %s"
                            % (_r(inst), _r(schema["minimum"]))))
            if "maximum" in schema and inst > schema["maximum"]:
                out.append((path, "%s is greater than the maximum of %s"
                            % (_r(inst), _r(schema["maximum"]))))
            if "exclusiveMinimum" in schema and inst <= schema["exclusiveMinimum"]:
                out.append((path, "%s is less than or equal to the minimum of %s"
                            % (_r(inst), _r(schema["exclusiveMinimum"]))))
            if "exclusiveMaximum" in schema and inst >= schema["exclusiveMaximum"]:
                out.append((path, "%s is greater than or equal to the maximum of %s"
                            % (_r(inst), _r(schema["exclusiveMaximum"]))))
            if "multipleOf" in schema:
                m = schema["multipleOf"]
                if isinstance(m, float) or isinstance(inst, float):
                    q = inst / m
                    bad = not (math.isfinite(q) and abs(q - round(q)) < 1e-9)
                else:
                    bad = inst % m != 0
                if bad:
                    out.append((path, "%s is not a multiple of %s" % (_r(inst), _r(m))))

        if isinstance(inst, str):
            n = len(inst)
            if "minLength" in schema and n < schema["minLength"]:
                out.append((path, "%s is too short" % _r(inst)))
            if "maxLength" in schema and n > schema["maxLength"]:
                out.append((path, "%s is too long" % _r(inst)))
            if "pattern" in schema and not _regex(schema["pattern"]).search(inst):
                out.append((path, "%s does not match %s" % (_r(inst), _r(schema["pattern"]))))

        if isinstance(inst, list):
            self._array(inst, schema, path, out, d)
        if isinstance(inst, dict):
            self._object(inst, schema, path, out, d)

        for sub in schema.get("allOf", []):
            self._validate(inst, sub, path, out, d)
        if "anyOf" in schema:
            if not any(self.is_valid(inst, s, d) for s in schema["anyOf"]):
                out.append((path, "%s is not valid under any of the given schemas" % _r(inst)))
        if "oneOf" in schema:
            n = sum(1 for s in schema["oneOf"] if self.is_valid(inst, s, d))
            if n == 0:
                out.append((path, "%s is not valid under any of the given schemas" % _r(inst)))
            elif n > 1:
                out.append((path, "%s is valid under each of multiple given schemas"
                            % _r(inst)))
        if "not" in schema and self.is_valid(inst, schema["not"], d):
            out.append((path, "%s should not be valid under %s" % (_r(inst), _r(schema["not"]))))
        if "if" in schema:
            if self.is_valid(inst, schema["if"], d):
                if "then" in schema:
                    self._validate(inst, schema["then"], path, out, d)
            elif "else" in schema:
                self._validate(inst, schema["else"], path, out, d)

    def _array(self, inst, schema, path, out, d):
        if "minItems" in schema and len(inst) < schema["minItems"]:
            out.append((path, "%s is too short" % _r(inst)))
        if "maxItems" in schema and len(inst) > schema["maxItems"]:
            out.append((path, "%s is too long" % _r(inst)))
        if schema.get("uniqueItems") is True:
            for i in range(len(inst)):
                if any(_equal(inst[i], inst[j]) for j in range(i)):
                    out.append((path, "%s has non-unique elements" % _r(inst)))
                    break
        items = schema.get("items", True)
        if isinstance(items, list):
            for i, sub in enumerate(items[:len(inst)]):
                self._validate(inst[i], sub, path + [i], out, d)
            extra = schema.get("additionalItems", True)
            for i in range(len(items), len(inst)):
                if extra is False:
                    out.append((path, "Additional items are not allowed"))
                    break
                self._validate(inst[i], extra, path + [i], out, d)
        else:
            for i, v in enumerate(inst):
                self._validate(v, items, path + [i], out, d)
        if "contains" in schema:
            if not any(self.is_valid(v, schema["contains"], d) for v in inst):
                out.append((path, "None of %s are valid under the given schema" % _r(inst)))

    def _object(self, inst, schema, path, out, d):
        if "minProperties" in schema and len(inst) < schema["minProperties"]:
            out.append((path, "%s does not have enough properties" % _r(inst)))
        if "maxProperties" in schema and len(inst) > schema["maxProperties"]:
            out.append((path, "%s has too many properties" % _r(inst)))
        for key in schema.get("required", []):
            if key not in inst:
                out.append((path, "%s is a required property" % _r(key)))
        props = schema.get("properties", {})
        patterns = [(_regex(p), s) for p, s in schema.get("patternProperties", {}).items()]
        extras = []
        for key, val in inst.items():
            matched = False
            if key in props:
                matched = True
                self._validate(val, props[key], path + [key], out, d)
            for rx, sub in patterns:
                if rx.search(key):
                    matched = True
                    self._validate(val, sub, path + [key], out, d)
            if not matched:
                extras.append(key)
        if "additionalProperties" in schema and extras:
            ap = schema["additionalProperties"]
            if ap is False:
                out.append((path, "Additional properties are not allowed (%s %s unexpected)"
                            % (", ".join(_r(k) for k in extras),
                               "was" if len(extras) == 1 else "were")))
            else:
                for key in extras:
                    self._validate(inst[key], ap, path + [key], out, d)
        if "propertyNames" in schema:
            for key in inst:
                self._validate(key, schema["propertyNames"], path, out, d)
        for key, dep in schema.get("dependencies", {}).items():
            if key not in inst:
                continue
            if isinstance(dep, list):
                for other in dep:
                    if other not in inst:
                        out.append((path, "%s is a dependency of %s" % (_r(other), _r(key))))
            else:
                self._validate(inst, dep, path, out, d)


def validate(schema, instance):
    """Return a deterministic list of (pointer, message) errors."""
    errs = Validator(schema).errors(instance)
    seen = []
    for e in errs:
        if e not in seen:
            seen.append(e)
    return seen
