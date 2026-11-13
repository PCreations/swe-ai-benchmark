"""JSON Schema (Draft 2020-12) checking/validation and raw format parsing.

Self-contained so errors are deterministic: the validator collects every
failure and the caller reports the one with the lexicographically smallest
JSON Pointer.
"""

import datetime
import json
import math
import re
import tomllib

import yaml


class FormatError(Exception):
    """Raw input could not be turned into a JSON value."""

    def __init__(self, message, reason, **extra):
        super().__init__(message)
        self.message = message
        self.details = {"reason": reason, **extra}


class SchemaError(Exception):
    def __init__(self, message, reason="invalid_schema", **extra):
        super().__init__(message)
        self.message = message
        self.details = {"reason": reason, **extra}


def _pointer(parts):
    return "".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in parts)


def _unescape(token):
    return token.replace("~1", "/").replace("~0", "~")


# --------------------------------------------------------------------------- raw parsing


def _reject_constant(name):
    raise ValueError(f"invalid JSON constant {name}")


def parse_json(text):
    try:
        return json.loads(text, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as e:
        raise FormatError("invalid JSON", "json_syntax", error=str(e))


def _check_toml_value(value, path):
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        raise FormatError(
            f"non JSON type at {_pointer(path)}", "non_json_type", path=_pointer(path), type=type(value).__name__
        )
    if isinstance(value, float) and not math.isfinite(value):
        raise FormatError(f"non JSON number at {_pointer(path)}", "non_json_type", path=_pointer(path))
    if isinstance(value, dict):
        return {k: _check_toml_value(v, path + [k]) for k, v in value.items()}
    if isinstance(value, list):
        return [_check_toml_value(v, path + [i]) for i, v in enumerate(value)]
    return value


def parse_toml(text):
    try:
        data = tomllib.loads(text)
    except (tomllib.TOMLDecodeError, ValueError, RecursionError) as e:
        raise FormatError("invalid TOML", "toml_syntax", error=str(e))
    return _check_toml_value(data, [])


_Y_NULL = re.compile(r"^(?:~|null|Null|NULL|)$")
_Y_TRUE = re.compile(r"^(?:true|True|TRUE)$")
_Y_FALSE = re.compile(r"^(?:false|False|FALSE)$")
_Y_INT10 = re.compile(r"^[-+]?[0-9]+$")
_Y_INT8 = re.compile(r"^0o[0-7]+$")
_Y_INT16 = re.compile(r"^0x[0-9a-fA-F]+$")
_Y_FLOAT = re.compile(r"^[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?$")
_Y_SPECIAL = re.compile(r"^(?:[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$")

_CORE_TAGS = {
    "tag:yaml.org,2002:str": "str",
    "tag:yaml.org,2002:int": "int",
    "tag:yaml.org,2002:float": "float",
    "tag:yaml.org,2002:bool": "bool",
    "tag:yaml.org,2002:null": "null",
    "tag:yaml.org,2002:map": "map",
    "tag:yaml.org,2002:seq": "seq",
}


def _not_allowed(what, event):
    mark = getattr(event, "start_mark", None)
    extra = {"feature": what}
    if mark is not None:
        extra["line"] = mark.line + 1
        extra["column"] = mark.column + 1
    return FormatError(f"YAML feature not allowed: {what}", "yaml_feature_not_allowed", **extra)


def _resolve_plain(value):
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
    if _Y_SPECIAL.match(value):
        raise FormatError("non JSON number in YAML", "non_json_type", value=value)
    return value


def _scalar_value(ev):
    tag = ev.tag
    if tag is not None and tag != "!":
        kind = _CORE_TAGS.get(tag)
        if kind is None or kind in ("map", "seq"):
            raise _not_allowed(f"tag {tag}", ev)
        text = ev.value
        if kind == "str":
            return text
        resolved = _resolve_plain(text)
        expected = {"int": int, "float": (int, float), "bool": bool, "null": type(None)}[kind]
        if kind != "bool" and isinstance(resolved, bool):
            resolved = text
        if not isinstance(resolved, expected):
            raise FormatError(f"value {text!r} is not a valid {kind}", "yaml_syntax")
        return float(resolved) if kind == "float" else resolved
    if tag == "!" or not ev.implicit[0]:
        return ev.value  # quoted or non-specific -> string
    return _resolve_plain(ev.value)


def parse_yaml(text):
    root = []
    stack = []  # entries: [container, pending_key or _NOKEY]
    nokey = object()
    documents = 0

    def add(value, ev, is_key_candidate_scalar=False, plain=False):
        if not stack:
            root.append(value)
            return
        frame = stack[-1]
        container = frame[0]
        if isinstance(container, list):
            container.append(value)
            return
        if frame[1] is nokey:
            if is_key_candidate_scalar and plain and ev.value == "<<":
                raise _not_allowed("merge key", ev)
            if not isinstance(value, str):
                raise FormatError("mapping keys must be strings", "non_string_key")
            if value in container:
                raise FormatError(f"duplicate mapping key {value!r}", "duplicate_key", key=value)
            frame[1] = value
        else:
            container[frame[1]] = value
            frame[1] = nokey

    def reject_key_collection(ev):
        if stack and isinstance(stack[-1][0], dict) and stack[-1][1] is nokey:
            raise FormatError("mapping keys must be strings", "non_string_key")

    try:
        for ev in yaml.parse(text, Loader=yaml.SafeLoader):
            if isinstance(ev, yaml.AliasEvent):
                raise _not_allowed("alias", ev)
            anchor = getattr(ev, "anchor", None)
            if anchor is not None:
                raise _not_allowed("anchor", ev)
            if isinstance(ev, yaml.DocumentStartEvent):
                documents += 1
                if documents > 1:
                    raise FormatError("multiple YAML documents are not allowed", "multiple_documents")
                if getattr(ev, "tags", None):
                    raise _not_allowed("tag directive", ev)
            elif isinstance(ev, yaml.ScalarEvent):
                value = _scalar_value(ev)
                add(value, ev, True, ev.implicit[0] and ev.tag is None)
            elif isinstance(ev, (yaml.MappingStartEvent, yaml.SequenceStartEvent)):
                tag = ev.tag
                want = "map" if isinstance(ev, yaml.MappingStartEvent) else "seq"
                if tag is not None and tag != "!" and _CORE_TAGS.get(tag) != want:
                    raise _not_allowed(f"tag {tag}", ev)
                reject_key_collection(ev)
                stack.append([{} if want == "map" else [], nokey])
            elif isinstance(ev, (yaml.MappingEndEvent, yaml.SequenceEndEvent)):
                container = stack.pop()[0]
                add(container, ev)
    except yaml.YAMLError as e:
        raise FormatError("invalid YAML", "yaml_syntax", error=str(e))
    except RecursionError:
        raise FormatError("YAML nesting too deep", "yaml_syntax")
    if not root:
        return None
    return root[0]


PARSERS = {"json": parse_json, "yaml": parse_yaml, "toml": parse_toml}


# --------------------------------------------------------------------------- schema checking

TYPES = {"null", "boolean", "object", "array", "number", "string", "integer"}

_SCHEMA_MAP_KW = ("properties", "patternProperties", "$defs", "definitions", "dependentSchemas")
_SCHEMA_KW = (
    "not", "if", "then", "else", "items", "contains", "additionalProperties", "propertyNames",
    "unevaluatedItems", "unevaluatedProperties", "contentSchema",
)
_SCHEMA_LIST_KW = ("allOf", "anyOf", "oneOf", "prefixItems")
_NONNEG_INT_KW = (
    "minLength", "maxLength", "minItems", "maxItems", "minProperties", "maxProperties", "minContains", "maxContains",
)
_NUMBER_KW = ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum")
_STRING_KW = ("$schema", "$id", "$anchor", "$dynamicAnchor", "$comment", "title", "description", "format",
              "contentEncoding", "contentMediaType")
_BOOL_KW = ("uniqueItems", "readOnly", "writeOnly", "deprecated")


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _is_integral(v):
    return _is_num(v) and (isinstance(v, int) or (math.isfinite(v) and v.is_integer()))


def _unique_strings(v):
    return isinstance(v, list) and all(isinstance(x, str) for x in v) and len(set(v)) == len(v)


def _compile(pattern):
    try:
        return re.compile(pattern)
    except (re.error, RecursionError, OverflowError):
        return None


class Schema:
    """A checked schema document with in-document $ref resolution."""

    def __init__(self, document):
        self.document = document
        self.anchors = {}
        self.refs = []
        self.root_id = document.get("$id") if isinstance(document, dict) else None
        self._check(document, [])
        for ref, path in self.refs:
            if self.lookup(ref) is None:
                raise SchemaError(f"unresolvable $ref {ref!r}", "unresolvable_ref", path=_pointer(path), ref=ref)

    # -- meta validation
    def _fail(self, path, msg):
        raise SchemaError(f"invalid schema at {_pointer(path) or '/'}: {msg}", "invalid_schema", path=_pointer(path))

    def _check(self, s, path):
        if isinstance(s, bool):
            return
        if not isinstance(s, dict):
            self._fail(path, "schema must be an object or boolean")
        for kw in _STRING_KW:
            if kw in s and not isinstance(s[kw], str):
                self._fail(path + [kw], f"{kw} must be a string")
        if "$anchor" in s:
            self.anchors[s["$anchor"]] = s
        if "$dynamicAnchor" in s:
            self.anchors.setdefault(s["$dynamicAnchor"], s)
        for kw in ("$ref", "$dynamicRef"):
            if kw in s:
                ref = s[kw]
                if not isinstance(ref, str):
                    self._fail(path + [kw], f"{kw} must be a string")
                local = self._local(ref)
                if local is None:
                    raise SchemaError(
                        f"external $ref {ref!r} is not allowed",
                        "external_ref_not_allowed",
                        path=_pointer(path + [kw]),
                        ref=ref,
                    )
                self.refs.append((ref, path + [kw]))
        if "type" in s:
            t = s["type"]
            if isinstance(t, str):
                if t not in TYPES:
                    self._fail(path + ["type"], f"unknown type {t!r}")
            elif isinstance(t, list):
                if not t or not all(isinstance(x, str) and x in TYPES for x in t) or len(set(t)) != len(t):
                    self._fail(path + ["type"], "type must be a list of unique known type names")
            else:
                self._fail(path + ["type"], "type must be a string or a list")
        if "required" in s and not _unique_strings(s["required"]):
            self._fail(path + ["required"], "required must be an array of unique strings")
        if "enum" in s and not isinstance(s["enum"], list):
            self._fail(path + ["enum"], "enum must be an array")
        for kw in _NONNEG_INT_KW:
            if kw in s and not (_is_integral(s[kw]) and s[kw] >= 0):
                self._fail(path + [kw], f"{kw} must be a non-negative integer")
        for kw in _NUMBER_KW:
            if kw in s and not (_is_num(s[kw]) and math.isfinite(s[kw])):
                self._fail(path + [kw], f"{kw} must be a number")
        if "multipleOf" in s and not (_is_num(s["multipleOf"]) and s["multipleOf"] > 0):
            self._fail(path + ["multipleOf"], "multipleOf must be a number greater than 0")
        for kw in _BOOL_KW:
            if kw in s and not isinstance(s[kw], bool):
                self._fail(path + [kw], f"{kw} must be a boolean")
        if "pattern" in s:
            if not isinstance(s["pattern"], str) or _compile(s["pattern"]) is None:
                self._fail(path + ["pattern"], "pattern must be a valid regular expression")
        if "dependentRequired" in s:
            d = s["dependentRequired"]
            if not isinstance(d, dict) or not all(_unique_strings(v) for v in d.values()):
                self._fail(path + ["dependentRequired"], "dependentRequired must map to arrays of unique strings")
        for kw in _SCHEMA_MAP_KW:
            if kw in s:
                m = s[kw]
                if not isinstance(m, dict):
                    self._fail(path + [kw], f"{kw} must be an object")
                for k, sub in m.items():
                    if kw == "patternProperties" and _compile(k) is None:
                        self._fail(path + [kw, k], "invalid regular expression")
                    self._check(sub, path + [kw, k])
        for kw in _SCHEMA_KW:
            if kw in s:
                self._check(s[kw], path + [kw])
        for kw in _SCHEMA_LIST_KW:
            if kw in s:
                lst = s[kw]
                if not isinstance(lst, list) or not lst:
                    self._fail(path + [kw], f"{kw} must be a non-empty array")
                for i, sub in enumerate(lst):
                    self._check(sub, path + [kw, i])

    def _local(self, ref):
        """Return the fragment for an in-document ref, or None if external."""
        if ref.startswith("#"):
            return ref[1:]
        if self.root_id:
            base = self.root_id.split("#", 1)[0]
            if ref == base or ref.startswith(base + "#"):
                return ref[len(base):].lstrip("#")
        return None

    def lookup(self, ref):
        frag = self._local(ref)
        if frag is None:
            return None
        from urllib.parse import unquote

        frag = unquote(frag)
        if frag == "":
            return self.document
        if not frag.startswith("/"):
            return self.anchors.get(frag)
        node = self.document
        for tok in frag[1:].split("/"):
            tok = _unescape(tok)
            if isinstance(node, dict) and tok in node:
                node = node[tok]
            elif isinstance(node, list) and tok.isdigit() and int(tok) < len(node):
                node = node[int(tok)]
            else:
                return None
        if not isinstance(node, (dict, bool)):
            return None
        return node

    # -- instance validation
    def errors(self, instance):
        out = []
        self._validate(self.document, instance, [], out, 0)
        return out

    def first_error(self, instance):
        errs = self.errors(instance)
        if not errs:
            return None
        return min(errs, key=lambda e: (e["path"], _RULE_ORDER.get(e["rule"], 99), json.dumps(e, sort_keys=True)))

    def is_valid(self, schema, instance, path, depth):
        sub = []
        self._validate(schema, instance, path, sub, depth)
        return not sub

    def _validate(self, s, inst, path, out, depth):
        if depth > 200:
            out.append(_err(path, "$ref", "finite recursion", "recursion limit"))
            return
        if s is True:
            return
        if s is False:
            out.append(_err(path, "false", "nothing", type_name(inst)))
            return

        for kw in ("$ref", "$dynamicRef"):
            if kw in s:
                target = self.lookup(s[kw])
                if target is not None:
                    self._validate(target, inst, path, out, depth + 1)

        if "type" in s:
            types = s["type"] if isinstance(s["type"], list) else [s["type"]]
            if not any(type_matches(t, inst) for t in types):
                out.append(_err(path, "type", s["type"] if len(types) > 1 else types[0], type_name(inst)))
        if "enum" in s and not any(json_equal(inst, e) for e in s["enum"]):
            out.append(_err(path, "enum", s["enum"], inst))
        if "const" in s and not json_equal(inst, s["const"]):
            out.append(_err(path, "const", s["const"], inst))

        if _is_num(inst):
            self._numeric(s, inst, path, out)
        elif isinstance(inst, str):
            self._string(s, inst, path, out)
        elif isinstance(inst, list):
            self._array(s, inst, path, out, depth)
        elif isinstance(inst, dict):
            self._object(s, inst, path, out, depth)

        for sub in s.get("allOf", ()):
            self._validate(sub, inst, path, out, depth + 1)
        if "anyOf" in s:
            if not any(self.is_valid(sub, inst, path, depth + 1) for sub in s["anyOf"]):
                out.append(_err(path, "anyOf", "match at least one subschema", "matched none"))
        if "oneOf" in s:
            n = sum(1 for sub in s["oneOf"] if self.is_valid(sub, inst, path, depth + 1))
            if n != 1:
                out.append(_err(path, "oneOf", "match exactly one subschema", f"matched {n}"))
        if "not" in s and self.is_valid(s["not"], inst, path, depth + 1):
            out.append(_err(path, "not", "not match subschema", "matched"))
        if "if" in s:
            if self.is_valid(s["if"], inst, path, depth + 1):
                if "then" in s:
                    self._validate(s["then"], inst, path, out, depth + 1)
            elif "else" in s:
                self._validate(s["else"], inst, path, out, depth + 1)

    def _numeric(self, s, v, path, out):
        if "minimum" in s and v < s["minimum"]:
            out.append(_err(path, "minimum", s["minimum"], v))
        if "maximum" in s and v > s["maximum"]:
            out.append(_err(path, "maximum", s["maximum"], v))
        if "exclusiveMinimum" in s and v <= s["exclusiveMinimum"]:
            out.append(_err(path, "exclusiveMinimum", s["exclusiveMinimum"], v))
        if "exclusiveMaximum" in s and v >= s["exclusiveMaximum"]:
            out.append(_err(path, "exclusiveMaximum", s["exclusiveMaximum"], v))
        if "multipleOf" in s:
            m = s["multipleOf"]
            if isinstance(v, int) and isinstance(m, int):
                ok = v % m == 0
            else:
                try:
                    q = v / m
                    ok = math.isfinite(q) and abs(q - round(q)) < 1e-9
                except (OverflowError, ZeroDivisionError):
                    ok = False
            if not ok:
                out.append(_err(path, "multipleOf", m, v))

    def _string(self, s, v, path, out):
        length = len(v)
        if "minLength" in s and length < s["minLength"]:
            out.append(_err(path, "minLength", s["minLength"], length))
        if "maxLength" in s and length > s["maxLength"]:
            out.append(_err(path, "maxLength", s["maxLength"], length))
        if "pattern" in s and not _compile(s["pattern"]).search(v):
            out.append(_err(path, "pattern", s["pattern"], v))

    def _array(self, s, v, path, out, depth):
        if "minItems" in s and len(v) < s["minItems"]:
            out.append(_err(path, "minItems", s["minItems"], len(v)))
        if "maxItems" in s and len(v) > s["maxItems"]:
            out.append(_err(path, "maxItems", s["maxItems"], len(v)))
        if s.get("uniqueItems"):
            for i in range(len(v)):
                if any(json_equal(v[i], v[j]) for j in range(i)):
                    out.append(_err(path, "uniqueItems", "unique items", "duplicate items"))
                    break
        prefix = s.get("prefixItems", [])
        for i, sub in enumerate(prefix[: len(v)]):
            self._validate(sub, v[i], path + [i], out, depth + 1)
        if "items" in s:
            for i in range(len(prefix), len(v)):
                self._validate(s["items"], v[i], path + [i], out, depth + 1)
        if "contains" in s:
            n = sum(1 for item in v if self.is_valid(s["contains"], item, path, depth + 1))
            lo = s.get("minContains", 1)
            if n < lo:
                out.append(_err(path, "contains", f"at least {lo} matching items", f"{n} matching items"))
            if "maxContains" in s and n > s["maxContains"]:
                out.append(_err(path, "maxContains", s["maxContains"], n))

    def _object(self, s, v, path, out, depth):
        if "minProperties" in s and len(v) < s["minProperties"]:
            out.append(_err(path, "minProperties", s["minProperties"], len(v)))
        if "maxProperties" in s and len(v) > s["maxProperties"]:
            out.append(_err(path, "maxProperties", s["maxProperties"], len(v)))
        for key in s.get("required", ()):
            if key not in v:
                out.append(_err(path + [key], "required", "present", "missing"))
        for key, deps in s.get("dependentRequired", {}).items():
            if key in v:
                for d in deps:
                    if d not in v:
                        out.append(_err(path + [d], "dependentRequired", "present", "missing"))
        for key, sub in s.get("dependentSchemas", {}).items():
            if key in v:
                self._validate(sub, v, path, out, depth + 1)
        props = s.get("properties", {})
        pats = [(_compile(p), sub) for p, sub in s.get("patternProperties", {}).items()]
        for key, val in v.items():
            matched = False
            if key in props:
                matched = True
                self._validate(props[key], val, path + [key], out, depth + 1)
            for rx, sub in pats:
                if rx.search(key):
                    matched = True
                    self._validate(sub, val, path + [key], out, depth + 1)
            if not matched and "additionalProperties" in s:
                ap = s["additionalProperties"]
                if ap is False:
                    out.append(_err(path + [key], "additionalProperties", "no additional properties", "present"))
                else:
                    self._validate(ap, val, path + [key], out, depth + 1)
            if "propertyNames" in s and not self.is_valid(s["propertyNames"], key, path + [key], depth + 1):
                out.append(_err(path + [key], "propertyNames", "valid property name", key))


_RULE_ORDER = {
    r: i
    for i, r in enumerate(
        ["required", "type", "enum", "const", "pattern", "minLength", "maxLength", "minimum", "maximum",
         "exclusiveMinimum", "exclusiveMaximum", "multipleOf"]
    )
}


def _err(path, rule, expected, actual):
    return {"path": _pointer(path), "rule": rule, "expected": expected, "actual": actual}


def type_name(v):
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


def type_matches(t, v):
    actual = type_name(v)
    if t == actual:
        return True
    return t == "number" and actual == "integer"


def json_equal(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if _is_num(a) and _is_num(b):
        return a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(json_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(json_equal(a[k], b[k]) for k in a)
    return type(a) is type(b) and a == b
