#!/usr/bin/env python3
"""synth_configs: merge layered YAML/JSON inputs into a canonical experiment spec."""

import csv
import io
import json
import math
import os
import re
import sys

import yaml

# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class SynthError(Exception):
    def __init__(self, code, message, path=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.path = path


def fail(code, message, path=None):
    raise SynthError(code, message, path)


# ---------------------------------------------------------------------------
# CLI parsing
# ---------------------------------------------------------------------------

KNOWN_FLAGS = ("base", "overrides", "fragments", "flags", "env", "out")
OPTIONAL_FLAGS = ("manifest", "schema", "hardware")
NO_DUPLICATES = ("out", "manifest", "schema", "hardware")


def parse_args(argv):
    values = {}
    i = 0
    while i < len(argv):
        arg = argv[i]
        if not arg.startswith("--"):
            fail("INVALID_INPUT", f"unexpected argument or subcommand: {arg!r}")
        name = arg[2:]
        value = None
        if "=" in name:
            name, value = name.split("=", 1)
        if name not in KNOWN_FLAGS and name not in OPTIONAL_FLAGS:
            fail("INVALID_INPUT", f"unknown flag: --{name}")
        if value is None:
            if i + 1 >= len(argv):
                fail("INVALID_INPUT", f"flag --{name} requires a value")
            value = argv[i + 1]
            i += 2
        else:
            i += 1
        if name in values and name in NO_DUPLICATES:
            fail("INVALID_INPUT", f"flag --{name} specified more than once")
        values[name] = value
    for name in KNOWN_FLAGS + OPTIONAL_FLAGS:
        if name not in values:
            if name in OPTIONAL_FLAGS:
                continue
            fail("INVALID_INPUT", f"missing required flag --{name}")
        if values[name] == "":
            fail("INVALID_INPUT", f"flag --{name} requires a non-empty value")
    return values


# ---------------------------------------------------------------------------
# YAML loading (JSON-compatible types only, duplicate keys rejected)
# ---------------------------------------------------------------------------


class StrictLoader(yaml.SafeLoader):
    pass


# Restrict implicit resolution to JSON-like scalars: null, true/false, ints, floats.
StrictLoader.yaml_implicit_resolvers = {}
StrictLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool",
    re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
    list("tTfF"),
)
StrictLoader.add_implicit_resolver(
    "tag:yaml.org,2002:null",
    re.compile(r"^(?:~|null|Null|NULL|)$"),
    ["~", "n", "N", ""],
)
StrictLoader.add_implicit_resolver(
    "tag:yaml.org,2002:int",
    re.compile(r"^(?:[-+]?(?:0|[1-9][0-9]*)|0x[0-9a-fA-F]+|0o[0-7]+)$"),
    list("-+0123456789"),
)
StrictLoader.add_implicit_resolver(
    "tag:yaml.org,2002:float",
    re.compile(
        r"^(?:[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?"
        r"|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$"
    ),
    list("-+0123456789."),
)
StrictLoader.add_implicit_resolver(
    "tag:yaml.org,2002:merge", re.compile(r"^(?:<<)$"), ["<"]
)


def _construct_int(loader, node):
    value = loader.construct_scalar(node)
    text = value.replace("_", "")
    sign = 1
    if text[:1] in "+-":
        if text[0] == "-":
            sign = -1
        text = text[1:]
    if text.startswith("0x"):
        return sign * int(text[2:], 16)
    if text.startswith("0o"):
        return sign * int(text[2:], 8)
    return sign * int(text)


def _construct_bool(loader, node):
    return loader.construct_scalar(node).lower() == "true"


def _construct_as_string(loader, node):
    return loader.construct_scalar(node)


def _construct_mapping(loader, node, deep=False):
    if isinstance(node, yaml.MappingNode):
        seen = set()
        for key_node, _ in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                continue
            key = loader.construct_object(key_node, deep=True)
            hkey = _hashable_key(key)
            if hkey in seen:
                raise yaml.constructor.ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    f"found duplicate key {key!r}",
                    key_node.start_mark,
                )
            seen.add(hkey)
    loader.flatten_mapping(node)
    mapping = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=True)
        if isinstance(key, (dict, list)):
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                "found unsupported complex key",
                key_node.start_mark,
            )
        mapping[_key_to_str(key)] = loader.construct_object(value_node, deep=deep)
    return mapping


def _hashable_key(key):
    if isinstance(key, (dict, list)):
        return ("complex", json.dumps(key, sort_keys=True, default=str))
    return _key_to_str(key)


def _key_to_str(key):
    if isinstance(key, str):
        return key
    if key is None:
        return "null"
    if isinstance(key, bool):
        return "true" if key else "false"
    return str(key)


def _construct_yaml_map(loader, node):
    data = {}
    yield data
    data.update(_construct_mapping(loader, node, deep=True))


StrictLoader.add_constructor("tag:yaml.org,2002:int", _construct_int)
StrictLoader.add_constructor("tag:yaml.org,2002:bool", _construct_bool)
StrictLoader.add_constructor("tag:yaml.org,2002:timestamp", _construct_as_string)
StrictLoader.add_constructor("tag:yaml.org,2002:map", _construct_yaml_map)
StrictLoader.construct_mapping = _construct_mapping


def _check_json_types(value, label):
    if value is None or isinstance(value, (bool, int, str)):
        return
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            fail("PARSE_ERROR", f"{label}: non-finite numbers are not supported", label)
        return
    if isinstance(value, list):
        for v in value:
            _check_json_types(v, label)
        return
    if isinstance(value, dict):
        for v in value.values():
            _check_json_types(v, label)
        return
    fail("PARSE_ERROR", f"{label}: unsupported value type {type(value).__name__}", label)


def _read_text(path, label):
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        fail("MISSING_FILE", f"{label}: cannot read {path}: {exc.strerror or exc}", label)
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        fail("PARSE_ERROR", f"{label}: file is not valid UTF-8", label)


def load_yaml(path, label):
    text = _read_text(path, label)
    try:
        docs = list(yaml.load_all(text, Loader=StrictLoader))
    except yaml.YAMLError as exc:
        detail = " ".join(str(exc).split())
        fail("PARSE_ERROR", f"{label}: invalid YAML: {detail}", label)
    except (ValueError, TypeError, RecursionError) as exc:
        fail("PARSE_ERROR", f"{label}: invalid YAML: {exc}", label)
    if len(docs) > 1:
        fail("PARSE_ERROR", f"{label}: multiple YAML documents are not supported", label)
    data = docs[0] if docs else None
    _check_json_types(data, label)
    return data


def _reject_duplicates(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise ValueError(f"duplicate key {k!r}")
        obj[k] = v
    return obj


def _reject_constant(name):
    raise ValueError(f"invalid numeric constant {name}")


def load_flags(path, label):
    if not os.path.exists(path):
        return None
    if os.path.isdir(path):
        fail("PARSE_ERROR", f"{label}: path is a directory")
    text = _read_text(path, label)
    if text.strip() == "":
        return None
    try:
        data = json.loads(
            text,
            object_pairs_hook=_reject_duplicates,
            parse_constant=_reject_constant,
        )
    except ValueError as exc:
        fail("PARSE_ERROR", f"{label}: invalid JSON: {exc}", label)
    if not isinstance(data, dict):
        fail("PARSE_ERROR", f"{label}: top-level value must be a JSON object", label)
    return data


def load_env(path):
    """Parse KEY=VALUE lines; blank lines and # comments are ignored."""
    if not os.path.isfile(path):
        fail("MISSING_FILE", f"env.list not found: {path}")
    text = _read_text(path, "env.list")
    env = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        env[key.strip()] = value
    return env


# ---------------------------------------------------------------------------
# Fragments
# ---------------------------------------------------------------------------

FRAGMENT_RE = re.compile(r"^\{\{\s*fragment:(.*?)\s*\}\}$", re.S)
FRAGMENT_NAME_RE = re.compile(r"^[a-z0-9_]+$")
# Pointers where a fragment must not evaluate to an array (objects required).
OBJECT_POSITIONS = ("", "/training", "/resources")


class FragmentResolver:
    def __init__(self, fragments_dir, shared=None, prefix=""):
        self.dir = fragments_dir
        if shared is not None:
            self.cache = shared.cache
            self.meta = shared.meta
        else:
            self.cache = {}
            self.meta = self._load_meta()
        self.prefix = prefix
        self.warned = set()
        self.warnings = []
        # (json-pointer, warning text) pairs for pointer-ordered output
        self.entries = []

    def _load_meta(self):
        path = os.path.join(self.dir, "meta.yaml")
        if not os.path.isfile(path):
            return {}
        data = load_yaml(path, "fragments/meta.yaml")
        if data is None:
            return {}
        if not isinstance(data, dict):
            fail("PARSE_ERROR", "fragments/meta.yaml: top-level value must be a mapping")
        return data

    def _load(self, name):
        if name not in self.cache:
            path = os.path.join(self.dir, name + ".yaml")
            if not os.path.isfile(path):
                fail("UNKNOWN_FRAGMENT", f"fragment {name!r} not found: {path}", f"fragments/{name}.yaml")
            data = load_yaml(path, f"fragments/{name}.yaml")
            if isinstance(data, dict):
                data = {k: v for k, v in data.items() if k != "_meta"}
            self.cache[name] = data
        return self.cache[name]

    def _note_use(self, name, ptr):
        if name in self.warned:
            return
        self.warned.add(name)
        entry = self.meta.get(name)
        if isinstance(entry, dict) and "deprecated_reason" in entry:
            reason = entry["deprecated_reason"]
            if not isinstance(reason, str):
                reason = json.dumps(reason, ensure_ascii=False)
            text = f"FRAGMENT_DEPRECATED {self.prefix}{name} {reason}".rstrip()
            self.warnings.append(text)
            self.entries.append((ptr, text))

    def expand(self, value, ptr="", stack=()):
        if isinstance(value, dict):
            return {
                k: self.expand(v, join_pointer(ptr, k), stack) for k, v in value.items()
            }
        if isinstance(value, list):
            return [
                self.expand(v, f"{ptr}/{i}", stack) for i, v in enumerate(value)
            ]
        if isinstance(value, str):
            m = FRAGMENT_RE.match(value)
            if m is None:
                if "{{fragment:" in value or "{{ fragment:" in value:
                    fail("INVALID_TEMPLATE", f"malformed fragment placeholder at {ptr or '/'}: {value!r}", ptr)
                return value
            name = m.group(1)
            if not FRAGMENT_NAME_RE.match(name):
                fail("INVALID_TEMPLATE", f"invalid fragment name {name!r} at {ptr or '/'}", ptr)
            if name in stack:
                cycle = list(stack[stack.index(name):]) + [name]
                fail("FRAGMENT_CYCLE", "fragment cycle detected: " + " -> ".join(cycle), ptr)
            content = self._load(name)
            self._note_use(name, ptr)
            result = self.expand(content, ptr, stack + (name,))
            if isinstance(result, list) and ptr in OBJECT_POSITIONS:
                fail(
                    "INVALID_TEMPLATE",
                    f"fragment {name!r} evaluates to an array where an object is required at {ptr or '/'}",
                    ptr,
                )
            return result
        return value


# ---------------------------------------------------------------------------
# Environment interpolation
# ---------------------------------------------------------------------------

ENV_TOKEN_RE = re.compile(r"\$\{([^}]*)\}")


def interpolate(value, env, ptr=""):
    if isinstance(value, dict):
        return {k: interpolate(v, env, join_pointer(ptr, k)) for k, v in value.items()}
    if isinstance(value, list):
        return [interpolate(v, env, f"{ptr}/{i}") for i, v in enumerate(value)]
    if isinstance(value, str):
        def repl(m):
            var = m.group(1)
            if var not in env:
                fail("UNKNOWN_ENV_VAR", f"{var} is not defined", ptr)
            return env[var]
        return ENV_TOKEN_RE.sub(repl, value)
    return value


# ---------------------------------------------------------------------------
# Merging
# ---------------------------------------------------------------------------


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


def pointer_escape(token):
    return token.replace("~", "~0").replace("/", "~1")


def join_pointer(ptr, key):
    return f"{ptr}/{pointer_escape(key)}"


class Merger:
    def __init__(self, prefix=""):
        self.prefix = prefix
        self.entries = []
        self.value = None
        self.has_value = False
        # JSON pointer -> name of layer that last set the value at that pointer
        self.origin = {}
        self.warnings = []

    def _set_origin(self, ptr, value, source):
        # Drop stale provenance below ptr, then record the new subtree.
        prefix = ptr + "/"
        for key in [k for k in self.origin if k.startswith(prefix)]:
            del self.origin[key]
        self._record(ptr, value, source)

    def _record(self, ptr, value, source):
        self.origin[ptr] = source
        if isinstance(value, dict):
            for k, v in value.items():
                self._record(join_pointer(ptr, k), v, source)

    def _conflict(self, ptr, old, new, source):
        if json_type(old) != json_type(new):
            loser = self.origin.get(ptr, "unknown")
            text = f"CONFLICT {self.prefix}{ptr or '/'} {loser} -> {source}"
            self.warnings.append(text)
            self.entries.append((ptr, text))

    def apply(self, layer, source):
        if not self.has_value:
            self.value = _deep_copy(layer)
            self.has_value = True
            self._set_origin("", layer, source)
            return
        self.value = self._merge("", self.value, layer, source)

    def _merge(self, ptr, old, new, source):
        if isinstance(old, dict) and isinstance(new, dict):
            result = dict(old)
            for key, nv in new.items():
                child = join_pointer(ptr, key)
                if key in result:
                    result[key] = self._merge(child, result[key], nv, source)
                else:
                    result[key] = _deep_copy(nv)
                    self._set_origin(child, nv, source)
            return result
        self._conflict(ptr, old, new, source)
        self._set_origin(ptr, new, source)
        return _deep_copy(new)


def _deep_copy(value):
    if isinstance(value, dict):
        return {k: _deep_copy(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_deep_copy(v) for v in value]
    return value


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

REQUIRED_SECTIONS = ("experiment_name", "training", "resources")


def is_positive_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def validate(spec):
    if not isinstance(spec, dict):
        fail(
            "INVALID_STRUCTURE",
            f"merged document must be an object, got {json_type(spec)}",
        )
    for key in REQUIRED_SECTIONS:
        if key not in spec:
            fail("MISSING_KEY", f"{key} is required", "/" + key)

    name = spec["experiment_name"]
    if not isinstance(name, str):
        fail("INVALID_VALUE", "experiment_name must be a non-empty string", "/experiment_name")
    if name.strip() == "":
        fail("MISSING_KEY", "experiment_name must contain non-whitespace characters", "/experiment_name")

    if not isinstance(spec["training"], dict):
        fail("INVALID_VALUE", "training must be an object", "/training")

    resources = spec["resources"]
    if not isinstance(resources, dict):
        fail("INVALID_VALUE", "resources must be an object", "/resources")

    if "world_size" in resources and not is_positive_int(resources["world_size"]):
        fail("INVALID_VALUE", "resources.world_size must be a positive integer", "/resources/world_size")

    has_acc = "accelerators" in resources
    has_profile = "profile" in resources
    if not has_acc and not has_profile:
        fail(
            "MISSING_KEY",
            "resources must include either accelerators (array) or profile (string)",
            "/resources",
        )
    if has_profile and not isinstance(resources["profile"], str):
        fail("INVALID_VALUE", "resources.profile must be a string", "/resources/profile")
    if has_acc:
        accs = resources["accelerators"]
        if not isinstance(accs, list):
            fail("INVALID_VALUE", "resources.accelerators must be an array", "/resources/accelerators")
        for idx, acc in enumerate(accs):
            where = f"resources.accelerators[{idx}]"
            if not isinstance(acc, dict):
                fail("INVALID_VALUE", f"{where} must be an object")
            if not isinstance(acc.get("type"), str):
                fail("INVALID_VALUE", f"{where}.type must be a string")
            if not is_positive_int(acc.get("count")):
                fail("INVALID_VALUE", f"{where}.count must be a positive integer")


# ---------------------------------------------------------------------------
# JSON Schema (Draft 7) validation
# ---------------------------------------------------------------------------


class MultiError(SynthError):
    """Several blocking violations for one run: items are (code, message, path)."""

    def __init__(self, items):
        super().__init__(items[0][0], items[0][1], items[0][2])
        self.items = items


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _is_integer(v):
    if isinstance(v, bool):
        return False
    if isinstance(v, int):
        return True
    return isinstance(v, float) and v.is_integer()


_TYPE_CHECKS = {
    "null": lambda v: v is None,
    "boolean": lambda v: isinstance(v, bool),
    "integer": _is_integer,
    "number": _is_number,
    "string": lambda v: isinstance(v, str),
    "array": lambda v: isinstance(v, list),
    "object": lambda v: isinstance(v, dict),
}


def _json_equal(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if _is_number(a) and _is_number(b):
        return a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_json_equal(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_json_equal(x, y) for x, y in zip(a, b))
    return type(a) is type(b) and a == b


def _short(v):
    text = json.dumps(v, ensure_ascii=False, sort_keys=True)
    return text if len(text) <= 80 else text[:77] + "..."


def _unescape_token(tok):
    return tok.replace("~1", "/").replace("~0", "~")


class SchemaValidator:
    def __init__(self, schema):
        self.root = schema

    def _resolve_ref(self, ref):
        if not ref.startswith("#"):
            fail("PARSE_ERROR", f"schema.json: unsupported $ref {ref!r}", "schema.json")
        from urllib.parse import unquote
        frag = unquote(ref[1:])
        node = self.root
        if frag == "":
            return node
        if not frag.startswith("/"):
            fail("PARSE_ERROR", f"schema.json: unsupported $ref {ref!r}", "schema.json")
        for tok in frag[1:].split("/"):
            tok = _unescape_token(tok)
            if isinstance(node, dict) and tok in node:
                node = node[tok]
            elif isinstance(node, list) and tok.isdigit() and int(tok) < len(node):
                node = node[int(tok)]
            else:
                fail("PARSE_ERROR", f"schema.json: unresolvable $ref {ref!r}", "schema.json")
        return node

    def errors(self, instance):
        out = []
        self._validate(instance, self.root, "", out, 0)
        return out

    def _ok(self, instance, schema, depth):
        tmp = []
        self._validate(instance, schema, "", tmp, depth)
        return not tmp

    def _validate(self, inst, schema, ptr, out, depth):
        if depth > 200:
            fail("PARSE_ERROR", "schema.json: $ref recursion too deep", "schema.json")
        if schema is True:
            return
        if schema is False:
            out.append((f"{_short(inst)} is not allowed by the schema", ptr))
            return
        if not isinstance(schema, dict):
            return
        if "$ref" in schema:
            # Draft 7: $ref siblings are ignored.
            self._validate(inst, self._resolve_ref(schema["$ref"]), ptr, out, depth + 1)
            return
        d = depth + 1

        if "type" in schema:
            types = schema["type"]
            tlist = types if isinstance(types, list) else [types]
            if not any(_TYPE_CHECKS.get(t, lambda v: False)(inst) for t in tlist):
                expected = " or ".join(str(t) for t in tlist)
                out.append((f"{_short(inst)} is not of type {expected}", ptr))
        if "enum" in schema and isinstance(schema["enum"], list):
            if not any(_json_equal(inst, e) for e in schema["enum"]):
                out.append((f"{_short(inst)} is not one of {_short(schema['enum'])}", ptr))
        if "const" in schema and not _json_equal(inst, schema["const"]):
            out.append((f"{_short(schema['const'])} was expected", ptr))

        if _is_number(inst):
            if _is_number(schema.get("minimum")) and inst < schema["minimum"]:
                out.append((f"{inst} is less than the minimum of {schema['minimum']}", ptr))
            if _is_number(schema.get("maximum")) and inst > schema["maximum"]:
                out.append((f"{inst} is greater than the maximum of {schema['maximum']}", ptr))
            if _is_number(schema.get("exclusiveMinimum")) and inst <= schema["exclusiveMinimum"]:
                out.append((f"{inst} is less than or equal to the minimum of {schema['exclusiveMinimum']}", ptr))
            if _is_number(schema.get("exclusiveMaximum")) and inst >= schema["exclusiveMaximum"]:
                out.append((f"{inst} is greater than or equal to the maximum of {schema['exclusiveMaximum']}", ptr))
            mo = schema.get("multipleOf")
            if _is_number(mo) and mo > 0:
                q = inst / mo
                if not (isinstance(inst, int) and isinstance(mo, int) and inst % mo == 0) and not (
                    math.isfinite(q) and abs(q - round(q)) < 1e-9
                ):
                    out.append((f"{inst} is not a multiple of {mo}", ptr))

        if isinstance(inst, str):
            if isinstance(schema.get("minLength"), int) and len(inst) < schema["minLength"]:
                out.append((f"{_short(inst)} is too short", ptr))
            if isinstance(schema.get("maxLength"), int) and len(inst) > schema["maxLength"]:
                out.append((f"{_short(inst)} is too long", ptr))
            if isinstance(schema.get("pattern"), str):
                try:
                    if re.search(schema["pattern"], inst) is None:
                        out.append((f"{_short(inst)} does not match {_short(schema['pattern'])}", ptr))
                except re.error:
                    fail("PARSE_ERROR", f"schema.json: invalid pattern {schema['pattern']!r}", "schema.json")

        if isinstance(inst, list):
            items = schema.get("items")
            if isinstance(items, list):
                for i, (v, s) in enumerate(zip(inst, items)):
                    self._validate(v, s, f"{ptr}/{i}", out, d)
                if "additionalItems" in schema and len(inst) > len(items):
                    for i in range(len(items), len(inst)):
                        self._validate(inst[i], schema["additionalItems"], f"{ptr}/{i}", out, d)
            elif items is not None:
                for i, v in enumerate(inst):
                    self._validate(v, items, f"{ptr}/{i}", out, d)
            if isinstance(schema.get("minItems"), int) and len(inst) < schema["minItems"]:
                out.append((f"{_short(inst)} is too short", ptr))
            if isinstance(schema.get("maxItems"), int) and len(inst) > schema["maxItems"]:
                out.append((f"{_short(inst)} is too long", ptr))
            if schema.get("uniqueItems") is True:
                for i in range(len(inst)):
                    if any(_json_equal(inst[i], inst[j]) for j in range(i)):
                        out.append((f"{_short(inst)} has non-unique elements", ptr))
                        break
            if "contains" in schema and not any(self._ok(v, schema["contains"], d) for v in inst):
                out.append((f"{_short(inst)} does not contain items matching the given schema", ptr))

        if isinstance(inst, dict):
            for key in schema.get("required", []) if isinstance(schema.get("required"), list) else []:
                if key not in inst:
                    out.append((f"{key!r} is a required property", ptr))
            props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
            pprops = schema.get("patternProperties") if isinstance(schema.get("patternProperties"), dict) else {}
            for key, val in inst.items():
                child = join_pointer(ptr, key)
                matched = False
                if key in props:
                    matched = True
                    self._validate(val, props[key], child, out, d)
                for pat, sub in pprops.items():
                    if re.search(pat, key):
                        matched = True
                        self._validate(val, sub, child, out, d)
                if not matched and "additionalProperties" in schema:
                    ap = schema["additionalProperties"]
                    if ap is False:
                        out.append((f"Additional properties are not allowed ({key!r} was unexpected)", child))
                    else:
                        self._validate(val, ap, child, out, d)
            if isinstance(schema.get("minProperties"), int) and len(inst) < schema["minProperties"]:
                out.append((f"{_short(inst)} does not have enough properties", ptr))
            if isinstance(schema.get("maxProperties"), int) and len(inst) > schema["maxProperties"]:
                out.append((f"{_short(inst)} has too many properties", ptr))
            if "propertyNames" in schema:
                for key in inst:
                    if not self._ok(key, schema["propertyNames"], d):
                        out.append((f"property name {key!r} is invalid", ptr))
            deps = schema.get("dependencies")
            if isinstance(deps, dict):
                for key, dep in deps.items():
                    if key not in inst:
                        continue
                    if isinstance(dep, list):
                        for k in dep:
                            if k not in inst:
                                out.append((f"{k!r} is a dependency of {key!r}", ptr))
                    else:
                        self._validate(inst, dep, ptr, out, d)

        if isinstance(schema.get("allOf"), list):
            for sub in schema["allOf"]:
                self._validate(inst, sub, ptr, out, d)
        if isinstance(schema.get("anyOf"), list):
            if not any(self._ok(inst, sub, d) for sub in schema["anyOf"]):
                out.append((f"{_short(inst)} is not valid under any of the given schemas", ptr))
        if isinstance(schema.get("oneOf"), list):
            n = sum(1 for sub in schema["oneOf"] if self._ok(inst, sub, d))
            if n == 0:
                out.append((f"{_short(inst)} is not valid under any of the given schemas", ptr))
            elif n > 1:
                out.append((f"{_short(inst)} is valid under more than one of the given schemas", ptr))
        if "not" in schema and self._ok(inst, schema["not"], d):
            out.append((f"{_short(inst)} should not be valid under {_short(schema['not'])}", ptr))
        if "if" in schema:
            if self._ok(inst, schema["if"], d):
                if "then" in schema:
                    self._validate(inst, schema["then"], ptr, out, d)
            elif "else" in schema:
                self._validate(inst, schema["else"], ptr, out, d)


def load_schema(path):
    if not os.path.isfile(path):
        fail("MISSING_FILE", f"schema file not found: {path}", "schema.json")
    text = _read_text(path, "schema.json")
    try:
        data = json.loads(text, parse_constant=_reject_constant)
    except ValueError as exc:
        fail("PARSE_ERROR", f"schema.json: invalid JSON: {exc}", "schema.json")
    if not isinstance(data, (dict, bool)):
        fail("PARSE_ERROR", "schema.json: schema must be an object or boolean", "schema.json")
    return SchemaValidator(data)


# ---------------------------------------------------------------------------
# Hardware profiles
# ---------------------------------------------------------------------------


def load_hardware(path):
    if not os.path.isfile(path):
        fail("MISSING_FILE", f"hardware file not found: {path}", "hardware.yaml")
    data = load_yaml(path, "hardware.yaml")
    if data is None:
        data = {}
    if not isinstance(data, dict):
        fail("PARSE_ERROR", "hardware.yaml: top-level value must be a mapping", "hardware.yaml")
    default = data.get("default_profile")
    if default is not None and not isinstance(default, str):
        fail("PARSE_ERROR", "hardware.yaml: default_profile must be a string", "hardware.yaml")
    profiles = {}
    for name, entry in data.items():
        if name == "default_profile":
            continue
        if not isinstance(entry, dict):
            fail("PARSE_ERROR", f"hardware.yaml: profile {name!r} must be a mapping", "hardware.yaml")
        if "defaults" in entry and entry["defaults"] is not None and not isinstance(entry["defaults"], dict):
            fail("PARSE_ERROR", f"hardware.yaml: {name}.defaults must be a mapping", "hardware.yaml")
        if "constraints" in entry and entry["constraints"] is not None and not isinstance(entry["constraints"], dict):
            fail("PARSE_ERROR", f"hardware.yaml: {name}.constraints must be a mapping", "hardware.yaml")
        profiles[name] = entry
    return {"default_profile": default, "profiles": profiles}


def resolve_profile(spec, hardware, env):
    """Return (profile_name, profile_entry, injected) or (None, None, False) to skip."""
    if not isinstance(spec, dict):
        return None, None, False
    resources = spec.get("resources")
    if resources is not None and not isinstance(resources, dict):
        return None, None, False
    profile = resources.get("profile") if resources else None
    injected = False
    if profile is None:
        profile = hardware["default_profile"]
        if profile is None:
            fail("UNKNOWN_PROFILE", "resources.profile is not set and hardware.yaml has no default_profile",
                 "/resources/profile")
        injected = True
    if not isinstance(profile, str):
        return None, None, False  # structural validation reports this
    profile = interpolate(profile, env, "/resources/profile")
    entry = hardware["profiles"].get(profile)
    if entry is None:
        fail("UNKNOWN_PROFILE", f"hardware profile {profile!r} is not defined", "/resources/profile")
    return profile, entry, injected


def _num(v):
    return _is_number(v)


def check_constraints(spec, name, entry):
    resources = spec.get("resources") if isinstance(spec, dict) else None
    if not isinstance(resources, dict):
        return []
    rules = []
    if "max_world_size" in entry:
        rules.append(("max_world_size", entry["max_world_size"]))
    constraints = entry.get("constraints") or {}
    for key in sorted(constraints):
        rules.append((key, constraints[key]))
    problems = []
    seen = set()
    for key, limit in rules:
        if not _num(limit) or (key, limit) in seen:
            continue
        seen.add((key, limit))
        if key.endswith("_multiple_of"):
            field, kind = key[: -len("_multiple_of")], "multiple"
        elif key.startswith("max_"):
            field, kind = key[4:], "max"
        elif key.startswith("min_"):
            field, kind = key[4:], "min"
        else:
            continue
        if field not in resources or not _num(resources[field]):
            continue
        value = resources[field]
        ptr = join_pointer("/resources", field)
        if kind == "max" and value > limit:
            problems.append(("HARDWARE_CONSTRAINT",
                             f"resources.{field}={value} exceeds {key}={limit} of profile {name!r}", ptr))
        elif kind == "min" and value < limit:
            problems.append(("HARDWARE_CONSTRAINT",
                             f"resources.{field}={value} is below {key}={limit} of profile {name!r}", ptr))
        elif kind == "multiple" and limit != 0 and value % limit != 0:
            problems.append(("HARDWARE_CONSTRAINT",
                             f"resources.{field}={value} is not a multiple of {limit} ({key} of profile {name!r})",
                             ptr))
    return problems


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def run(argv):
    args = parse_args(argv)
    if "manifest" in args:
        return run_manifest(args)

    base_path = args["base"]
    overrides_dir = args["overrides"]
    out_dir = args["out"]

    if not os.path.isfile(base_path):
        fail("MISSING_FILE", f"base file not found or unreadable: {base_path}")
    if not os.path.isdir(overrides_dir):
        fail("MISSING_FILE", f"overrides directory not found: {overrides_dir}")
    defaults_path = os.path.join(overrides_dir, "defaults.yaml")
    if not os.path.isfile(defaults_path):
        fail("MISSING_FILE", f"overrides/defaults.yaml not found: {defaults_path}")
    run_path = os.path.join(overrides_dir, "run.yaml")

    base = load_yaml(base_path, "base.yaml")
    defaults = load_yaml(defaults_path, "defaults.yaml")
    run_layer = None
    if os.path.exists(run_path):
        if not os.path.isfile(run_path):
            fail("PARSE_ERROR", "run.yaml: path is not a regular file")
        run_layer = load_yaml(run_path, "run.yaml")
    flags = load_flags(args["flags"], "flags.json")
    env = load_env(args["env"])

    fragments_dir = args["fragments"]
    if not os.path.isdir(fragments_dir):
        fail("MISSING_FILE", f"fragments directory not found: {fragments_dir}")
    resolver = FragmentResolver(fragments_dir)
    base = resolver.expand(base)
    defaults = resolver.expand(defaults)
    run_layer = resolver.expand(run_layer)
    flags = resolver.expand(flags)

    merger = Merger()
    for layer, source in (
        (base, "base.yaml"),
        (defaults, "defaults.yaml"),
        (run_layer, "run.yaml"),
        (flags, "flags.json"),
    ):
        # Empty documents (null) and absent files contribute nothing.
        if layer is None:
            continue
        merger.apply(layer, source)

    spec = merger.value if merger.has_value else None
    if spec is None:
        spec = {}

    # Defaults injection: fill missing required top-level sections.
    if isinstance(spec, dict) and isinstance(defaults, dict):
        for key in REQUIRED_SECTIONS:
            if key not in spec and key in defaults:
                spec[key] = _deep_copy(defaults[key])

    spec = interpolate(spec, env)
    validate(spec)

    if not os.path.isdir(out_dir):
        fail("INVALID_INPUT", f"output directory does not exist: {out_dir}")

    spec_text = json.dumps(
        spec, sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False
    ) + "\n"
    warnings_text = "".join(w + "\n" for w in resolver.warnings + merger.warnings)

    spec_path = os.path.join(out_dir, "final_spec.json")
    warn_path = os.path.join(out_dir, "warnings.txt")
    try:
        with open(spec_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(spec_text)
        with open(warn_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(warnings_text)
    except OSError as exc:
        for p in (spec_path, warn_path):
            try:
                os.remove(p)
            except OSError:
                pass
        fail("INVALID_INPUT", f"cannot write outputs to {out_dir}: {exc}")
    return 0


# ---------------------------------------------------------------------------
# Manifest mode (Part 3)
# ---------------------------------------------------------------------------

MANIFEST_REQUIRED = ("run_id", "override_path")
RUN_ID_RE = re.compile(r"^[a-zA-Z0-9_-]+$")


def _resolve(manifest_dir, rel):
    return rel if os.path.isabs(rel) else os.path.join(manifest_dir, rel)


def parse_manifest(path):
    """Return list of run dicts; raise INVALID_MANIFEST on structural problems."""
    if not os.path.isfile(path):
        fail("INVALID_MANIFEST", f"manifest not found: {path}")
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
        text = raw.decode("utf-8-sig")
    except OSError as exc:
        fail("INVALID_MANIFEST", f"cannot read manifest {path}: {exc.strerror or exc}")
    except UnicodeDecodeError:
        fail("INVALID_MANIFEST", "manifest is not valid UTF-8")
    try:
        rows = list(csv.reader(io.StringIO(text, newline=""), strict=True))
    except csv.Error as exc:
        fail("INVALID_MANIFEST", f"manifest is not valid CSV: {exc}")

    def is_skipped(row):
        if not row or all(c.strip() == "" for c in row):
            return True
        return row[0].lstrip().startswith("#")

    rows = [r for r in rows if not is_skipped(r)]
    if not rows:
        fail("INVALID_MANIFEST", "manifest is missing a header row")
    header = [h.strip() for h in rows[0]]
    for col in MANIFEST_REQUIRED:
        if col not in header:
            fail("INVALID_MANIFEST", f"manifest header is missing required column {col!r}")
    if len(set(header)) != len(header):
        fail("INVALID_MANIFEST", "manifest header contains duplicate columns")
    index = {name: i for i, name in enumerate(header)}

    def cell(row, name):
        i = index.get(name)
        if i is None or i >= len(row):
            return ""
        return row[i]

    runs = []
    seen = set()
    manifest_dir = os.path.dirname(os.path.abspath(path))
    for lineno, row in enumerate(rows[1:], start=2):
        if len(row) > len(header):
            fail("INVALID_MANIFEST", f"manifest row {lineno} has more fields than the header")
        run_id = cell(row, "run_id")
        if run_id == "":
            fail("INVALID_MANIFEST", f"manifest row {lineno}: run_id must be non-empty")
        if not RUN_ID_RE.match(run_id):
            fail("INVALID_MANIFEST", f"manifest row {lineno}: invalid run_id {run_id!r}")
        if run_id in seen:
            fail("INVALID_MANIFEST", f"duplicate run_id {run_id!r}")
        seen.add(run_id)
        override = cell(row, "override_path").strip()
        if override == "":
            fail("INVALID_MANIFEST", f"manifest row {lineno}: override_path must be non-empty")
        flags = cell(row, "flags_path").strip()
        notes = cell(row, "notes")
        runs.append({
            "run_id": run_id,
            "override": override,
            "override_abs": _resolve(manifest_dir, override),
            "flags": flags or None,
            "flags_abs": _resolve(manifest_dir, flags) if flags else None,
            "notes": notes if notes != "" else None,
        })
    return runs


def _require_file(abs_path, label):
    if not os.path.isfile(abs_path):
        what = "is not a file" if os.path.exists(abs_path) else "not found"
        fail("MISSING_FILE", f"{label} {what}", label)


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def _write(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def synthesize_run(entry, shared):
    """Process one run. Returns (spec, entries) or raises SynthError.

    `entries` (pointer, warning) collected so far are exposed through the
    `partial` attribute on errors so failed runs still report warnings.
    """
    run_id = entry["run_id"]
    resolver = FragmentResolver(shared["fragments_dir"], shared["resolver"], prefix=run_id + " ")
    merger = Merger(prefix=run_id + " ")
    try:
        _require_file(entry["override_abs"], entry["override"])
        run_layer = load_yaml(entry["override_abs"], entry["override"])
        run_flags = None
        if entry["flags"] is not None:
            _require_file(entry["flags_abs"], entry["flags"])
            run_flags = load_flags(entry["flags_abs"], entry["flags"])
        if shared["global_error"] is not None:
            raise shared["global_error"]

        layers = [
            (resolver.expand(shared["base"]), "base.yaml"),
            (resolver.expand(shared["defaults"]), "defaults.yaml"),
            (resolver.expand(run_layer), entry["override"]),
            (resolver.expand(run_flags), entry["flags"]),
            (resolver.expand(shared["global_flags"]), shared["global_label"]),
        ]
        defaults = layers[1][0]
        hardware = shared.get("hardware")
        profile_entry = None
        if hardware is not None:
            # Resolve the profile from a provisional merge of all layers.
            probe = Merger()
            for layer, source in layers:
                if layer is not None:
                    probe.apply(layer, source)
            probe_spec = probe.value if probe.has_value else {}
            if probe_spec is None:
                probe_spec = {}
            name, profile_entry, injected = resolve_profile(probe_spec, hardware, shared["env"])
            if profile_entry is not None:
                hw_layer = _deep_copy(profile_entry.get("defaults") or {})
                if injected:
                    res = hw_layer.get("resources")
                    if not isinstance(res, dict):
                        res = {}
                        hw_layer["resources"] = res
                    res.setdefault("profile", name)
                layers.insert(2, (hw_layer, "hardware.yaml"))
        for layer, source in layers:
            if layer is None:
                continue
            merger.apply(layer, source)
        spec = merger.value if merger.has_value else {}
        if spec is None:
            spec = {}
        if isinstance(spec, dict) and isinstance(defaults, dict):
            for key in REQUIRED_SECTIONS:
                if key not in spec and key in defaults:
                    spec[key] = _deep_copy(defaults[key])
        spec = interpolate(spec, shared["env"])
        # Schema errors are reported first (most specific, JSON-pointer precise);
        # the built-in structural checks and hardware constraints follow.
        schema = shared.get("schema")
        if schema is not None:
            errs = schema.errors(spec)
            if errs:
                raise MultiError([("SCHEMA_ERROR", msg, ptr) for msg, ptr in errs])
        validate(spec)
        if profile_entry is not None:
            problems = check_constraints(spec, name, profile_entry)
            if problems:
                raise MultiError(problems)
    except SynthError as err:
        err.partial = resolver.entries + merger.entries
        raise
    except RecursionError:
        err = SynthError("PARSE_ERROR", "input nesting too deep", entry["override"])
        err.partial = resolver.entries + merger.entries
        raise err
    return spec, resolver.entries + merger.entries


def _sorted_warnings(entries):
    return [text for _, text in sorted(entries, key=lambda e: e[0])]


def run_manifest(args):
    out_dir = args["out"]
    manifest_path = args["manifest"]

    def write_manifest_violation(err):
        try:
            os.makedirs(out_dir, exist_ok=True)
            line = json.dumps(
                {"run_id": None, "code": err.code, "message": err.message, "path": manifest_path},
                ensure_ascii=False,
            )
            _write(os.path.join(out_dir, "violations.ndjson"), line + "\n")
        except OSError:
            pass

    try:
        runs = parse_manifest(manifest_path)
    except SynthError as err:
        write_manifest_violation(err)
        raise

    # Shared inputs.
    base_path = args["base"]
    overrides_dir = args["overrides"]
    if not os.path.isfile(base_path):
        fail("MISSING_FILE", f"base file not found or unreadable: {base_path}")
    if not os.path.isdir(overrides_dir):
        fail("MISSING_FILE", f"overrides directory not found: {overrides_dir}")
    defaults_path = os.path.join(overrides_dir, "defaults.yaml")
    if not os.path.isfile(defaults_path):
        fail("MISSING_FILE", f"overrides/defaults.yaml not found: {defaults_path}")
    fragments_dir = args["fragments"]
    if not os.path.isdir(fragments_dir):
        fail("MISSING_FILE", f"fragments directory not found: {fragments_dir}")
    env = load_env(args["env"])
    schema = load_schema(args["schema"]) if "schema" in args else None
    hardware = load_hardware(args["hardware"]) if "hardware" in args else None

    shared = {
        "schema": schema,
        "hardware": hardware,
        "fragments_dir": fragments_dir,
        "env": env,
        "global_error": None,
        "base": None,
        "defaults": None,
        "global_flags": None,
        "global_label": os.path.basename(args["flags"]) or "flags.json",
        "resolver": None,
    }
    try:
        shared["resolver"] = FragmentResolver(fragments_dir)
        shared["base"] = load_yaml(base_path, "base.yaml")
        shared["defaults"] = load_yaml(defaults_path, "defaults.yaml")
        flags_path = args["flags"]
        if os.path.isfile(flags_path) and os.access(flags_path, os.R_OK):
            shared["global_flags"] = load_flags(flags_path, shared["global_label"])
    except SynthError as err:
        # Shared-layer problems make every run fail with the same violation.
        shared["global_error"] = err
        if shared["resolver"] is None:
            shared["resolver"] = FragmentResolver.__new__(FragmentResolver)
            shared["resolver"].cache, shared["resolver"].meta = {}, {}

    try:
        os.makedirs(os.path.join(out_dir, "out"), exist_ok=True)
    except OSError as exc:
        fail("INVALID_INPUT", f"cannot create output directory {out_dir}: {exc}")

    summary_runs = []
    warning_lines = []
    violations = []
    succeeded = 0
    for entry in runs:
        run_id = entry["run_id"]
        status = "ok"
        try:
            spec, entries = synthesize_run(entry, shared)
            try:
                _write(os.path.join(out_dir, "out", run_id + ".json"), _canonical(spec))
            except OSError as exc:
                raise SynthError("INVALID_INPUT", f"cannot write spec for {run_id}: {exc}", out_dir)
            succeeded += 1
        except SynthError as err:
            status = "error"
            entries = getattr(err, "partial", [])
            items = getattr(err, "items", None) or [(err.code, err.message, err.path)]
            for code, message, path in items:
                violations.append({
                    "run_id": run_id,
                    "code": code,
                    "message": message,
                    "path": path if path is not None else "",
                })
        texts = _sorted_warnings(entries)
        warning_lines.extend(texts)
        summary_runs.append({
            "run_id": run_id,
            "status": status,
            "warnings": len(texts),
            "conflicts": sum(1 for t in texts if t.startswith("CONFLICT ")),
            "notes": entry["notes"],
        })

    summary = {
        "total_runs": len(runs),
        "succeeded": succeeded,
        "failed": len(runs) - succeeded,
        "runs": summary_runs,
    }
    try:
        _write(
            os.path.join(out_dir, "summary.json"),
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        )
        _write(os.path.join(out_dir, "warnings.txt"), "".join(w + "\n" for w in warning_lines))
        _write(
            os.path.join(out_dir, "violations.ndjson"),
            "".join(json.dumps(v, ensure_ascii=False) + "\n" for v in violations),
        )
    except OSError as exc:
        fail("INVALID_INPUT", f"cannot write outputs to {out_dir}: {exc}")

    if succeeded == 0:
        fail("RUN_FAILURE", f"all {len(runs)} runs failed")
    return 0


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    try:
        return run(argv)
    except SynthError as err:
        envelope = {"error": {"code": err.code, "message": err.message}}
        sys.stderr.write(json.dumps(envelope, ensure_ascii=False) + "\n")
        return 1
    except RecursionError:
        envelope = {"error": {"code": "PARSE_ERROR", "message": "input nesting too deep"}}
        sys.stderr.write(json.dumps(envelope) + "\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
