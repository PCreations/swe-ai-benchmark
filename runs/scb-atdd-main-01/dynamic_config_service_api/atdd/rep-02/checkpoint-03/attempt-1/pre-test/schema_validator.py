"""Self-contained JSON Schema (Draft 2020-12) checker and validator.

Only in-document `$ref`s are supported (JSON pointers and plain-name anchors).
Validation collects every failure and reports the one with the lexicographically
smallest JSON Pointer instance path, so results are deterministic.
"""

import math
import re
from urllib.parse import unquote

TYPES = ("null", "boolean", "object", "array", "number", "string", "integer")

SCHEMA_KEYWORDS = {  # keyword -> kind of value it holds
    "not": "schema", "if": "schema", "then": "schema", "else": "schema",
    "items": "schema", "contains": "schema", "additionalProperties": "schema",
    "propertyNames": "schema", "unevaluatedItems": "schema",
    "unevaluatedProperties": "schema", "contentSchema": "schema",
    "allOf": "schema_list", "anyOf": "schema_list", "oneOf": "schema_list",
    "prefixItems": "schema_list",
    "properties": "schema_map", "patternProperties": "schema_map",
    "dependentSchemas": "schema_map", "$defs": "schema_map", "definitions": "schema_map",
}
NONNEG_INT_KEYWORDS = ("minLength", "maxLength", "minItems", "maxItems", "minProperties",
                       "maxProperties", "minContains", "maxContains")
NUMBER_KEYWORDS = ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum")
STRING_KEYWORDS = ("$id", "$anchor", "$dynamicAnchor", "$ref", "$dynamicRef", "$schema",
                   "$comment", "title", "description", "format", "contentEncoding",
                   "contentMediaType")
BOOL_KEYWORDS = ("uniqueItems", "deprecated", "readOnly", "writeOnly")
ANCHOR_RE = re.compile(r"^[A-Za-z_][-A-Za-z0-9._]*$")


class SchemaError(Exception):
    def __init__(self, message, path, reason="invalid_schema"):
        super().__init__(message)
        self.message = message
        self.details = {"reason": reason, "schema_path": path}


def _ptr(parts):
    return "".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in parts)


def _is_int(v):
    if isinstance(v, bool):
        return False
    return isinstance(v, int) or (isinstance(v, float) and v.is_integer())


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _compile(pattern):
    try:
        return re.compile(pattern)
    except (re.error, TypeError, OverflowError, RecursionError):
        return None


# ------------------------------------------------------------ schema checking


def check_schema(schema):
    """Raise SchemaError if `schema` is not a syntactically valid schema document."""
    anchors = set()
    refs = []
    _check(schema, [], anchors, refs)
    for ref, path in refs:
        if not ref.startswith("#"):
            raise SchemaError("external $ref not allowed: %s" % ref, _ptr(path),
                              "external_ref_not_allowed")
        if resolve_ref(schema, ref, anchors_only=None) is _MISSING:
            raise SchemaError("$ref does not resolve within the document: %s" % ref,
                              _ptr(path), "unresolvable_ref")


def _check(schema, path, anchors, refs):
    if isinstance(schema, bool):
        return
    if not isinstance(schema, dict):
        raise SchemaError("schema must be an object or boolean", _ptr(path))

    def fail(kw, msg):
        raise SchemaError("%s: %s" % (kw, msg), _ptr(path + [kw]))

    for kw, value in schema.items():
        kind = SCHEMA_KEYWORDS.get(kw)
        if kind == "schema":
            _check(value, path + [kw], anchors, refs)
        elif kind == "schema_list":
            if not isinstance(value, list) or (kw != "prefixItems" and not value) or \
                    (kw == "prefixItems" and not value):
                fail(kw, "must be a non-empty array of schemas")
            for i, sub in enumerate(value):
                _check(sub, path + [kw, i], anchors, refs)
        elif kind == "schema_map":
            if not isinstance(value, dict):
                fail(kw, "must be an object of schemas")
            for k, sub in value.items():
                if kw == "patternProperties" and _compile(k) is None:
                    fail(kw, "invalid regular expression %r" % k)
                _check(sub, path + [kw, k], anchors, refs)
        elif kw == "type":
            names = value if isinstance(value, list) else [value]
            if isinstance(value, list) and len(set(map(str, value))) != len(value):
                fail(kw, "type names must be unique")
            for n in names:
                if not isinstance(n, str) or n not in TYPES:
                    fail(kw, "invalid type %r" % (n,))
        elif kw == "enum":
            if not isinstance(value, list):
                fail(kw, "must be an array")
        elif kw in ("required",):
            if not isinstance(value, list) or not all(isinstance(x, str) for x in value) \
                    or len(set(value)) != len(value):
                fail(kw, "must be an array of unique strings")
        elif kw == "dependentRequired":
            if not isinstance(value, dict) or not all(
                    isinstance(v, list) and all(isinstance(x, str) for x in v)
                    for v in value.values()):
                fail(kw, "must be an object of string arrays")
        elif kw in NONNEG_INT_KEYWORDS:
            if not _is_int(value) or value < 0:
                fail(kw, "must be a non-negative integer")
        elif kw in NUMBER_KEYWORDS:
            if not _is_num(value):
                fail(kw, "must be a number")
        elif kw == "multipleOf":
            if not _is_num(value) or value <= 0:
                fail(kw, "must be a number greater than 0")
        elif kw == "pattern":
            if not isinstance(value, str) or _compile(value) is None:
                fail(kw, "must be a valid regular expression")
        elif kw in STRING_KEYWORDS:
            if not isinstance(value, str):
                fail(kw, "must be a string")
            if kw in ("$ref", "$dynamicRef"):
                refs.append((value, path + [kw]))
            elif kw in ("$anchor", "$dynamicAnchor"):
                if not ANCHOR_RE.match(value):
                    fail(kw, "invalid anchor name")
                anchors.add(value)
            elif kw == "$id" and not path:
                pass
            elif kw == "$schema" and value.rstrip("#") not in (
                    "https://json-schema.org/draft/2020-12/schema",
                    "http://json-schema.org/draft/2020-12/schema"):
                fail(kw, "only JSON Schema Draft 2020-12 is supported")
        elif kw in BOOL_KEYWORDS:
            if not isinstance(value, bool):
                fail(kw, "must be a boolean")
        elif kw == "$vocabulary":
            if not isinstance(value, dict):
                fail(kw, "must be an object")
        # unknown keywords are permitted (annotations) per the specification


# ---------------------------------------------------------------- $ref lookup

_MISSING = object()


def _find_anchor(node, name):
    if isinstance(node, dict):
        if node.get("$anchor") == name or node.get("$dynamicAnchor") == name:
            return node
        for v in node.values():
            found = _find_anchor(v, name)
            if found is not _MISSING:
                return found
    elif isinstance(node, list):
        for v in node:
            found = _find_anchor(v, name)
            if found is not _MISSING:
                return found
    return _MISSING


def resolve_ref(root, ref, anchors_only=None):
    if not ref.startswith("#"):
        return _MISSING
    frag = unquote(ref[1:])
    if frag == "":
        return root
    if not frag.startswith("/"):
        return _find_anchor(root, frag)
    node = root
    for raw in frag[1:].split("/"):
        part = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        else:
            return _MISSING
    if not isinstance(node, (dict, bool)):
        return _MISSING
    return node


# ----------------------------------------------------------------- validation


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


def _type_ok(v, t):
    jt = json_type(v)
    return jt == t or (t == "number" and jt == "integer")


def _eq(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if _is_num(a) and _is_num(b):
        return a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_eq(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_eq(a[k], b[k]) for k in a)
    return type(a) is type(b) and a == b


class _Failure:
    __slots__ = ("path", "rule", "expected", "actual")

    def __init__(self, path, rule, expected, actual):
        self.path, self.rule, self.expected, self.actual = path, rule, expected, actual


class Validator:
    MAX_REF_DEPTH = 200

    def __init__(self, root):
        self.root = root

    def errors(self, instance):
        out = []
        self._validate(self.root, instance, [], out, 0)
        return out

    def first_error(self, instance):
        errs = self.errors(instance)
        if not errs:
            return None
        best = min(enumerate(errs), key=lambda p: (_ptr(p[1].path), p[0]))[1]
        return {"path": _ptr(best.path), "rule": best.rule, "expected": best.expected,
                "actual": best.actual}

    def _valid(self, schema, instance, path, depth):
        out = []
        self._validate(schema, instance, path, out, depth)
        return not out, out

    def _validate(self, schema, inst, path, out, depth):  # noqa: C901
        if schema is True:
            return set()
        if schema is False:
            out.append(_Failure(path, "false", "nothing", json_type(inst)))
            return set()
        evaluated = set()  # evaluated property names / item indices (for unevaluated*)

        def err(rule, expected, actual):
            out.append(_Failure(path, rule, expected, actual))

        if "$ref" in schema:
            if depth > self.MAX_REF_DEPTH:
                err("$ref", "finite reference depth", "recursion")
            else:
                target = resolve_ref(self.root, schema["$ref"])
                if target is _MISSING:
                    err("$ref", schema["$ref"], "unresolvable")
                else:
                    evaluated |= self._validate(target, inst, path, out, depth + 1)
        if "$dynamicRef" in schema and depth <= self.MAX_REF_DEPTH:
            target = resolve_ref(self.root, schema["$dynamicRef"])
            if target is not _MISSING:
                evaluated |= self._validate(target, inst, path, out, depth + 1)

        if "type" in schema:
            t = schema["type"]
            names = t if isinstance(t, list) else [t]
            if not any(_type_ok(inst, n) for n in names):
                err("type", t, json_type(inst))
        if "enum" in schema and not any(_eq(inst, e) for e in schema["enum"]):
            err("enum", schema["enum"], inst)
        if "const" in schema and not _eq(inst, schema["const"]):
            err("const", schema["const"], inst)

        if _is_num(inst):
            if "minimum" in schema and inst < schema["minimum"]:
                err("minimum", schema["minimum"], inst)
            if "maximum" in schema and inst > schema["maximum"]:
                err("maximum", schema["maximum"], inst)
            if "exclusiveMinimum" in schema and inst <= schema["exclusiveMinimum"]:
                err("exclusiveMinimum", schema["exclusiveMinimum"], inst)
            if "exclusiveMaximum" in schema and inst >= schema["exclusiveMaximum"]:
                err("exclusiveMaximum", schema["exclusiveMaximum"], inst)
            if "multipleOf" in schema:
                m = schema["multipleOf"]
                try:
                    if isinstance(inst, int) and isinstance(m, int):
                        ok = inst % m == 0
                    else:
                        q = inst / m
                        ok = math.isfinite(q) and abs(q - round(q)) < 1e-9
                except (OverflowError, ZeroDivisionError):
                    ok = False
                if not ok:
                    err("multipleOf", m, inst)

        if isinstance(inst, str):
            n = len(inst)
            if "minLength" in schema and n < schema["minLength"]:
                err("minLength", schema["minLength"], n)
            if "maxLength" in schema and n > schema["maxLength"]:
                err("maxLength", schema["maxLength"], n)
            if "pattern" in schema:
                rx = _compile(schema["pattern"])
                if rx is None or not rx.search(inst):
                    err("pattern", schema["pattern"], inst)

        if isinstance(inst, list):
            n = len(inst)
            if "minItems" in schema and n < schema["minItems"]:
                err("minItems", schema["minItems"], n)
            if "maxItems" in schema and n > schema["maxItems"]:
                err("maxItems", schema["maxItems"], n)
            if schema.get("uniqueItems") is True:
                for i in range(n):
                    if any(_eq(inst[i], inst[j]) for j in range(i)):
                        err("uniqueItems", "unique items", "duplicate at index %d" % i)
                        break
            prefix = schema.get("prefixItems", [])
            for i, sub in enumerate(prefix[:n]):
                self._validate(sub, inst[i], path + [i], out, depth)
                evaluated.add(i)
            if "items" in schema:
                for i in range(len(prefix), n):
                    self._validate(schema["items"], inst[i], path + [i], out, depth)
                    evaluated.add(i)
            if "contains" in schema:
                matches = [i for i in range(n)
                           if self._valid(schema["contains"], inst[i], path + [i], depth)[0]]
                evaluated.update(matches)
                lo = schema.get("minContains", 1)
                if len(matches) < lo:
                    err("contains", "at least %d matching item(s)" % lo, len(matches))
                if "maxContains" in schema and len(matches) > schema["maxContains"]:
                    err("maxContains", schema["maxContains"], len(matches))

        if isinstance(inst, dict):
            n = len(inst)
            if "required" in schema:
                missing = [k for k in schema["required"] if k not in inst]
                if missing:
                    err("required", sorted(missing)[0], "missing")
            if "minProperties" in schema and n < schema["minProperties"]:
                err("minProperties", schema["minProperties"], n)
            if "maxProperties" in schema and n > schema["maxProperties"]:
                err("maxProperties", schema["maxProperties"], n)
            for k, deps in schema.get("dependentRequired", {}).items():
                if k in inst:
                    missing = [d for d in deps if d not in inst]
                    if missing:
                        err("dependentRequired", sorted(missing)[0], "missing")
            for k, sub in schema.get("dependentSchemas", {}).items():
                if k in inst:
                    evaluated |= self._validate(sub, inst, path, out, depth)
            props = schema.get("properties", {})
            pats = [(_compile(p), sub) for p, sub in schema.get("patternProperties", {}).items()]
            for k in sorted(inst):
                v = inst[k]
                matched = False
                if k in props:
                    matched = True
                    self._validate(props[k], v, path + [k], out, depth)
                for rx, sub in pats:
                    if rx is not None and rx.search(k):
                        matched = True
                        self._validate(sub, v, path + [k], out, depth)
                if matched:
                    evaluated.add(k)
                elif "additionalProperties" in schema:
                    ap = schema["additionalProperties"]
                    if ap is False:
                        out.append(_Failure(path + [k], "additionalProperties",
                                            "no additional properties", json_type(v)))
                    else:
                        self._validate(ap, v, path + [k], out, depth)
                    evaluated.add(k)
                if "propertyNames" in schema:
                    ok, _ = self._valid(schema["propertyNames"], k, path + [k], depth)
                    if not ok:
                        out.append(_Failure(path + [k], "propertyNames", "valid property name", k))

        if "allOf" in schema:
            for sub in schema["allOf"]:
                evaluated |= self._validate(sub, inst, path, out, depth)
        if "anyOf" in schema:
            ok_any = False
            for sub in schema["anyOf"]:
                sub_out = []
                ev = self._validate(sub, inst, path, sub_out, depth)
                if not sub_out:
                    ok_any = True
                    evaluated |= ev
            if not ok_any:
                err("anyOf", "match at least one subschema", "matched none")
        if "oneOf" in schema:
            count = 0
            for sub in schema["oneOf"]:
                sub_out = []
                ev = self._validate(sub, inst, path, sub_out, depth)
                if not sub_out:
                    count += 1
                    evaluated |= ev
            if count != 1:
                err("oneOf", "match exactly one subschema", "matched %d" % count)
        if "not" in schema:
            if self._valid(schema["not"], inst, path, depth)[0]:
                err("not", "not match subschema", "matched")
        if "if" in schema:
            sub_out = []
            ev = self._validate(schema["if"], inst, path, sub_out, depth)
            if not sub_out:
                evaluated |= ev
                if "then" in schema:
                    evaluated |= self._validate(schema["then"], inst, path, out, depth)
            elif "else" in schema:
                evaluated |= self._validate(schema["else"], inst, path, out, depth)

        if isinstance(inst, dict) and "unevaluatedProperties" in schema:
            up = schema["unevaluatedProperties"]
            for k in sorted(inst):
                if k not in evaluated:
                    if up is False:
                        out.append(_Failure(path + [k], "unevaluatedProperties",
                                            "no unevaluated properties", json_type(inst[k])))
                    else:
                        self._validate(up, inst[k], path + [k], out, depth)
                    evaluated.add(k)
        if isinstance(inst, list) and "unevaluatedItems" in schema:
            ui = schema["unevaluatedItems"]
            for i in range(len(inst)):
                if i not in evaluated:
                    if ui is False:
                        out.append(_Failure(path + [i], "unevaluatedItems",
                                            "no unevaluated items", json_type(inst[i])))
                    else:
                        self._validate(ui, inst[i], path + [i], out, depth)
                    evaluated.add(i)
        return evaluated
