#!/usr/bin/env python3
"""synth_configs: merge layered YAML/JSON inputs into a canonical experiment spec."""

import copy
import csv
import io
import json
import math
import os
import re
import sys

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None


class SynthError(Exception):
    def __init__(self, code, message, path=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.path = path


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

KNOWN_FLAGS = ("--base", "--overrides", "--fragments", "--flags", "--env", "--out")
ALL_FLAGS = KNOWN_FLAGS + ("--manifest", "--schema", "--hardware")
MANIFEST_REQUIRED = ("--base", "--overrides", "--fragments", "--manifest", "--out")


def parse_args(argv):
    values = {}
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg.startswith("--") and "=" in arg:
            name, value = arg.split("=", 1)
            i += 1
        else:
            name = arg
            if name not in ALL_FLAGS:
                if name.startswith("-"):
                    raise SynthError("INVALID_INPUT", "unknown flag: %s" % name)
                raise SynthError("INVALID_INPUT", "unexpected argument or subcommand: %s" % name)
            if i + 1 >= len(argv):
                raise SynthError("INVALID_INPUT", "flag %s requires a value" % name)
            value = argv[i + 1]
            i += 2
        if name not in ALL_FLAGS:
            raise SynthError("INVALID_INPUT", "unknown flag: %s" % name)
        if name in ("--out", "--manifest", "--schema", "--hardware") and name in values:
            raise SynthError("INVALID_INPUT", "duplicate %s flag" % name)
        values[name] = value
    required = MANIFEST_REQUIRED if "--manifest" in values else KNOWN_FLAGS
    for flag in values:
        if values[flag] == "":
            raise SynthError("INVALID_INPUT", "flag %s requires a non-empty value" % flag)
    for flag in required:
        if flag not in values:
            raise SynthError("INVALID_INPUT", "missing required flag %s" % flag)
        if values[flag] == "":
            raise SynthError("INVALID_INPUT", "flag %s requires a non-empty value" % flag)
    return values


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

def _build_loader():
    class StrictLoader(yaml.SafeLoader):
        pass

    # Drop timestamp resolution: keep only standard JSON types.
    resolvers = {}
    for ch, entries in yaml.SafeLoader.yaml_implicit_resolvers.items():
        kept = [(tag, rx) for tag, rx in entries if tag != "tag:yaml.org,2002:timestamp"]
        if kept:
            resolvers[ch] = kept
    StrictLoader.yaml_implicit_resolvers = resolvers
    # YAML 1.2 floats: accept exponent forms without a dot (e.g. 3e-4, 1E5),
    # which YAML 1.1 / PyYAML would otherwise leave as strings.
    StrictLoader.add_implicit_resolver(
        "tag:yaml.org,2002:float",
        re.compile(r"^(?:[-+]?(?:[0-9][0-9_]*(?:\.[0-9_]*)?|\.[0-9_]+)[eE][-+]?[0-9]+)$"),
        list("-+0123456789."))

    def construct_mapping(loader, node, deep=False):
        if not isinstance(node, yaml.MappingNode):
            raise yaml.constructor.ConstructorError(
                None, None, "expected a mapping node", node.start_mark)
        seen = set()
        for key_node, _ in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                continue
            key = loader.construct_object(key_node, deep=True)
            try:
                hash(key)
            except TypeError:
                raise yaml.constructor.ConstructorError(
                    "while constructing a mapping", node.start_mark,
                    "found unhashable key", key_node.start_mark)
            norm = _key_to_str(key)
            if norm in seen:
                raise yaml.constructor.ConstructorError(
                    "while constructing a mapping", node.start_mark,
                    "found duplicate key %r" % (norm,), key_node.start_mark)
            seen.add(norm)
        loader.flatten_mapping(node)
        result = {}
        for key_node, value_node in node.value:
            key = loader.construct_object(key_node, deep=True)
            value = loader.construct_object(value_node, deep=deep)
            result[_key_to_str(key)] = value
        return result

    StrictLoader.add_constructor("tag:yaml.org,2002:map", construct_mapping)
    return StrictLoader


def _key_to_str(key):
    if isinstance(key, str):
        return key
    if key is None:
        return "null"
    if isinstance(key, bool):
        return "true" if key else "false"
    if isinstance(key, (int, float)):
        return json.dumps(key)
    raise yaml.constructor.ConstructorError(None, None, "unsupported key type %r" % (key,), None)


_LOADER = None


def _check_json_types(value, label):
    if value is None or isinstance(value, (bool, int, str)):
        return
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            raise SynthError("PARSE_ERROR", "%s: non-finite numbers are not supported" % label)
        return
    if isinstance(value, list):
        for item in value:
            _check_json_types(item, label)
        return
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str):
                raise SynthError("PARSE_ERROR", "%s: non-string key" % label)
            _check_json_types(v, label)
        return
    raise SynthError("PARSE_ERROR", "%s: unsupported value type %s" % (label, type(value).__name__))


def read_text(path, label):
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        raise SynthError("MISSING_FILE", "%s could not be read: %s" % (label, exc))
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise SynthError("PARSE_ERROR", "%s is not valid UTF-8" % label)
    if text.startswith("﻿"):
        text = text[1:]
    return text


def parse_yaml(text, label):
    global _LOADER
    if _LOADER is None:
        _LOADER = _build_loader()
    try:
        data = yaml.load(text, Loader=_LOADER)
    except SynthError:
        raise
    except Exception as exc:  # yaml.YAMLError, RecursionError, etc.
        msg = str(exc).replace("\n", " ")
        raise SynthError("PARSE_ERROR", "failed to parse %s: %s" % (label, msg))
    _check_json_types(data, label)
    return data


def parse_json(text, label):
    def pairs_hook(pairs):
        result = {}
        for k, v in pairs:
            if k in result:
                raise SynthError("PARSE_ERROR", "%s: duplicate key %r" % (label, k))
            result[k] = v
        return result

    def bad_constant(name):
        raise SynthError("PARSE_ERROR", "%s: invalid constant %s" % (label, name))

    try:
        return json.loads(text, object_pairs_hook=pairs_hook, parse_constant=bad_constant)
    except SynthError:
        raise
    except Exception as exc:
        raise SynthError("PARSE_ERROR", "failed to parse %s: %s" % (label, exc))


def is_file(path):
    return os.path.isfile(path)


# ---------------------------------------------------------------------------
# Fragments
# ---------------------------------------------------------------------------

_FRAGMENT_RE = re.compile(r"^\{\{\s*fragment\s*:\s*(.*?)\s*\}\}$", re.S)
_FRAGMENT_NAME_RE = re.compile(r"^[a-z0-9_]+$")
_TEMPLATE_RE = re.compile(r"^\{\{\s*[A-Za-z_][\w-]*\s*:.*\}\}$", re.S)


def _reason_text(reason):
    if isinstance(reason, str):
        return reason
    return json.dumps(reason, sort_keys=True, ensure_ascii=False)


class FragmentResolver:
    def __init__(self, fragments_dir):
        self.dir = fragments_dir
        self.cache = {}
        self.warned = set()
        self.warnings = []
        # path tuple -> json type of fragment content inlined at that path
        self.inlined = {}
        self.meta = self._load_meta()

    def _load_meta(self):
        path = os.path.join(self.dir, "meta.yaml")
        if not is_file(path):
            return {}
        try:
            data = parse_yaml(read_text(path, "fragments/meta.yaml"), "fragments/meta.yaml")
        except SynthError as exc:
            raise _with_path(exc, "fragments/meta.yaml")
        return data if isinstance(data, dict) else {}

    def _reason(self, name, content_meta):
        entry = self.meta.get(name)
        if isinstance(entry, dict) and entry.get("deprecated_reason") is not None:
            return entry["deprecated_reason"]
        if isinstance(content_meta, dict) and content_meta.get("deprecated_reason") is not None:
            return content_meta["deprecated_reason"]
        return None

    def _load(self, name):
        if name in self.cache:
            return self.cache[name]
        path = os.path.join(self.dir, name + ".yaml")
        if not is_file(path):
            raise SynthError("UNKNOWN_FRAGMENT",
                             "fragment '%s' not found (expected %s)" % (name, path))
        label = "fragments/%s.yaml" % name
        try:
            data = parse_yaml(read_text(path, label), label)
        except SynthError as exc:
            raise _with_path(exc, label)
        content_meta = None
        if isinstance(data, dict) and "_meta" in data:
            content_meta = data["_meta"]
            data = {k: v for k, v in data.items() if k != "_meta"}
        self.cache[name] = (data, content_meta)
        return self.cache[name]

    @staticmethod
    def placeholder_name(value):
        if not isinstance(value, str) or "{{" not in value:
            return None
        m = _FRAGMENT_RE.match(value.strip())
        if not m:
            if re.search(r"\{\{\s*fragment\s*:", value) or _TEMPLATE_RE.match(value.strip()):
                raise SynthError("INVALID_TEMPLATE",
                                 "invalid template %r (expected {{fragment:<name>}} as the entire value)" % value)
            return None
        name = m.group(1)
        if not _FRAGMENT_NAME_RE.match(name):
            raise SynthError("INVALID_TEMPLATE", "invalid fragment name %r" % name)
        return name

    def expand(self, value, path=(), stack=()):
        name = self.placeholder_name(value)
        if name is not None:
            if name in stack:
                cycle = list(stack[stack.index(name):]) + [name]
                raise SynthError("FRAGMENT_CYCLE",
                                 "fragment cycle detected: %s" % " -> ".join(cycle))
            data, content_meta = self._load(name)
            reason = self._reason(name, content_meta)
            if reason is not None and name not in self.warned:
                self.warned.add(name)
                self.warnings.append("FRAGMENT_DEPRECATED %s %s" % (name, _reason_text(reason)))
            result = self.expand(data, path, stack + (name,))
            self.inlined[tuple(path)] = json_type(result)
            return result
        if isinstance(value, dict):
            return {k: self.expand(value[k], path + (k,), stack) for k in value}
        if isinstance(value, list):
            return [self.expand(v, path + (str(i),), stack) for i, v in enumerate(value)]
        return value


# ---------------------------------------------------------------------------
# Environment interpolation
# ---------------------------------------------------------------------------

_ENV_RE = re.compile(r"\$\{([^}]*)\}")


def interpolate(value, env, path=()):
    if isinstance(value, str):
        if "${" not in value:
            return value

        def repl(m):
            key = m.group(1).strip()
            if key not in env:
                raise SynthError("UNKNOWN_ENV_VAR", "%s is not defined" % key, pointer(path))
            return env[key]
        return _ENV_RE.sub(repl, value)
    if isinstance(value, dict):
        return {k: interpolate(v, env, path + (k,)) for k, v in value.items()}
    if isinstance(value, list):
        return [interpolate(v, env, path + (str(i),)) for i, v in enumerate(value)]
    return value


# ---------------------------------------------------------------------------
# Merge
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
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def pointer(path):
    if not path:
        return ""
    return "".join("/" + p.replace("~", "~0").replace("/", "~1") for p in path)


class Merger:
    def __init__(self, inlined=None):
        self.inlined = inlined or {}
        self.doc = None
        self.has_doc = False
        self.prov = {}  # tuple(path) -> source that last set value at path
        self.conflicts = []  # (pointer, loser, winner)

    def _source_of(self, path):
        p = tuple(path)
        while True:
            if p in self.prov:
                return self.prov[p]
            if not p:
                return None
            p = p[:-1]

    def _set_prov(self, path, source):
        p = tuple(path)
        for key in [k for k in self.prov if k[:len(p)] == p]:
            del self.prov[key]
        self.prov[p] = source

    def apply(self, layer, source):
        if not self.has_doc:
            self.doc = layer
            self.has_doc = True
            self._set_prov((), source)
            return
        self.doc = self._merge(self.doc, layer, (), source)

    def _merge(self, low, high, path, source):
        if isinstance(low, dict) and isinstance(high, dict):
            result = dict(low)
            for key in sorted(high):
                sub = path + (key,)
                if key in result:
                    result[key] = self._merge(result[key], high[key], sub, source)
                else:
                    result[key] = high[key]
                    self._set_prov(sub, source)
            return result
        if json_type(low) != json_type(high):
            loser = self._source_of(path)
            self.conflicts.append((pointer(path), loser, source))
        self._set_prov(path, source)
        return high


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def _check_template_positions(doc, inlined):
    """Fragments inlined where an object is required must not be arrays/scalars."""
    def bad(path, value):
        if tuple(path) in inlined and not isinstance(value, dict) and value is not None:
            raise SynthError("INVALID_TEMPLATE",
                             "fragment at %s evaluates to %s where an object is required"
                             % (pointer(path), json_type(value)))
    for key in ("training", "resources"):
        if key in doc:
            bad((key,), doc[key])
    res = doc.get("resources")
    if isinstance(res, dict) and isinstance(res.get("accelerators"), list):
        for i, item in enumerate(res["accelerators"]):
            bad(("resources", "accelerators", str(i)), item)


def is_positive_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def validate(doc, profile_resolved=False):
    if not isinstance(doc, dict):
        raise SynthError("INVALID_STRUCTURE",
                         "merged document must be an object, got %s" % json_type(doc), "")

    if "experiment_name" not in doc or doc["experiment_name"] is None:
        raise SynthError("MISSING_KEY", "experiment_name is required", "/experiment_name")
    name = doc["experiment_name"]
    if not isinstance(name, str):
        raise SynthError("INVALID_VALUE", "experiment_name must be a string", "/experiment_name")
    if not name.strip():
        raise SynthError("MISSING_KEY", "experiment_name must contain non-whitespace characters", "/experiment_name")

    if "training" not in doc or doc["training"] is None:
        raise SynthError("MISSING_KEY", "training is required", "/training")
    if not isinstance(doc["training"], dict):
        raise SynthError("INVALID_VALUE", "training must be an object", "/training")

    if "resources" not in doc or doc["resources"] is None:
        raise SynthError("MISSING_KEY", "resources is required", "/resources")
    res = doc["resources"]
    if not isinstance(res, dict):
        raise SynthError("INVALID_VALUE", "resources must be an object", "/resources")

    has_acc = "accelerators" in res
    has_profile = "profile" in res
    if not has_acc and not has_profile and not profile_resolved:
        raise SynthError("MISSING_KEY",
                         "resources must include either resources.accelerators or resources.profile", "/resources")

    if has_acc:
        acc = res["accelerators"]
        if not isinstance(acc, list):
            raise SynthError("INVALID_VALUE", "resources.accelerators must be an array", "/resources/accelerators")
        for i, item in enumerate(acc):
            if not isinstance(item, dict):
                raise SynthError("INVALID_VALUE",
                                 "resources.accelerators[%d] must be an object" % i, "/resources/accelerators/%d" % i)
            if not isinstance(item.get("type"), str):
                raise SynthError("INVALID_VALUE",
                                 "resources.accelerators[%d].type must be a string" % i, "/resources/accelerators/%d/type" % i)
            if not is_positive_int(item.get("count")):
                raise SynthError("INVALID_VALUE",
                                 "resources.accelerators[%d].count must be a positive integer" % i, "/resources/accelerators/%d/count" % i)

    if has_profile and not isinstance(res["profile"], str):
        raise SynthError("INVALID_VALUE", "resources.profile must be a string", "/resources/profile")

    if "world_size" in res and not is_positive_int(res["world_size"]):
        raise SynthError("INVALID_VALUE", "resources.world_size must be a positive integer", "/resources/world_size")


# ---------------------------------------------------------------------------
# Hardware profiles
# ---------------------------------------------------------------------------

class Hardware:
    def __init__(self, data):
        self.profiles = {}
        self.default_profile = None
        if data is None:
            return
        if not isinstance(data, dict):
            raise SynthError("INVALID_STRUCTURE",
                             "hardware.yaml must contain an object at the top level, got %s"
                             % json_type(data), "hardware.yaml")
        dp = data.get("default_profile")
        if dp is not None and not isinstance(dp, str):
            raise SynthError("INVALID_VALUE", "hardware.yaml default_profile must be a string",
                             "hardware.yaml")
        self.default_profile = dp
        if isinstance(data.get("profiles"), dict):
            source = data["profiles"]
        else:
            source = {k: v for k, v in data.items() if k != "default_profile"}
        for name, entry in source.items():
            if isinstance(entry, dict):
                self.profiles[name] = entry

    def lookup(self, name):
        if not isinstance(name, str):
            return None
        return self.profiles.get(name)


def load_hardware(path):
    if not is_file(path):
        raise SynthError("MISSING_FILE", "hardware.yaml not found", "hardware.yaml")
    try:
        data = parse_yaml(read_text(path, "hardware.yaml"), "hardware.yaml")
    except SynthError as exc:
        raise _with_path(exc, "hardware.yaml")
    return Hardware(data)


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _lookup_field(doc, field):
    """Resolve a constraint field name to (pointer_path_tuple, value) or None."""
    if "/" in field or "." in field:
        parts = [p for p in re.split(r"[./]", field) if p]
        cur = doc
        for p in parts:
            if isinstance(cur, dict) and p in cur:
                cur = cur[p]
            else:
                return None
        return tuple(parts), cur
    for section in ("resources", "training"):
        sec = doc.get(section)
        if isinstance(sec, dict) and field in sec:
            return (section, field), sec[field]
    if field in doc:
        return (field,), doc[field]
    return None


def _fmt_num(value):
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _check_rule(doc, field, kind, limit, profile_name, label):
    if not _is_number(limit):
        return []
    found = _lookup_field(doc, field)
    if found is None:
        return []
    path, value = found
    if not _is_number(value):
        return []
    dotted = ".".join(path)
    msg = None
    field_name = path[-1]
    if kind == "multiple_of":
        if limit != 0 and value % limit != 0:
            msg = "%s must be multiple of %s" % (field_name, _fmt_num(limit))
    elif kind == "max":
        if value > limit:
            msg = "%s exceeds %s %s" % (field_name, label, _fmt_num(limit))
    elif kind == "min":
        if value < limit:
            msg = "%s is below %s %s" % (field_name, label, _fmt_num(limit))
    if msg is None:
        return []
    return [SynthError("HARDWARE_CONSTRAINT", msg, pointer(path))]


_RULE_PATTERNS = (
    (re.compile(r"^(.+)_multiple_of$"), "multiple_of"),
    (re.compile(r"^max_(.+)$"), "max"),
    (re.compile(r"^(.+)_max$"), "max"),
    (re.compile(r"^min_(.+)$"), "min"),
    (re.compile(r"^(.+)_min$"), "min"),
)
_DICT_RULES = {"multiple_of": "multiple_of", "max": "max", "maximum": "max",
               "min": "min", "minimum": "min"}


def check_constraints(doc, profile, profile_name):
    errors = []
    if "max_world_size" in profile:
        errors.extend(_check_rule(doc, "resources.world_size", "max", profile["max_world_size"],
                                  profile_name, "max_world_size"))
    constraints = profile.get("constraints")
    if isinstance(constraints, dict):
        for key in constraints:
            limit = constraints[key]
            if isinstance(limit, dict):
                for sub in limit:
                    kind = _DICT_RULES.get(sub)
                    if kind:
                        errors.extend(_check_rule(doc, key, kind, limit[sub], profile_name,
                                                  "%s.%s" % (key, sub)))
                continue
            for rx, kind in _RULE_PATTERNS:
                m = rx.match(key)
                if m:
                    errors.extend(_check_rule(doc, m.group(1), kind, limit, profile_name, key))
                    break
    elif isinstance(constraints, list):
        for item in constraints:
            if isinstance(item, dict):
                errors.extend(check_constraints(doc, {"constraints": item}, profile_name))
    # De-duplicate identical violations (e.g. max_world_size listed twice).
    seen = set()
    unique = []
    for e in errors:
        k = (e.path, e.message)
        if k not in seen:
            seen.add(k)
            unique.append(e)
    return unique


# ---------------------------------------------------------------------------
# JSON Schema
# ---------------------------------------------------------------------------

class SchemaChecker:
    def __init__(self, schema):
        try:
            import jsonschema
        except ImportError:
            raise SynthError("INVALID_INPUT", "the jsonschema package is required but not installed")
        try:
            jsonschema.Draft7Validator.check_schema(schema)
        except jsonschema.exceptions.SchemaError as exc:
            raise SynthError("PARSE_ERROR", "schema.json is not a valid JSON Schema: %s"
                             % exc.message, "schema.json")
        self.validator = jsonschema.Draft7Validator(schema)

    def check(self, doc):
        errors = []
        try:
            raw = list(self.validator.iter_errors(doc))
        except Exception as exc:  # e.g. unresolvable $ref
            return [SynthError("SCHEMA_ERROR", "schema evaluation failed: %s" % exc, "")]
        for err in raw:
            path = pointer([str(p) for p in err.absolute_path])
            errors.append(SynthError("SCHEMA_ERROR", err.message, path))
        errors.sort(key=lambda e: (e.path, e.message))
        return errors


def load_schema(path):
    if not is_file(path):
        raise SynthError("MISSING_FILE", "schema.json not found", "schema.json")
    try:
        text = read_text(path, "schema.json")
        if not text.strip():
            raise SynthError("PARSE_ERROR", "schema.json is empty", "schema.json")
        data = parse_json(text, "schema.json")
    except SynthError as exc:
        raise _with_path(exc, "schema.json")
    if not isinstance(data, (dict, bool)):
        raise SynthError("PARSE_ERROR", "schema.json must contain an object", "schema.json")
    return SchemaChecker(data)


# ---------------------------------------------------------------------------
# Main pipeline
# ---------------------------------------------------------------------------

def _clean_env_value(value):
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    m = re.match(r"^(['\"])(.*?)\1\s+#.*$", value)
    if m:
        return m.group(2)
    m = re.search(r"\s+#", value)
    if m:
        value = value[:m.start()].rstrip()
    return value


def parse_env(path):
    env = {}
    if not is_file(path):
        return env
    try:
        with open(path, "rb") as fh:
            text = fh.read().decode("utf-8", errors="replace")
        if text.startswith("\ufeff"):
            text = text[1:]
    except OSError:
        return env
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        if not key:
            continue
        env[key] = _clean_env_value(value)
    return _resolve_env_refs(env)


def _resolve_env_refs(env):
    """Resolve ${OTHER} references inside env values; unknown/cyclic refs stay literal."""
    resolved = {}

    def resolve(key, stack):
        if key in resolved:
            return resolved[key]
        value = env[key]
        if "${" not in value:
            resolved[key] = value
            return value

        def repl(m):
            ref = m.group(1).strip()
            if ref in env and ref not in stack:
                return resolve(ref, stack + (ref,))
            return m.group(0)
        out = _ENV_RE.sub(repl, value)
        resolved[key] = out
        return out

    for k in env:
        resolve(k, (k,))
    return resolved


def _with_path(exc, path):
    if exc.path is None:
        exc.path = path
    return exc


def _deep_set(target, parts, value):
    cur = target
    for p in parts[:-1]:
        nxt = cur.get(p)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[p] = nxt
        cur = nxt
    last = parts[-1]
    if isinstance(cur.get(last), dict) and isinstance(value, dict):
        merged = dict(cur[last])
        for k, v in value.items():
            _deep_set(merged, [k], v)
        cur[last] = merged
    else:
        cur[last] = value


def expand_dotted(value):
    """Expand dotted keys ({"a.b": 1} -> {"a": {"b": 1}}) recursively.

    Plain keys are applied first so that more specific dotted paths win.
    """
    if isinstance(value, list):
        return [expand_dotted(v) for v in value]
    if not isinstance(value, dict):
        return value
    result = {}
    dotted = []
    for key, val in value.items():
        parts = key.split(".") if "." in key else None
        if parts and all(parts):
            dotted.append((parts, expand_dotted(val)))
        else:
            _deep_set(result, [key], expand_dotted(val))
    for parts, val in dotted:
        _deep_set(result, parts, val)
    return result


def load_layer(path, label, kind, required):
    """Load a YAML/JSON layer. Returns None for absent optional or empty layers."""
    if not is_file(path):
        if required:
            raise SynthError("MISSING_FILE", "%s not found" % label, label)
        return None
    try:
        text = read_text(path, label)
        if kind == "json":
            if not text.strip():
                return None
            return expand_dotted(parse_json(text, label))
        return parse_yaml(text, label)
    except SynthError as exc:
        raise _with_path(exc, label)


def synthesize(layer_specs, fragments_dir, env, hardware=None, schema=None):
    """layer_specs: list of (data, source_label, is_defaults). Returns (doc, frag_warnings, conflicts).

    conflicts is a list of (pointer, loser, winner) tuples.

    When ``hardware`` (a Hardware instance) is given, the resolved profile's
    defaults are inserted right after the defaults layer, and the profile
    constraints are enforced. When ``schema`` (a SchemaChecker) is given, the
    final document is validated against it.

    Errors raised after a successful merge are ``StageError`` instances carrying
    the warnings/conflicts collected so far plus all violations.
    """
    if hardware is None:
        doc, warnings, conflicts, _ = merge_layers(layer_specs, fragments_dir)
        try:
            doc = interpolate(doc, env)
            validate(doc)
        except SynthError as exc:
            raise StageError([exc], warnings, conflicts)
        if schema is not None:
            errors = schema.check(doc)
            if errors:
                raise StageError(errors, warnings, conflicts)
        return doc, warnings, conflicts

    # Pass 1: merge without hardware defaults to find the profile name.
    doc0, warnings0, conflicts0, _ = merge_layers(layer_specs, fragments_dir)
    profile_name = None
    profile_explicit = False
    res0 = doc0.get("resources")
    if isinstance(res0, dict) and "profile" in res0 and res0["profile"] is not None:
        profile_explicit = True
        profile_name = res0["profile"]
        if isinstance(profile_name, str):
            try:
                profile_name = interpolate(profile_name, env, ("resources", "profile"))
            except SynthError as exc:
                raise StageError([exc], warnings0, conflicts0)
    if not profile_explicit:
        profile_name = hardware.default_profile

    if profile_explicit and not isinstance(profile_name, str):
        # Let the standard validation report the bad type.
        try:
            doc = interpolate(doc0, env)
            validate(doc)
        except SynthError as exc:
            raise StageError([exc], warnings0, conflicts0)
        profile = None
    else:
        profile = hardware.lookup(profile_name)
        if profile is None:
            if profile_name is None:
                msg = "resources.profile is not set and hardware.yaml defines no default_profile"
            else:
                msg = "Profile %s not found" % (profile_name,)
            raise StageError([SynthError("UNKNOWN_PROFILE", msg, "/resources/profile")],
                             warnings0, conflicts0)

    specs = list(layer_specs)
    if profile is not None and profile.get("defaults") is not None:
        hw_defaults = profile.get("defaults")
        insert_at = 0
        for i, spec in enumerate(specs):
            if spec[2]:
                insert_at = i + 1
        if insert_at == 0:
            insert_at = 1 if specs else 0
        specs.insert(insert_at, (expand_dotted(copy.deepcopy(hw_defaults)), "hardware.yaml", False))

    doc, warnings, conflicts, _ = merge_layers(specs, fragments_dir)
    try:
        doc = interpolate(doc, env)
        validate(doc, profile_resolved=profile is not None)
    except SynthError as exc:
        raise StageError([exc], warnings, conflicts)

    errors = []
    if profile is not None:
        errors.extend(check_constraints(doc, profile, profile_name))
    if schema is not None:
        errors.extend(schema.check(doc))
    if errors:
        raise StageError(errors, warnings, conflicts)
    return doc, warnings, conflicts


class StageError(Exception):
    """Blocking violations detected after a successful merge."""

    def __init__(self, errors, warnings, conflicts):
        super().__init__("; ".join(e.message for e in errors))
        self.errors = errors
        self.warnings = warnings
        self.conflicts = conflicts


def merge_layers(layer_specs, fragments_dir):
    resolver = FragmentResolver(fragments_dir)
    expanded = []
    defaults = None
    for layer, source, is_defaults in layer_specs:
        resolver.inlined = {}
        try:
            layer = resolver.expand(layer)
            if layer is not None and not isinstance(layer, dict):
                if () in resolver.inlined:
                    raise SynthError("INVALID_TEMPLATE",
                                     "fragment inlined at the root of %s must be an object, got %s"
                                     % (source, json_type(layer)))
                raise SynthError("INVALID_STRUCTURE",
                                 "%s must contain an object at the top level, got %s"
                                 % (source, json_type(layer)))
            if layer is not None:
                _check_template_positions(layer, resolver.inlined)
        except SynthError as exc:
            raise _with_path(exc, source)
        if is_defaults:
            defaults = layer
        expanded.append((layer, source))

    merger = Merger()
    for layer, source in expanded:
        if layer is None:
            continue  # absent / empty layer
        merger.apply(layer, source)

    doc = merger.doc if merger.has_doc else None
    if not isinstance(doc, dict):
        raise SynthError("INVALID_STRUCTURE",
                         "merged document must be an object, got %s" % json_type(doc), "")

    # Defaults injection: fill missing top-level sections only.
    if isinstance(defaults, dict):
        for key, value in defaults.items():
            if key not in doc:
                doc[key] = value

    return doc, list(resolver.warnings), list(merger.conflicts), merger


def canonical_json(doc):
    return json.dumps(doc, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), allow_nan=False) + "\n"


def warnings_text(lines):
    """Newline-delimited, always newline-terminated warnings text."""
    return "\n".join(lines) + "\n"


def write_file(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def load_env(env_path):
    if not is_file(env_path):
        raise SynthError("MISSING_FILE", "env.list not found")
    read_text(env_path, "env.list")
    return parse_env(env_path)


def run(argv):
    if yaml is None:
        raise SynthError("PARSE_ERROR", "PyYAML is required but not installed")
    args = parse_args(argv)
    if "--manifest" in args:
        return run_manifest(args)
    base_path = args["--base"]
    overrides_dir = args["--overrides"]
    flags_path = args["--flags"]
    env_path = args["--env"]
    out_dir = args["--out"]

    # Required files
    if not is_file(base_path):
        raise SynthError("MISSING_FILE", "base.yaml not found: %s" % base_path)
    defaults_path = os.path.join(overrides_dir, "defaults.yaml")
    if not is_file(defaults_path):
        raise SynthError("MISSING_FILE", "overrides/defaults.yaml not found: %s" % defaults_path)

    base_label = os.path.basename(base_path) or "base.yaml"
    flags_label = os.path.basename(flags_path) or "flags.json"
    base = load_layer(base_path, base_label, "yaml", True)
    defaults = load_layer(defaults_path, "overrides/defaults.yaml", "yaml", True)
    run_layer = load_layer(os.path.join(overrides_dir, "run.yaml"), "overrides/run.yaml",
                           "yaml", False)
    flags_layer = load_layer(flags_path, flags_label, "json", False)
    env = load_env(env_path)
    schema = load_schema(args["--schema"]) if "--schema" in args else None
    hardware = load_hardware(args["--hardware"]) if "--hardware" in args else None

    try:
        doc, frag_warnings, conflicts = synthesize(
            [(base, base_label, False), (defaults, "defaults.yaml", True),
             (run_layer, "run.yaml", False), (flags_layer, flags_label, False)],
            args["--fragments"], env, hardware=hardware, schema=schema)
    except StageError as exc:
        all_warnings = (["CONFLICT %s %s -> %s" % c
                         for c in sorted(exc.conflicts, key=lambda c: c[0])] + exc.warnings)
        try:
            if not all_warnings:
                raise exc.errors[0]
            os.makedirs(out_dir, exist_ok=True)
            stale = os.path.join(out_dir, "final_spec.json")
            if os.path.isfile(stale):
                os.remove(stale)
            write_file(os.path.join(out_dir, "warnings.txt"), warnings_text(all_warnings))
        except OSError:
            pass
        raise exc.errors[0]

    spec_text = canonical_json(doc)
    all_warnings = (["CONFLICT %s %s -> %s" % c for c in sorted(conflicts, key=lambda c: c[0])]
                    + frag_warnings)
    warn_text = warnings_text(all_warnings)

    try:
        os.makedirs(out_dir, exist_ok=True)
        write_file(os.path.join(out_dir, "final_spec.json"), spec_text)
        write_file(os.path.join(out_dir, "warnings.txt"), warn_text)
    except OSError as exc:
        raise SynthError("INVALID_INPUT", "cannot write to output directory %s: %s" % (out_dir, exc))
    return 0


# ---------------------------------------------------------------------------
# Manifest mode
# ---------------------------------------------------------------------------

_RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
MANIFEST_REQUIRED_COLUMNS = ("run_id", "override_path")


def _resolve(manifest_dir, rel):
    if os.path.isabs(rel):
        return rel
    return os.path.join(manifest_dir, rel)


def parse_manifest(manifest_path):
    """Returns list of row dicts: run_id, override_path, flags_path, notes."""
    if not is_file(manifest_path):
        raise SynthError("MISSING_FILE", "manifest not found: %s" % manifest_path, manifest_path)
    text = read_text(manifest_path, "manifest")
    try:
        rows = list(csv.reader(io.StringIO(text, newline=""), strict=True))
    except csv.Error as exc:
        raise SynthError("INVALID_MANIFEST", "malformed CSV: %s" % exc, manifest_path)

    def skip(row):
        if not row or all(not c.strip() for c in row):
            return True
        return row[0].lstrip().startswith("#")

    rows = [r for r in rows if not skip(r)]
    if not rows:
        raise SynthError("INVALID_MANIFEST", "manifest is missing a header row", manifest_path)
    header = [h.strip() for h in rows[0]]
    if header and header[0].startswith("\ufeff"):
        header[0] = header[0][1:]
    missing = [c for c in MANIFEST_REQUIRED_COLUMNS if c not in header]
    if missing:
        raise SynthError("INVALID_MANIFEST",
                         "manifest header is missing required column(s): %s" % ", ".join(missing),
                         manifest_path)
    dup_cols = sorted({h for h in header if h and header.count(h) > 1})
    if dup_cols:
        raise SynthError("INVALID_MANIFEST",
                         "manifest header has duplicate column(s): %s" % ", ".join(dup_cols),
                         manifest_path)
    idx = {h: k for k, h in enumerate(header)}

    def cell(row, name):
        k = idx.get(name)
        if k is None or k >= len(row):
            return None
        return row[k]

    result = []
    seen = set()
    for line_no, row in enumerate(rows[1:], start=2):
        run_id = (cell(row, "run_id") or "").strip()
        if not run_id:
            raise SynthError("INVALID_MANIFEST", "row %d: run_id is empty" % line_no, manifest_path)
        if not _RUN_ID_RE.match(run_id):
            raise SynthError("INVALID_MANIFEST",
                             "row %d: run_id %r contains invalid characters" % (line_no, run_id),
                             manifest_path)
        if run_id in seen:
            raise SynthError("INVALID_MANIFEST", "duplicate run_id %r" % run_id, manifest_path)
        seen.add(run_id)
        override = (cell(row, "override_path") or "").strip()
        if not override:
            raise SynthError("INVALID_MANIFEST",
                             "row %d: override_path is empty for run %s" % (line_no, run_id),
                             manifest_path)
        flags = (cell(row, "flags_path") or "").strip() or None
        notes = cell(row, "notes")
        if notes is not None and notes == "":
            notes = None
        result.append({"run_id": run_id, "override_path": override,
                       "flags_path": flags, "notes": notes})
    if not result:
        raise SynthError("INVALID_MANIFEST", "manifest contains no runs", manifest_path)
    return result


def _write_violations(out_dir, violations):
    text = "".join(json.dumps(v, ensure_ascii=False, sort_keys=False) + "\n" for v in violations)
    write_file(os.path.join(out_dir, "violations.ndjson"), text)


def _violation(run_id, exc):
    message = exc.message
    if exc.code == "PARSE_ERROR" and exc.path and not exc.path.startswith("/"):
        message = "%s is invalid" % exc.path
    return {"run_id": run_id, "code": exc.code, "message": message,
            "path": exc.path if exc.path is not None else ""}


def run_manifest(args):
    out_dir = args["--out"]
    manifest_path = args["--manifest"]
    manifest_dir = os.path.dirname(os.path.abspath(manifest_path))

    try:
        os.makedirs(os.path.join(out_dir, "out"), exist_ok=True)
    except OSError as exc:
        raise SynthError("INVALID_INPUT", "cannot write to output directory %s: %s" % (out_dir, exc))

    try:
        rows = parse_manifest(manifest_path)
        env = load_env(args["--env"]) if "--env" in args else {}
        schema = load_schema(args["--schema"]) if "--schema" in args else None
        hardware = load_hardware(args["--hardware"]) if "--hardware" in args else None
    except SynthError as exc:
        if exc.path == manifest_path:
            exc.path = os.path.basename(manifest_path)
        try:
            _write_violations(out_dir, [_violation(None, exc)])
            write_file(os.path.join(out_dir, "warnings.txt"), warnings_text([]))
            write_file(os.path.join(out_dir, "summary.json"), json.dumps(
                {"total_runs": 0, "succeeded": 0, "failed": 0, "runs": []}, indent=2) + "\n")
        except OSError:
            pass
        raise

    base_path = args["--base"]
    base_label = os.path.basename(base_path) or "base.yaml"
    defaults_path = os.path.join(args["--overrides"], "defaults.yaml")
    global_flags_path = args.get("--flags")
    global_flags_label = os.path.basename(global_flags_path) if global_flags_path else None

    def load_global_flags():
        if not global_flags_path or not is_file(global_flags_path):
            return None
        try:
            with open(global_flags_path, "rb"):
                pass
        except OSError:
            return None  # present but unreadable: skipped
        return load_layer(global_flags_path, global_flags_label, "json", False)

    summary_runs = []
    all_warnings = []
    violations = []
    succeeded = 0

    for row in rows:
        run_id = row["run_id"]
        warnings = []
        conflicts = []
        try:
            override_full = _resolve(manifest_dir, row["override_path"])
            if not is_file(override_full):
                raise SynthError("MISSING_FILE", "%s not found" % row["override_path"],
                                 row["override_path"])
            flags_full = None
            if row["flags_path"]:
                flags_full = _resolve(manifest_dir, row["flags_path"])
                if not is_file(flags_full):
                    raise SynthError("MISSING_FILE", "%s not found" % row["flags_path"],
                                     row["flags_path"])
            base = load_layer(base_path, base_label, "yaml", True)
            defaults = load_layer(defaults_path, "overrides/defaults.yaml", "yaml", True)
            override = load_layer(override_full, row["override_path"], "yaml", True)
            flags = None
            if flags_full:
                flags = load_layer(flags_full, row["flags_path"], "json", True)
            gflags = load_global_flags()
            specs = [(base, base_label, False), (defaults, "defaults.yaml", True),
                     (override, row["override_path"], False)]
            if row["flags_path"]:
                specs.append((flags, row["flags_path"], False))
            if global_flags_label:
                specs.append((gflags, global_flags_label, False))
            def fmt_warnings(frag_warnings, conflicts):
                return (["CONFLICT %s %s %s -> %s" % (run_id, ptr, loser, winner)
                         for ptr, loser, winner in sorted(conflicts, key=lambda c: c[0])]
                        + ["FRAGMENT_DEPRECATED %s %s" % (run_id, w[len("FRAGMENT_DEPRECATED "):])
                           for w in frag_warnings])
            try:
                doc, frag_warnings, conflicts = synthesize(
                    specs, args["--fragments"], env, hardware=hardware, schema=schema)
            except StageError as stage:
                status = "error"
                conflicts = stage.conflicts
                warnings = fmt_warnings(stage.warnings, stage.conflicts)
                for err in stage.errors:
                    violations.append(_violation(run_id, err))
            else:
                spec_text = canonical_json(doc)
                warnings = fmt_warnings(frag_warnings, conflicts)
                write_file(os.path.join(out_dir, "out", run_id + ".json"), spec_text)
                status = "ok"
                succeeded += 1
        except SynthError as exc:
            status = "error"
            warnings = []
            conflicts = []
            violations.append(_violation(run_id, exc))
        except (OSError, ValueError, RecursionError) as exc:
            status = "error"
            warnings = []
            conflicts = []
            violations.append({"run_id": run_id, "code": "INVALID_INPUT",
                               "message": str(exc), "path": ""})
        if status == "error":
            stale = os.path.join(out_dir, "out", run_id + ".json")
            try:
                if os.path.isfile(stale):
                    os.remove(stale)
            except OSError:
                pass
        all_warnings.extend(warnings)
        summary_runs.append({
            "run_id": run_id,
            "status": status,
            "warnings": len(warnings),
            "conflicts": len(conflicts),
            "notes": row["notes"],
        })

    summary = {
        "total_runs": len(rows),
        "succeeded": succeeded,
        "failed": len(rows) - succeeded,
        "runs": summary_runs,
    }
    failure = None
    if succeeded == 0:
        failure = SynthError("RUN_FAILURE", "all %d run(s) failed" % len(rows),
                             os.path.basename(manifest_path))
    try:
        write_file(os.path.join(out_dir, "summary.json"),
                   json.dumps(summary, indent=2, ensure_ascii=False) + "\n")
        write_file(os.path.join(out_dir, "warnings.txt"), warnings_text(all_warnings))
        _write_violations(out_dir, violations)
    except OSError as exc:
        raise SynthError("INVALID_INPUT", "cannot write to output directory %s: %s" % (out_dir, exc))

    if failure is not None:
        raise failure
    return 0


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    try:
        run(argv)
    except SynthError as exc:
        envelope = {"error": {"code": exc.code, "message": exc.message}}
        sys.stderr.write(json.dumps(envelope) + "\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
