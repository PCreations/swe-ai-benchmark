#!/usr/bin/env python3
"""synth_configs: merge layered YAML/JSON inputs into a canonical experiment spec."""

import csv
import math
import io
import json
import os
import re
import sys

import yaml

SOURCE_BASE = "base.yaml"
SOURCE_DEFAULTS = "defaults.yaml"
SOURCE_RUN = "run.yaml"
SOURCE_FLAGS = "flags.json"

KNOWN_FLAGS = (
    "base", "overrides", "fragments", "flags", "env", "out", "manifest", "schema", "hardware",
)
REQUIRED_FLAGS = ("base", "overrides", "flags", "env", "out")
REQUIRED_MANIFEST_FLAGS = ("base", "overrides", "manifest", "env", "out")
REQUIRED_SECTIONS = ("experiment_name", "training", "resources")


class SynthError(Exception):
    def __init__(self, code, message, path=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.path = path


# ---------------------------------------------------------------------------
# YAML loading
# ---------------------------------------------------------------------------


class _StrictLoader(yaml.SafeLoader):
    """SafeLoader restricted to JSON types, rejecting duplicate keys."""


# Rebuild implicit resolvers: drop timestamps and YAML 1.1 yes/no/on/off booleans.
_StrictLoader.yaml_implicit_resolvers = {}
for _first, _resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items():
    _kept = [
        (tag, regexp)
        for tag, regexp in _resolvers
        if tag not in ("tag:yaml.org,2002:timestamp", "tag:yaml.org,2002:bool")
    ]
    if _kept:
        _StrictLoader.yaml_implicit_resolvers[_first] = _kept
_StrictLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool",
    re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
    list("tTfF"),
)


def _construct_mapping(loader, node, deep=False):
    if not isinstance(node, yaml.MappingNode):
        raise yaml.constructor.ConstructorError(
            None, None, "expected a mapping node", node.start_mark
        )
    loader.flatten_mapping(node)
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=True)
        key = _normalize_key(key, key_node)
        if key in result:
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"found duplicate key {key!r}",
                key_node.start_mark,
            )
        result[key] = loader.construct_object(value_node, deep=True)
    return result


def _normalize_key(key, node):
    if isinstance(key, str):
        return key
    if isinstance(key, bool):
        return "true" if key else "false"
    if key is None:
        return "null"
    if isinstance(key, (int, float)):
        return str(key)
    raise yaml.constructor.ConstructorError(
        None, None, "mapping keys must be scalars", node.start_mark
    )


_StrictLoader.add_constructor("tag:yaml.org,2002:map", _construct_mapping)


def _read_text(path, label):
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        raise SynthError("MISSING_FILE", f"{label} could not be read: {path} ({exc.strerror})")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise SynthError("PARSE_ERROR", f"{label} is not valid UTF-8: {path}")


def load_yaml(path, label):
    text = _read_text(path, label)
    try:
        docs = list(yaml.load_all(text, Loader=_StrictLoader))
    except yaml.YAMLError as exc:
        detail = " ".join(str(exc).split())
        raise SynthError("PARSE_ERROR", f"{label} could not be parsed: {detail}")
    if len(docs) > 1:
        raise SynthError("PARSE_ERROR", f"{label} contains multiple YAML documents")
    data = docs[0] if docs else None
    _check_json_types(data, label)
    return data


def _check_json_types(value, label):
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise SynthError("PARSE_ERROR", f"{label} contains a non-finite number")
        return
    if isinstance(value, list):
        for item in value:
            _check_json_types(item, label)
        return
    if isinstance(value, dict):
        for item in value.values():
            _check_json_types(item, label)
        return
    raise SynthError(
        "PARSE_ERROR", f"{label} contains a value that is not a JSON type ({type(value).__name__})"
    )


def _json_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key {key!r}")
        result[key] = value
    return result


def _reject_constant(name):
    raise ValueError(f"invalid constant {name}")


def load_flags(path, label=SOURCE_FLAGS):
    if not os.path.exists(path):
        return None
    if os.path.isdir(path):
        raise SynthError("MISSING_FILE", f"{label} path is a directory: {path}")
    text = _read_text(path, label)
    if not text.strip():
        return None
    try:
        data = json.loads(text, object_pairs_hook=_json_pairs, parse_constant=_reject_constant)
    except ValueError as exc:
        raise SynthError("PARSE_ERROR", f"{label} could not be parsed: {exc}")
    if not isinstance(data, dict):
        raise SynthError("PARSE_ERROR", f"{label} must contain a JSON object")
    return data


def load_env(path):
    """Parse KEY=VALUE lines; blank lines and # comments are ignored."""
    env = {}
    if not os.path.isfile(path):
        raise SynthError("MISSING_FILE", f"env.list not found: {path}")
    text = _read_text(path, "env.list")
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        key = key.strip()
        if key.startswith("export ") or key.startswith("export\t"):
            key = key[len("export"):].strip()
        value = value.strip()
        if value[:1] in ("'", '"') and value.find(value[0], 1) != -1:
            value = value[1:value.find(value[0], 1)].strip()
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
        env[key] = value
    return env


# ---------------------------------------------------------------------------
# Fragments
# ---------------------------------------------------------------------------

_PLACEHOLDER_RE = re.compile(r"^\s*\{\{\s*fragment:(.*?)\s*\}\}\s*$", re.S)
_FRAGMENT_NAME_RE = re.compile(r"^[a-z0-9_]+$")
_MISSING = object()


class FragmentResolver:
    def __init__(self, directory):
        self.directory = directory
        self.cache = {}
        self.used = []  # fragment names in order of first use
        self.inline_meta = {}  # name -> _meta block found inside the fragment
        self._meta = _MISSING

    def _metadata(self):
        if self._meta is _MISSING:
            meta = None
            if self.directory:
                path = os.path.join(self.directory, "meta.yaml")
                if os.path.isfile(path):
                    meta = load_yaml(path, "fragments/meta.yaml")
            self._meta = meta if isinstance(meta, dict) else {}
        return self._meta

    def deprecations(self):
        """(name, reason) for each deprecated fragment used, in first-use order."""
        meta = self._metadata()
        lines = []
        for name in self.used:
            entry = meta.get(name)
            if not (isinstance(entry, dict) and "deprecated_reason" in entry):
                entry = self.inline_meta.get(name)
            if isinstance(entry, dict) and "deprecated_reason" in entry:
                reason = entry["deprecated_reason"]
                if not isinstance(reason, str):
                    reason = json.dumps(reason, ensure_ascii=False)
                lines.append((name, reason))
        return lines

    def expand(self, value, stack=()):
        if isinstance(value, dict):
            return {k: self.expand(v, stack) for k, v in value.items()}
        if isinstance(value, list):
            return [self.expand(v, stack) for v in value]
        if isinstance(value, str):
            name = placeholder_name(value)
            if name is not None:
                return self.resolve(name, stack)
        return value

    def resolve(self, name, stack=()):
        if name in stack:
            chain = list(stack[stack.index(name):]) + [name]
            raise SynthError(
                "FRAGMENT_CYCLE", f"fragment cycle detected: {' -> '.join(chain)}"
            )
        if name not in self.used:
            self.used.append(name)
        if name in self.cache:
            return self.cache[name]
        path = os.path.join(self.directory or "", f"{name}.yaml")
        if not self.directory or not os.path.isfile(path):
            raise SynthError("UNKNOWN_FRAGMENT", f"fragment {name} not found: {path}")
        data = load_yaml(path, f"fragments/{name}.yaml")
        if isinstance(data, dict):
            if isinstance(data.get("_meta"), dict):
                self.inline_meta[name] = data["_meta"]
            data = {k: v for k, v in data.items() if k != "_meta"}
        result = self.expand(data, stack + (name,))
        if isinstance(result, list) and not isinstance(result, FragmentList):
            result = FragmentList(result, name)
        self.cache[name] = result
        return result


class FragmentList(list):
    """A list produced by expanding a fragment (remembers the fragment name)."""

    def __init__(self, items, fragment):
        super().__init__(items)
        self.fragment = fragment


def check_object_positions(expanded, label):
    """Array fragments must not be inlined where an object is required."""

    def require_object(value, where):
        if isinstance(value, FragmentList):
            raise SynthError(
                "INVALID_TEMPLATE",
                f"{label}: fragment {value.fragment} inlined at {where} "
                f"must evaluate to an object, got array",
            )

    require_object(expanded, "/")
    if not isinstance(expanded, dict):
        return
    for key in ("training", "resources"):
        require_object(expanded.get(key), f"/{key}")
    resources = expanded.get("resources")
    if isinstance(resources, dict):
        accs = resources.get("accelerators")
        if isinstance(accs, list):
            for idx, item in enumerate(accs):
                require_object(item, f"/resources/accelerators/{idx}")


def placeholder_name(text):
    """Return the fragment name if `text` is a placeholder, else None."""
    match = _PLACEHOLDER_RE.match(text)
    if not match:
        return None
    name = match.group(1)
    if not _FRAGMENT_NAME_RE.match(name):
        raise SynthError("INVALID_TEMPLATE", f"invalid fragment name: {name!r}")
    return name


def check_fragment_positions(raw, expanded, label):
    """Fragments inlined where an object is required must evaluate to objects."""
    if isinstance(raw, str) and placeholder_name(raw) is not None:
        if not isinstance(expanded, dict):
            raise SynthError(
                "INVALID_TEMPLATE",
                f"{label}: fragment {placeholder_name(raw)} must evaluate to an object "
                f"at the top level, got {json_type(expanded)}",
            )
        return
    if not isinstance(raw, dict):
        return
    for key in ("training", "resources"):
        value = raw.get(key)
        if isinstance(value, str) and placeholder_name(value) is not None:
            if not isinstance(expanded.get(key), dict):
                raise SynthError(
                    "INVALID_TEMPLATE",
                    f"{label}: fragment {placeholder_name(value)} inlined at /{key} "
                    f"must evaluate to an object, got {json_type(expanded.get(key))}",
                )


# ---------------------------------------------------------------------------
# Environment interpolation
# ---------------------------------------------------------------------------

_ENV_TOKEN_RE = re.compile(r"\$\{([^}]*)\}")


def interpolate(value, env, pointer=""):
    if isinstance(value, dict):
        return {
            k: interpolate(v, env, f"{pointer}/{_escape_pointer(k)}") for k, v in value.items()
        }
    if isinstance(value, list):
        return [interpolate(v, env, f"{pointer}/{i}") for i, v in enumerate(value)]
    if isinstance(value, str) and "${" in value:
        def sub(match):
            var = match.group(1).strip()
            if var not in env:
                raise SynthError("UNKNOWN_ENV_VAR", f"{var} is not defined", pointer or "/")
            return env[var]

        result = _ENV_TOKEN_RE.sub(sub, value).strip()
        if _WHOLE_TOKEN_RE.match(value):
            return _coerce_scalar(result)
        return result
    return value


_WHOLE_TOKEN_RE = re.compile(r"^\s*\$\{[^}]*\}\s*$")
_INT_RE = re.compile(r"^[-+]?\d+$")
_FLOAT_RE = re.compile(r"^[-+]?(\d+\.\d*|\.\d+|\d+(\.\d*)?[eE][-+]?\d+)$")


def _coerce_scalar(text):
    """A value made of a single ${VAR} token takes the type of its (trimmed) content."""
    if _INT_RE.match(text):
        return int(text)
    if _FLOAT_RE.match(text):
        return float(text)
    return text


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


def _escape_pointer(token):
    return token.replace("~", "~0").replace("/", "~1")


def deep_merge(lower, higher, pointer, sources, higher_source, conflicts):
    """Merge `higher` over `lower`. `sources` mirrors `lower` recording the source
    of each leaf (dict for objects, (rank, name) otherwise). Type-changing
    overwrites are appended to `conflicts` as (pointer, loser, winner)."""
    if isinstance(lower, dict) and isinstance(higher, dict):
        merged = dict(lower)
        src = dict(sources) if isinstance(sources, dict) else {}
        for key, value in higher.items():
            child_ptr = f"{pointer}/{_escape_pointer(key)}"
            if key in merged:
                merged[key], src[key] = deep_merge(
                    merged[key], value, child_ptr, src.get(key), higher_source, conflicts
                )
            else:
                merged[key] = value
                src[key] = _source_tree(value, higher_source)
        return merged, src
    if json_type(lower) != json_type(higher):
        conflicts.append((pointer, _dominant_source(sources), higher_source[1]))
    return higher, _source_tree(higher, higher_source)


def _source_tree(value, source):
    if isinstance(value, dict):
        return {k: _source_tree(v, source) for k, v in value.items()}
    return source


def _dominant_source(sources):
    """Source name for a (possibly composite) lower value: the highest-precedence
    layer that contributed to it."""
    found = []

    def walk(node):
        if isinstance(node, dict):
            for v in node.values():
                walk(v)
        elif isinstance(node, tuple):
            found.append(node)

    walk(sources)
    if not found:
        return SOURCE_BASE
    return max(found)[1]


def merge_layers(layers):
    """layers: list of (source_name, data) in increasing precedence.
    Returns (merged, conflicts) with conflicts as (pointer, loser, winner)."""
    conflicts = []
    merged = None
    sources = None
    started = False
    for rank, (source, data) in enumerate(layers):
        if data is None:
            continue
        tagged = (rank, source)
        if not started:
            merged, sources = data, _source_tree(data, tagged)
            started = True
            continue
        merged, sources = deep_merge(merged, data, "", sources, tagged, conflicts)
    return merged, conflicts


def inject_defaults(merged, defaults):
    if not isinstance(merged, dict) or not isinstance(defaults, dict):
        return merged
    result = dict(merged)
    for key, value in defaults.items():
        if key not in result:
            result[key] = value
    return result


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def _is_positive_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def validate(spec):
    if not isinstance(spec, dict):
        raise SynthError(
            "INVALID_STRUCTURE",
            f"merged document must be an object, got {json_type(spec)}",
        )

    if "experiment_name" not in spec or spec["experiment_name"] is None:
        raise SynthError("MISSING_KEY", "experiment_name is required", "/experiment_name")
    name = spec["experiment_name"]
    if not isinstance(name, str):
        raise SynthError(
            "INVALID_VALUE", f"experiment_name must be a string, got {json_type(name)}",
            "/experiment_name",
        )
    if not name.strip():
        raise SynthError(
            "MISSING_KEY", "experiment_name is required and must contain visible characters",
            "/experiment_name",
        )

    if "training" not in spec:
        raise SynthError("MISSING_KEY", "training is required", "/training")
    if not isinstance(spec["training"], dict):
        raise SynthError(
            "INVALID_VALUE", f"training must be an object, got {json_type(spec['training'])}",
            "/training",
        )

    if "resources" not in spec:
        raise SynthError("MISSING_KEY", "resources is required", "/resources")
    resources = spec["resources"]
    if not isinstance(resources, dict):
        raise SynthError(
            "INVALID_VALUE", f"resources must be an object, got {json_type(resources)}",
            "/resources",
        )

    has_acc = "accelerators" in resources
    has_profile = "profile" in resources
    if not has_acc and not has_profile:
        raise SynthError(
            "MISSING_KEY", "resources must include either accelerators or profile", "/resources"
        )

    if has_acc:
        acc = resources["accelerators"]
        if not isinstance(acc, list):
            raise SynthError(
                "INVALID_VALUE",
                f"resources.accelerators must be an array, got {json_type(acc)}",
                "/resources/accelerators",
            )
        for idx, item in enumerate(acc):
            where = f"resources.accelerators[{idx}]"
            ptr = f"/resources/accelerators/{idx}"
            if not isinstance(item, dict):
                raise SynthError("INVALID_VALUE", f"{where} must be an object", ptr)
            if not isinstance(item.get("type"), str):
                raise SynthError("INVALID_VALUE", f"{where}.type must be a string", ptr + "/type")
            if not _is_positive_int(item.get("count")):
                raise SynthError(
                    "INVALID_VALUE", f"{where}.count must be a positive integer", ptr + "/count"
                )

    if has_profile and not has_acc and not isinstance(resources["profile"], str):
        raise SynthError(
            "INVALID_VALUE",
            f"resources.profile must be a string, got {json_type(resources['profile'])}",
            "/resources/profile",
        )

    if "world_size" in resources and not _is_positive_int(resources["world_size"]):
        raise SynthError(
            "INVALID_VALUE", "resources.world_size must be a positive integer",
            "/resources/world_size",
        )



# ---------------------------------------------------------------------------
# JSON Schema (Draft 7) validation -- dependency-free subset
# ---------------------------------------------------------------------------


def _escape(token):
    return str(token).replace("~", "~0").replace("/", "~1")


def _unescape(token):
    return token.replace("~1", "/").replace("~0", "~")


def _is_type(value, name):
    if name == "null":
        return value is None
    if name == "boolean":
        return isinstance(value, bool)
    if name == "integer":
        if isinstance(value, bool):
            return False
        if isinstance(value, int):
            return True
        return isinstance(value, float) and value.is_integer()
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if name == "string":
        return isinstance(value, str)
    if name == "array":
        return isinstance(value, list)
    if name == "object":
        return isinstance(value, dict)
    return False


def _equal(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_equal(a[k], b[k]) for k in a)
    return type(a) is type(b) and a == b


def _repr(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        return repr(value)


class SchemaDefinitionError(Exception):
    pass


class SchemaValidator:
    def __init__(self, schema):
        if not isinstance(schema, (dict, bool)):
            raise SchemaDefinitionError("schema must be an object or a boolean")
        self.root = schema

    def resolve(self, ref):
        if not ref.startswith("#"):
            raise SchemaDefinitionError(f"unsupported $ref: {ref}")
        node = self.root
        frag = ref[1:]
        if frag in ("", "/"):
            return node
        for token in frag.lstrip("/").split("/"):
            token = _unescape(token)
            if isinstance(node, dict) and token in node:
                node = node[token]
            elif isinstance(node, list) and token.isdigit() and int(token) < len(node):
                node = node[int(token)]
            else:
                raise SchemaDefinitionError(f"unresolvable $ref: {ref}")
        return node

    def is_valid(self, instance, schema, depth=0):
        return next(iter(self.errors(instance, schema, "", depth)), None) is None

    def errors(self, inst, schema, path, depth=0):
        if depth > 200:
            raise SchemaDefinitionError("schema recursion too deep")
        if schema is True:
            return
        if schema is False:
            yield path, "False schema does not allow " + _repr(inst)
            return
        if not isinstance(schema, dict):
            raise SchemaDefinitionError("subschema must be an object or a boolean")
        if "$ref" in schema:
            yield from self.errors(inst, self.resolve(schema["$ref"]), path, depth + 1)
            return
        d = depth + 1

        if "type" in schema:
            types = schema["type"]
            types = types if isinstance(types, list) else [types]
            if not any(_is_type(inst, t) for t in types):
                yield path, f"{_repr(inst)} is not of type {', '.join(repr(t) for t in types)}"
        if "enum" in schema:
            if not any(_equal(inst, e) for e in schema["enum"]):
                yield path, f"{_repr(inst)} is not one of {_repr(schema['enum'])}"
        if "const" in schema and not _equal(inst, schema["const"]):
            yield path, f"{_repr(schema['const'])} was expected"

        if _is_type(inst, "number"):
            if "minimum" in schema and inst < schema["minimum"]:
                yield path, f"{_repr(inst)} is less than the minimum of {schema['minimum']}"
            if "maximum" in schema and inst > schema["maximum"]:
                yield path, f"{_repr(inst)} is greater than the maximum of {schema['maximum']}"
            if "exclusiveMinimum" in schema and inst <= schema["exclusiveMinimum"]:
                yield path, (f"{_repr(inst)} is less than or equal to the minimum of "
                             f"{schema['exclusiveMinimum']}")
            if "exclusiveMaximum" in schema and inst >= schema["exclusiveMaximum"]:
                yield path, (f"{_repr(inst)} is greater than or equal to the maximum of "
                             f"{schema['exclusiveMaximum']}")
            if "multipleOf" in schema:
                m = schema["multipleOf"]
                if isinstance(m, float) or isinstance(inst, float):
                    q = inst / m
                    bad = not (math.isfinite(q) and abs(q - round(q)) < 1e-9)
                else:
                    bad = inst % m != 0
                if bad:
                    yield path, f"{_repr(inst)} is not a multiple of {m}"

        if isinstance(inst, str):
            n = len(inst)
            if "minLength" in schema and n < schema["minLength"]:
                yield path, f"{_repr(inst)} is too short"
            if "maxLength" in schema and n > schema["maxLength"]:
                yield path, f"{_repr(inst)} is too long"
            if "pattern" in schema and not re.search(schema["pattern"], inst):
                yield path, f"{_repr(inst)} does not match {_repr(schema['pattern'])}"

        if isinstance(inst, list):
            if "minItems" in schema and len(inst) < schema["minItems"]:
                yield path, f"{_repr(inst)} is too short"
            if "maxItems" in schema and len(inst) > schema["maxItems"]:
                yield path, f"{_repr(inst)} is too long"
            if schema.get("uniqueItems"):
                for i in range(len(inst)):
                    if any(_equal(inst[i], inst[j]) for j in range(i)):
                        yield path, f"{_repr(inst)} has non-unique elements"
                        break
            items = schema.get("items")
            if isinstance(items, list):
                for i, (value, sub) in enumerate(zip(inst, items)):
                    yield from self.errors(value, sub, f"{path}/{i}", d)
                if "additionalItems" in schema and len(inst) > len(items):
                    for i in range(len(items), len(inst)):
                        yield from self.errors(inst[i], schema["additionalItems"],
                                               f"{path}/{i}", d)
            elif items is not None:
                for i, value in enumerate(inst):
                    yield from self.errors(value, items, f"{path}/{i}", d)
            if "contains" in schema:
                if not any(self.is_valid(v, schema["contains"], d) for v in inst):
                    yield path, "None of " + _repr(inst) + " are valid under the given schema"

        if isinstance(inst, dict):
            if "required" in schema:
                for key in schema["required"]:
                    if key not in inst:
                        yield path, f"{_repr(key)} is a required property"
            if "minProperties" in schema and len(inst) < schema["minProperties"]:
                yield path, f"{_repr(inst)} does not have enough properties"
            if "maxProperties" in schema and len(inst) > schema["maxProperties"]:
                yield path, f"{_repr(inst)} has too many properties"
            props = schema.get("properties", {})
            patterns = schema.get("patternProperties", {})
            for key in sorted(inst):
                if key in props:
                    yield from self.errors(inst[key], props[key], f"{path}/{_escape(key)}", d)
                for pat in sorted(patterns):
                    if re.search(pat, key):
                        yield from self.errors(inst[key], patterns[pat],
                                               f"{path}/{_escape(key)}", d)
            if "additionalProperties" in schema:
                extra = sorted(
                    k for k in inst
                    if k not in props and not any(re.search(p, k) for p in patterns)
                )
                ap = schema["additionalProperties"]
                if ap is False and extra:
                    yield path, ("Additional properties are not allowed ("
                                 + ", ".join(repr(k) for k in extra) + " unexpected)")
                elif ap is not False:
                    for key in extra:
                        yield from self.errors(inst[key], ap, f"{path}/{_escape(key)}", d)
            if "propertyNames" in schema:
                for key in sorted(inst):
                    if not self.is_valid(key, schema["propertyNames"], d):
                        yield path, f"property name {_repr(key)} is invalid"
            for key, dep in sorted(schema.get("dependencies", {}).items()):
                if key not in inst:
                    continue
                if isinstance(dep, list):
                    for other in dep:
                        if other not in inst:
                            yield path, f"{_repr(other)} is a dependency of {_repr(key)}"
                else:
                    yield from self.errors(inst, dep, path, d)

        for sub in schema.get("allOf", []):
            yield from self.errors(inst, sub, path, d)
        if "anyOf" in schema:
            if not any(self.is_valid(inst, s, d) for s in schema["anyOf"]):
                yield path, f"{_repr(inst)} is not valid under any of the given schemas"
        if "oneOf" in schema:
            count = sum(1 for s in schema["oneOf"] if self.is_valid(inst, s, d))
            if count == 0:
                yield path, f"{_repr(inst)} is not valid under any of the given schemas"
            elif count > 1:
                yield path, f"{_repr(inst)} is valid under each of multiple given schemas"
        if "not" in schema and self.is_valid(inst, schema["not"], d):
            yield path, f"{_repr(inst)} should not be valid under {_repr(schema['not'])}"
        if "if" in schema:
            if self.is_valid(inst, schema["if"], d):
                if "then" in schema:
                    yield from self.errors(inst, schema["then"], path, d)
            elif "else" in schema:
                yield from self.errors(inst, schema["else"], path, d)


def schema_iter_errors(schema, instance):
    v = SchemaValidator(schema)
    try:
        return list(v.errors(instance, schema, ""))
    except re.error as exc:
        raise SchemaDefinitionError(f"invalid regular expression in schema: {exc}")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def parse_args(argv):
    values = {}
    i = 0
    while i < len(argv):
        arg = argv[i]
        if not arg.startswith("--"):
            raise SynthError("INVALID_INPUT", f"unexpected argument or subcommand: {arg}")
        name = arg[2:]
        value = None
        if "=" in name:
            name, value = name.split("=", 1)
        if name not in KNOWN_FLAGS:
            raise SynthError("INVALID_INPUT", f"unknown flag: --{name}")
        if value is None:
            if i + 1 >= len(argv):
                raise SynthError("INVALID_INPUT", f"flag --{name} requires a value")
            value = argv[i + 1]
            i += 2
        else:
            i += 1
        if name == "out" and "out" in values:
            raise SynthError("INVALID_INPUT", "duplicate --out flag")
        values[name] = value
    required = REQUIRED_MANIFEST_FLAGS if "manifest" in values else REQUIRED_FLAGS
    missing = [f"--{n}" for n in required if n not in values]
    if missing:
        raise SynthError("INVALID_INPUT", f"missing required flag(s): {', '.join(missing)}")
    return values


def canonical_json(value):
    try:
        text = json.dumps(
            value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        )
    except ValueError as exc:
        raise SynthError("INVALID_VALUE", f"final spec is not representable as JSON: {exc}")
    return text + "\n"


def run(argv):
    args = parse_args(argv)
    if "manifest" in args:
        return run_manifest(args)

    base_path = args["base"]
    if not os.path.isfile(base_path):
        raise SynthError("MISSING_FILE", f"base.yaml not found: {base_path}")
    defaults_path = os.path.join(args["overrides"], "defaults.yaml")
    if not os.path.isfile(defaults_path):
        raise SynthError("MISSING_FILE", f"overrides/defaults.yaml not found: {defaults_path}")
    run_path = os.path.join(args["overrides"], "run.yaml")

    base = load_yaml(base_path, SOURCE_BASE)
    defaults = load_yaml(defaults_path, "overrides/defaults.yaml")
    run_layer = load_yaml(run_path, "overrides/run.yaml") if os.path.isfile(run_path) else None
    flags = load_flags(args["flags"])
    env = load_env(args["env"])

    resolver = FragmentResolver(args.get("fragments"))
    expanded = []
    for label, layer in (
        (SOURCE_BASE, base),
        ("overrides/defaults.yaml", defaults),
        ("overrides/run.yaml", run_layer),
        (SOURCE_FLAGS, flags),
    ):
        result = resolver.expand(layer)
        check_object_positions(result, label)
        check_fragment_positions(layer, result, label)
        expanded.append(result)
    base, defaults, run_layer, flags = expanded

    for label, layer in (
        (SOURCE_BASE, base),
        ("overrides/defaults.yaml", defaults),
        ("overrides/run.yaml", run_layer),
    ):
        if layer is not None and not isinstance(layer, dict):
            raise SynthError(
                "INVALID_STRUCTURE",
                f"{label} must contain an object at the top level, got {json_type(layer)}",
            )

    schema = load_schema(args.get("schema"))
    hardware = load_hardware(args.get("hardware"))
    layers = [
        (SOURCE_BASE, base),
        (SOURCE_DEFAULTS, defaults),
        (SOURCE_HARDWARE, None),
        (SOURCE_RUN, run_layer),
        (SOURCE_FLAGS, flags),
    ]
    profile_name = profile = None
    if hardware is not None:
        preliminary, _ = merge_layers(layers)
        profile_name, profile = resolve_profile(hardware, preliminary, env)
        if profile.get("defaults") is not None:
            layers[2] = (SOURCE_HARDWARE, resolver.expand(profile["defaults"]))
    merged, conflicts = merge_layers(layers)
    merged = inject_defaults(merged, defaults)
    warnings = [
        f"FRAGMENT_DEPRECATED {name} {reason}".rstrip()
        for name, reason in resolver.deprecations()
    ] + [f"CONFLICT {p} {lo} -> {w}" for p, lo, w in conflicts]
    merged = interpolate(merged, env)

    validate(merged)
    blocking = check_hardware(merged, profile_name, profile) if profile is not None else []
    blocking += check_schema(merged, schema)
    if blocking:
        code, message, _path = blocking[0]
        raise SynthError(code, message)
    spec_text = canonical_json(merged)
    warnings_text = "".join(line + "\n" for line in warnings)

    out_dir = args["out"]
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "final_spec.json"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(spec_text)
    with open(os.path.join(out_dir, "warnings.txt"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(warnings_text)





# ---------------------------------------------------------------------------
# Hardware profiles & schema policies (Part 4)
# ---------------------------------------------------------------------------

SOURCE_HARDWARE = "hardware.yaml"


class RunFailure(Exception):
    """A run failed with one or more blocking violations, after warnings were computed."""

    def __init__(self, violations, warnings, conflicts):
        super().__init__(violations[0][1] if violations else "run failed")
        self.violations = violations  # list of (code, message, path)
        self.warnings = warnings
        self.conflicts = conflicts


def load_schema(path):
    if path is None:
        return None
    if not os.path.isfile(path):
        raise SynthError("MISSING_FILE", "schema.json not found", path)
    text = _read_text(path, "schema.json")
    try:
        data = json.loads(text, object_pairs_hook=_json_pairs, parse_constant=_reject_constant)
    except ValueError as exc:
        raise SynthError("PARSE_ERROR", f"schema.json could not be parsed: {exc}", path)
    if not isinstance(data, (dict, bool)):
        raise SynthError("PARSE_ERROR", "schema.json must contain a JSON object", path)
    return data


def load_hardware(path):
    if path is None:
        return None
    if not os.path.isfile(path):
        raise SynthError("MISSING_FILE", "hardware.yaml not found", path)
    try:
        data = load_yaml(path, SOURCE_HARDWARE)
    except SynthError as exc:
        if exc.path is None:
            exc.path = path
        raise
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise SynthError("INVALID_STRUCTURE", "hardware.yaml must contain an object", path)
    for name, profile in data.items():
        if name == "default_profile":
            if profile is not None and not isinstance(profile, str):
                raise SynthError(
                    "INVALID_STRUCTURE", "hardware.yaml default_profile must be a string", path
                )
            continue
        if not isinstance(profile, dict):
            raise SynthError(
                "INVALID_STRUCTURE", f"hardware profile {name} must be an object", path
            )
        if "defaults" in profile and profile["defaults"] is not None and not isinstance(
            profile["defaults"], dict
        ):
            raise SynthError(
                "INVALID_STRUCTURE", f"hardware profile {name} defaults must be an object", path
            )
        if "constraints" in profile and profile["constraints"] is not None and not isinstance(
            profile["constraints"], dict
        ):
            raise SynthError(
                "INVALID_STRUCTURE",
                f"hardware profile {name} constraints must be an object", path,
            )
    return data


def resolve_profile(hardware, merged, env):
    """Return (name, profile) for the merged config, or raise UNKNOWN_PROFILE."""
    raw = None
    if isinstance(merged, dict) and isinstance(merged.get("resources"), dict):
        raw = merged["resources"].get("profile")
    if raw is None:
        raw = hardware.get("default_profile")
        if raw is None:
            raise SynthError(
                "UNKNOWN_PROFILE",
                "resources.profile is not set and hardware.yaml has no default_profile",
                "/resources/profile",
            )
    if not isinstance(raw, str):
        raise SynthError(
            "UNKNOWN_PROFILE", f"resources.profile must be a string, got {json_type(raw)}",
            "/resources/profile",
        )
    name = str(interpolate(raw, env, "/resources/profile")).strip()
    profile = hardware.get(name) if name != "default_profile" else None
    if not isinstance(profile, dict):
        raise SynthError(
            "UNKNOWN_PROFILE", f"Profile {name} not found",
            "/resources/profile",
        )
    return name, profile


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _lookup_field(spec, field):
    """Find a constrained field: dotted path from the root, else under resources."""
    candidates = [field.split(".")]
    if "." not in field:
        candidates.append(["resources", field])
    for parts in candidates:
        node = spec
        ok = True
        for part in parts:
            if isinstance(node, dict) and part in node:
                node = node[part]
            else:
                ok = False
                break
        if ok:
            return node, "/" + "/".join(_escape_pointer(p) for p in parts)
    return None, None


def check_hardware(spec, name, profile):
    """Return a list of (code, message, path) hardware constraint violations."""
    found = []
    rules = []
    if "max_world_size" in profile:
        rules.append(("max_world_size", profile["max_world_size"]))
    for key, limit in (profile.get("constraints") or {}).items():
        rules.append((key, limit))
    for key, limit in rules:
        if not _number(limit):
            continue
        if key.endswith("_multiple_of"):
            field, kind = key[: -len("_multiple_of")], "multiple_of"
        elif key.startswith("max_"):
            field, kind = key[4:], "max"
        elif key.startswith("min_"):
            field, kind = key[4:], "min"
        else:
            continue
        value, pointer = _lookup_field(spec, field)
        if not _number(value):
            continue
        if kind == "max" and value > limit:
            msg = f"{field} {value} exceeds {key} {limit} for profile {name}"
        elif kind == "min" and value < limit:
            msg = f"{field} {value} is below {key} {limit} for profile {name}"
        elif kind == "multiple_of" and limit != 0 and (value / limit) % 1 != 0:
            msg = f"{field} must be multiple of {limit}"
        else:
            continue
        found.append(("HARDWARE_CONSTRAINT", msg, pointer))
    return found


def check_schema(spec, schema):
    if schema is None:
        return []
    try:
        errors = schema_iter_errors(schema, spec)
    except SchemaDefinitionError as exc:
        return [("SCHEMA_ERROR", f"schema.json is invalid: {exc}", "")]
    return [("SCHEMA_ERROR", message, path) for path, message in errors]


# ---------------------------------------------------------------------------
# Manifest mode (Part 3)
# ---------------------------------------------------------------------------

_RUN_ID_RE = re.compile(r"^[a-zA-Z0-9_-]+$")
MANIFEST_REQUIRED_COLUMNS = ("run_id", "override_path")


def _write_text(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def _violation(run_id, code, message, path):
    return {"run_id": run_id, "code": code, "message": message, "path": path}


def _write_violations(out_dir, violations):
    os.makedirs(out_dir, exist_ok=True)
    text = "".join(
        json.dumps(v, ensure_ascii=False, sort_keys=False) + "\n" for v in violations
    )
    _write_text(os.path.join(out_dir, "violations.ndjson"), text)


def parse_manifest(path):
    """Return a list of run dicts: run_id, override_path, flags_path, notes."""
    if not os.path.isfile(path):
        raise SynthError("INVALID_MANIFEST", f"manifest not found: {path}", path)
    try:
        text = _read_text(path, "manifest")
    except SynthError as exc:
        raise SynthError("INVALID_MANIFEST", exc.message, path)
    try:
        rows = list(csv.reader(io.StringIO(text, newline=""), strict=True))
    except csv.Error as exc:
        raise SynthError("INVALID_MANIFEST", f"manifest is not valid CSV: {exc}", path)

    def skip(row):
        if not row or all(not cell.strip() for cell in row):
            return True
        return row[0].lstrip().startswith("#")

    rows = [row for row in rows if not skip(row)]
    if not rows:
        raise SynthError("INVALID_MANIFEST", "manifest has no header row", path)
    header = [cell.strip() for cell in rows[0]]
    missing = [c for c in MANIFEST_REQUIRED_COLUMNS if c not in header]
    if missing:
        raise SynthError(
            "INVALID_MANIFEST",
            f"manifest header is missing required column(s): {', '.join(missing)}",
            path,
        )
    if len(set(header)) != len(header):
        raise SynthError("INVALID_MANIFEST", "manifest header has duplicate columns", path)

    runs = []
    seen = set()
    for lineno, row in enumerate(rows[1:], start=2):
        if len(row) > len(header):
            raise SynthError(
                "INVALID_MANIFEST", f"manifest row {lineno} has too many fields", path
            )
        record = dict(zip(header, row + [""] * (len(header) - len(row))))
        run_id = record.get("run_id", "").strip()
        if not run_id:
            raise SynthError("INVALID_MANIFEST", f"manifest row {lineno} has an empty run_id", path)
        if not _RUN_ID_RE.match(run_id):
            raise SynthError(
                "INVALID_MANIFEST", f"run_id {run_id!r} contains invalid characters", path
            )
        if run_id in seen:
            raise SynthError("INVALID_MANIFEST", f"duplicate run_id: {run_id}", path)
        seen.add(run_id)
        override_path = record.get("override_path", "").strip()
        if not override_path:
            raise SynthError(
                "INVALID_MANIFEST", f"run {run_id} has an empty override_path", path
            )
        flags_path = record.get("flags_path", "").strip() or None
        notes = record.get("notes")
        runs.append(
            {
                "run_id": run_id,
                "override_path": override_path,
                "flags_path": flags_path,
                "notes": notes if notes else None,
            }
        )
    if not runs:
        raise SynthError("INVALID_MANIFEST", "manifest contains no runs", path)
    return runs


def _resolve(manifest_dir, rel):
    return rel if os.path.isabs(rel) else os.path.join(manifest_dir, rel)


def synthesize_run(args, entry, manifest_dir, ctx=None):
    ctx = ctx or {}
    """Build one run. Returns (spec_text, warnings, conflict_count)."""
    override_label = entry["override_path"]
    override_file = _resolve(manifest_dir, override_label)
    if not os.path.isfile(override_file):
        raise SynthError("MISSING_FILE", f"{override_label} not found", override_label)
    flags_label = entry["flags_path"]
    flags_file = None
    if flags_label is not None:
        flags_file = _resolve(manifest_dir, flags_label)
        if not os.path.isfile(flags_file):
            raise SynthError("MISSING_FILE", f"{flags_label} not found", flags_label)

    base_path = args["base"]
    if not os.path.isfile(base_path):
        raise SynthError("MISSING_FILE", f"base.yaml not found: {base_path}", base_path)
    defaults_path = os.path.join(args["overrides"], "defaults.yaml")
    if not os.path.isfile(defaults_path):
        raise SynthError(
            "MISSING_FILE", f"overrides/defaults.yaml not found: {defaults_path}", defaults_path
        )

    def with_path(fn, path):
        try:
            return fn()
        except SynthError as exc:
            if exc.path is None:
                exc.path = path
            raise

    def load_input(fn, label):
        try:
            return fn()
        except SynthError as exc:
            if exc.code == "PARSE_ERROR":
                raise SynthError("PARSE_ERROR", f"{label} is invalid", label)
            if exc.path is None:
                exc.path = label
            raise

    base = with_path(lambda: load_yaml(base_path, SOURCE_BASE), base_path)
    defaults = with_path(
        lambda: load_yaml(defaults_path, "overrides/defaults.yaml"), defaults_path
    )
    run_layer = load_input(lambda: load_yaml(override_file, override_label), override_label)
    run_flags = None
    if flags_file is not None:
        run_flags = load_input(lambda: load_flags(flags_file, flags_label), flags_label)
    global_flags = None
    global_label = None
    if args.get("flags"):
        global_label = os.path.basename(os.path.normpath(args["flags"])) or args["flags"]
        global_flags = with_path(
            lambda: load_flags(args["flags"], global_label), args["flags"]
        )
    env = with_path(lambda: load_env(args["env"]), args["env"])

    layers = [
        (SOURCE_BASE, "base.yaml", base_path, base, True),
        ("overrides/defaults.yaml", "overrides/defaults.yaml", defaults_path, defaults, True),
        (SOURCE_HARDWARE, SOURCE_HARDWARE, args.get("hardware"), None, True),
        (override_label, override_label, override_label, run_layer, True),
        (flags_label, flags_label, flags_label, run_flags, False),
        (global_label, global_label, args.get("flags"), global_flags, False),
    ]
    resolver = FragmentResolver(args.get("fragments"))
    expanded = []
    for label, source, path, layer, must_be_object in layers:
        result = with_path(lambda: resolver.expand(layer), path)
        with_path(lambda: check_object_positions(result, label), path)
        with_path(lambda: check_fragment_positions(layer, result, label), path)
        if must_be_object and result is not None and not isinstance(result, dict):
            raise SynthError(
                "INVALID_STRUCTURE",
                f"{label} must contain an object at the top level, got {json_type(result)}",
                path,
            )
        expanded.append((source, result))

    hardware = ctx.get("hardware")
    profile_name = profile = None
    if hardware is not None:
        preliminary, _ = merge_layers(expanded)
        profile_name, profile = resolve_profile(hardware, preliminary, env)
        hw_defaults = profile.get("defaults")
        if hw_defaults is not None:
            hw_defaults = with_path(lambda: resolver.expand(hw_defaults), args.get("hardware"))
            expanded[2] = (f"{SOURCE_HARDWARE}#{profile_name}", hw_defaults)

    merged, conflicts = merge_layers(expanded)
    merged = inject_defaults(merged, expanded[1][1])
    lines = _warning_lines(entry["run_id"], resolver, conflicts)
    try:
        merged = with_path(lambda: interpolate(merged, env), override_label)
        with_path(lambda: validate(merged), override_label)
        spec_text = with_path(lambda: canonical_json(merged), override_label)
    except SynthError as exc:
        raise RunFailure([(exc.code, exc.message, exc.path)], lines, len(conflicts))

    blocking = []
    if profile is not None:
        blocking += check_hardware(merged, profile_name, profile)
    blocking += check_schema(merged, ctx.get("schema"))
    if blocking:
        raise RunFailure(blocking, lines, len(conflicts))
    return spec_text, lines, len(conflicts)


def _warning_lines(run_id, resolver, conflicts):
    # Sort keys: fragment notices by full text; conflicts by their pointer prefix,
    # with ties (same pointer) kept in layer application order.
    keyed = [
        ((f"FRAGMENT_DEPRECATED {run_id} {name} {reason}".rstrip(), 0),
         f"FRAGMENT_DEPRECATED {run_id} {name} {reason}".rstrip())
        for name, reason in resolver.deprecations()
    ]
    keyed += [
        ((f"CONFLICT {run_id} {pointer} ", idx),
         f"CONFLICT {run_id} {pointer} {loser} -> {winner}")
        for idx, (pointer, loser, winner) in enumerate(conflicts)
    ]
    keyed.sort(key=lambda item: item[0])
    return [line for _key, line in keyed]


def run_manifest(args):
    out_dir = args["out"]
    manifest_path = args["manifest"]
    try:
        runs = parse_manifest(manifest_path)
    except SynthError as exc:
        try:
            _write_violations(
                out_dir, [_violation(None, exc.code, exc.message, exc.path or manifest_path)]
            )
        except OSError:
            pass
        raise
    manifest_dir = os.path.dirname(os.path.abspath(manifest_path))
    try:
        ctx = {
            "schema": load_schema(args.get("schema")),
            "hardware": load_hardware(args.get("hardware")),
        }
    except SynthError as exc:
        try:
            _write_violations(out_dir, [_violation(None, exc.code, exc.message, exc.path)])
        except OSError:
            pass
        raise

    os.makedirs(os.path.join(out_dir, "out"), exist_ok=True)
    summary_runs = []
    all_warnings = []
    violations = []
    succeeded = 0
    for entry in runs:
        run_id = entry["run_id"]
        try:
            spec_text, warnings, conflicts = synthesize_run(args, entry, manifest_dir, ctx)
        except RunFailure as exc:
            for code, message, path in exc.violations:
                violations.append(_violation(run_id, code, message, path))
            all_warnings.extend(exc.warnings)
            summary_runs.append(
                {"run_id": run_id, "status": "error", "warnings": len(exc.warnings),
                 "conflicts": exc.conflicts, "notes": entry["notes"]}
            )
            continue
        except SynthError as exc:
            violations.append(
                _violation(run_id, exc.code, exc.message, exc.path or entry["override_path"])
            )
            summary_runs.append(
                {"run_id": run_id, "status": "error", "warnings": 0,
                 "conflicts": 0, "notes": entry["notes"]}
            )
            continue
        _write_text(os.path.join(out_dir, "out", f"{run_id}.json"), spec_text)
        succeeded += 1
        all_warnings.extend(warnings)
        summary_runs.append(
            {"run_id": run_id, "status": "ok", "warnings": len(warnings),
             "conflicts": conflicts, "notes": entry["notes"]}
        )

    summary = {
        "total_runs": len(runs),
        "succeeded": succeeded,
        "failed": len(runs) - succeeded,
        "runs": summary_runs,
    }
    _write_text(
        os.path.join(out_dir, "summary.json"),
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
    )
    _write_text(
        os.path.join(out_dir, "warnings.txt"),
        "".join(w + "\n" for w in all_warnings) or "\n",
    )
    if succeeded == 0:
        message = f"all {len(runs)} run(s) failed"
        _write_violations(out_dir, violations)
        raise SynthError("RUN_FAILURE", message)
    _write_violations(out_dir, violations)
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        rc = run(argv)
    except SynthError as exc:
        envelope = {"error": {"code": exc.code, "message": exc.message}}
        sys.stderr.write(json.dumps(envelope, ensure_ascii=False) + "\n")
        return 1
    return 0 if rc is None else rc


if __name__ == "__main__":
    sys.exit(main())
