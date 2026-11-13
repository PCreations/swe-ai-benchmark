#!/usr/bin/env python3
"""synth_configs: merge layered YAML/JSON inputs into a canonical experiment spec."""
import copy
import csv
import io
import json
import os
import re
import sys

import yaml

import schema_validator


class SynthError(Exception):
    def __init__(self, code, message, path=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.path = path


class RunViolations(SynthError):
    """Blocking violations detected after a successful merge (hardware / schema).

    Carries the run's non-blocking warnings so summary counts are preserved.
    """

    def __init__(self, violations, frag_warnings, conflicts):
        code, message, path = violations[0]
        super().__init__(code, message, path)
        self.violations = violations
        self.frag_warnings = frag_warnings
        self.conflicts = conflicts


# --------------------------------------------------------------------- CLI

REQUIRED_FLAGS = ("--base", "--overrides", "--fragments", "--flags", "--env", "--out")
KNOWN_FLAGS = REQUIRED_FLAGS + ("--manifest", "--schema", "--hardware")
NO_DUPLICATE_FLAGS = ("--out", "--manifest", "--schema", "--hardware")


def parse_args(argv):
    values = {}
    i = 0
    while i < len(argv):
        tok = argv[i]
        if not tok.startswith("--"):
            raise SynthError("INVALID_INPUT", "unexpected argument or subcommand: %r" % tok)
        if "=" in tok:
            name, value = tok.split("=", 1)
            i += 1
        else:
            name = tok
            if i + 1 >= len(argv):
                raise SynthError("INVALID_INPUT", "flag %s requires a value" % name)
            value = argv[i + 1]
            i += 2
        if name not in KNOWN_FLAGS:
            raise SynthError("INVALID_INPUT", "unknown flag: %s" % name)
        if name in NO_DUPLICATE_FLAGS and name in values:
            raise SynthError("INVALID_INPUT", "flag %s may only be given once" % name)
        values[name] = value
    missing = [f for f in REQUIRED_FLAGS if f not in values]
    if missing:
        raise SynthError("INVALID_INPUT", "missing required flag(s): %s" % ", ".join(missing))
    return values


# ----------------------------------------------------------------- parsing


class StrictLoader(yaml.SafeLoader):
    """SafeLoader restricted to JSON types and rejecting duplicate keys."""


# Restrict implicit resolvers: no timestamps; JSON-ish booleans/null only.
StrictLoader.yaml_implicit_resolvers = {}
for _ch, _resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items():
    kept = [(tag, rx) for tag, rx in _resolvers
            if tag not in ("tag:yaml.org,2002:timestamp",
                           "tag:yaml.org,2002:bool",
                           "tag:yaml.org,2002:null")]
    if kept:
        StrictLoader.yaml_implicit_resolvers[_ch] = kept
StrictLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool",
    re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
    list("tTfF"))
StrictLoader.add_implicit_resolver(
    "tag:yaml.org,2002:null",
    re.compile(r"^(?:~|null|Null|NULL|)$"),
    ["~", "n", "N", ""])


def _construct_bool(loader, node):
    return loader.construct_scalar(node).lower() == "true"


def _construct_mapping(loader, node, deep=False):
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
                None, None, "unhashable mapping key", key_node.start_mark)
        if key in seen:
            raise yaml.constructor.ConstructorError(
                None, None, "duplicate key %r" % (key,), key_node.start_mark)
        seen.add(key)
    loader.flatten_mapping(node)
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=True)
        if not isinstance(key, str):
            key = json.dumps(key) if not isinstance(key, (int, float)) else str(key)
            if key in ('"true"', '"false"'):
                key = key.strip('"')
        result[key] = loader.construct_object(value_node, deep=True)
    return result


StrictLoader.add_constructor("tag:yaml.org,2002:bool", _construct_bool)
StrictLoader.add_constructor("tag:yaml.org,2002:map", _construct_mapping)


def _reject_non_json(loader, node):
    raise yaml.constructor.ConstructorError(
        None, None, "unsupported YAML type %s" % node.tag, node.start_mark)


for _tag in ("tag:yaml.org,2002:timestamp", "tag:yaml.org,2002:binary",
             "tag:yaml.org,2002:set", "tag:yaml.org,2002:omap",
             "tag:yaml.org,2002:pairs"):
    StrictLoader.add_constructor(_tag, _reject_non_json)
StrictLoader.add_constructor(None, _reject_non_json)


def _check_json_values(value, label):
    if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
        raise SynthError("PARSE_ERROR", "%s: non-finite numbers are not allowed" % label,
                         label)
    if isinstance(value, dict):
        for v in value.values():
            _check_json_values(v, label)
    elif isinstance(value, list):
        for v in value:
            _check_json_values(v, label)


def read_text(path, label):
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        raise SynthError("MISSING_FILE", "%s could not be read (%s): %s" % (label, path, exc),
                         label)
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise SynthError("PARSE_ERROR", "%s is not valid UTF-8: %s" % (label, exc), label)


def parse_yaml(text, label):
    try:
        docs = list(yaml.load_all(text, Loader=StrictLoader))
    except yaml.YAMLError as exc:
        msg = " ".join(str(exc).split())
        raise SynthError("PARSE_ERROR", "%s: invalid YAML: %s" % (label, msg), label)
    except RecursionError:
        raise SynthError("PARSE_ERROR", "%s: YAML nesting too deep" % label, label)
    if len(docs) > 1:
        raise SynthError("PARSE_ERROR", "%s: multiple YAML documents are not supported" % label,
                         label)
    value = docs[0] if docs else None
    _check_json_values(value, label)
    return value


def _json_pairs(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("duplicate key %r" % k)
        result[k] = v
    return result


def _reject_constant(name):
    raise ValueError("invalid constant %s" % name)


def parse_json(text, label):
    try:
        return json.loads(text, object_pairs_hook=_json_pairs, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        raise SynthError("PARSE_ERROR", "%s: invalid JSON: %s" % (label, exc), label)


def parse_env(path):
    """Parse KEY=VALUE lines; blank lines and '#' comments are ignored."""
    if not os.path.isfile(path):
        raise SynthError("MISSING_FILE", "env.list not found: %s" % path)
    text = read_text(path, "env.list")
    env = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = line.lstrip().split("=", 1)
        env[key.strip()] = value.rstrip("\r")
    return env


# --------------------------------------------------------------- fragments

FRAGMENT_RE = re.compile(r"^\{\{fragment:(.*)\}\}$", re.S)
FRAGMENT_NAME_RE = re.compile(r"^[a-z0-9_]+$")
OBJECT_REQUIRED = ("", "/training", "/resources")


class FragmentResolver:
    def __init__(self, fragments_dir, prefix=""):
        self.dir = fragments_dir
        self.prefix = prefix
        self.cache = {}
        self.warned = set()
        self.warnings = []
        self.meta = self._load_meta()

    def _load_meta(self):
        path = os.path.join(self.dir, "meta.yaml")
        if not os.path.isfile(path):
            return {}
        meta = parse_yaml(read_text(path, "fragments/meta.yaml"), "fragments/meta.yaml")
        return meta if isinstance(meta, dict) else {}

    def _load(self, name):
        if name not in self.cache:
            path = os.path.join(self.dir, name + ".yaml")
            if not os.path.isfile(path):
                raise SynthError("UNKNOWN_FRAGMENT",
                                 "fragment %r not found in fragments directory" % name)
            label = "fragments/%s.yaml" % name
            value = parse_yaml(read_text(path, label), label)
            if isinstance(value, dict):
                value.pop("_meta", None)
            self.cache[name] = value
        return self.cache[name]

    def _note_use(self, name):
        entry = self.meta.get(name)
        if name in self.warned or not isinstance(entry, dict):
            return
        reason = entry.get("deprecated_reason")
        if reason is None:
            return
        self.warned.add(name)
        self.warnings.append("FRAGMENT_DEPRECATED %s%s %s" % (self.prefix, name, reason))

    def expand(self, value, pointer="", stack=()):
        if isinstance(value, dict):
            return {k: self.expand(v, pointer + "/" + escape_pointer_token(k), stack)
                    for k, v in value.items()}
        if isinstance(value, list):
            return [self.expand(v, pointer + "/" + str(i), stack)
                    for i, v in enumerate(value)]
        if isinstance(value, str):
            m = FRAGMENT_RE.match(value)
            if m:
                return self._inline(m.group(1), pointer, stack)
        return value

    def _inline(self, name, pointer, stack):
        if not FRAGMENT_NAME_RE.match(name):
            raise SynthError("INVALID_TEMPLATE",
                             "invalid fragment name %r (allowed: a-z, 0-9, _)" % name)
        if name in stack:
            cycle = list(stack[stack.index(name):]) + [name]
            raise SynthError("FRAGMENT_CYCLE",
                             "fragment cycle detected: %s" % " -> ".join(cycle))
        content = self._load(name)
        self._note_use(name)
        result = self.expand(copy.deepcopy(content), pointer, stack + (name,))
        if not stack and pointer in OBJECT_REQUIRED and not isinstance(result, dict):
            raise SynthError("INVALID_TEMPLATE",
                             "fragment %r evaluates to %s but an object is required at %s"
                             % (name, json_type(result), pointer or "/"))
        return result


# ----------------------------------------------------------- interpolation

ENV_TOKEN_RE = re.compile(r"\$\{([^}]*)\}")


def interpolate(value, env):
    if isinstance(value, dict):
        return {k: interpolate(v, env) for k, v in value.items()}
    if isinstance(value, list):
        return [interpolate(v, env) for v in value]
    if isinstance(value, str):
        def repl(m):
            var = m.group(1)
            if var not in env:
                raise SynthError("UNKNOWN_ENV_VAR", "%s is not defined" % var)
            return env[var]
        return ENV_TOKEN_RE.sub(repl, value)
    return value


# ------------------------------------------------------------------- merge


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


def escape_pointer_token(token):
    return str(token).replace("~", "~0").replace("/", "~1")


class Node:
    """A merged value annotated with the source layer that set it."""

    __slots__ = ("value", "source")

    def __init__(self, value, source):
        self.value = value  # dict of Node for objects, raw value otherwise
        self.source = source


def wrap(value, source):
    if isinstance(value, dict):
        return Node({k: wrap(v, source) for k, v in value.items()}, source)
    return Node(value, source)


def unwrap(node):
    if isinstance(node.value, dict):
        return {k: unwrap(v) for k, v in node.value.items()}
    return node.value


def node_type(node):
    return "object" if isinstance(node.value, dict) else json_type(node.value)


def merge_into(lower, value, source, pointer, warnings, prefix=""):
    """Merge raw `value` (from `source`) over Node `lower`; return the result Node."""
    lower_type = node_type(lower)
    upper_type = json_type(value)
    if lower_type == "object" and upper_type == "object":
        for key, sub in value.items():
            child_ptr = pointer + "/" + escape_pointer_token(key)
            if key in lower.value:
                lower.value[key] = merge_into(lower.value[key], sub, source, child_ptr,
                                              warnings, prefix)
            else:
                lower.value[key] = wrap(sub, source)
        return lower
    if lower_type != upper_type:
        warnings.append((pointer or "/",
                         "CONFLICT %s%s %s -> %s" % (prefix, pointer or "/", lower.source, source)))
    return wrap(value, source)


# -------------------------------------------------------------- validation


def is_positive_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def validate(doc):
    if not isinstance(doc, dict):
        raise SynthError("INVALID_STRUCTURE",
                         "merged document must be an object, got %s" % json_type(doc))

    if "experiment_name" not in doc or doc["experiment_name"] is None:
        raise SynthError("MISSING_KEY", "experiment_name is required")
    name = doc["experiment_name"]
    if not isinstance(name, str):
        raise SynthError("INVALID_VALUE",
                         "experiment_name must be a string, got %s" % json_type(name))
    if not name.strip():
        raise SynthError("MISSING_KEY",
                         "experiment_name must contain at least one non-whitespace character")

    if "training" not in doc:
        raise SynthError("MISSING_KEY", "training is required")
    if not isinstance(doc["training"], dict):
        raise SynthError("INVALID_VALUE",
                         "training must be an object, got %s" % json_type(doc["training"]))

    if "resources" not in doc:
        raise SynthError("MISSING_KEY", "resources is required")
    res = doc["resources"]
    if not isinstance(res, dict):
        raise SynthError("INVALID_VALUE",
                         "resources must be an object, got %s" % json_type(res))

    if "accelerators" in res:
        acc = res["accelerators"]
        if not isinstance(acc, list):
            raise SynthError("INVALID_VALUE",
                             "resources.accelerators must be an array, got %s" % json_type(acc))
        for i, item in enumerate(acc):
            where = "resources.accelerators[%d]" % i
            if not isinstance(item, dict):
                raise SynthError("INVALID_VALUE", "%s must be an object" % where)
            if not isinstance(item.get("type"), str):
                raise SynthError("INVALID_VALUE", "%s.type must be a string" % where)
            if not is_positive_int(item.get("count")):
                raise SynthError("INVALID_VALUE", "%s.count must be a positive integer" % where)

    if "profile" in res and not isinstance(res["profile"], str):
        raise SynthError("INVALID_VALUE",
                         "resources.profile must be a string, got %s" % json_type(res["profile"]))

    if "accelerators" not in res and "profile" not in res:
        raise SynthError("MISSING_KEY",
                         "resources must include either accelerators or profile")

    if "world_size" in res and not is_positive_int(res["world_size"]):
        raise SynthError("INVALID_VALUE", "resources.world_size must be a positive integer")


# -------------------------------------------------------------------- main

REQUIRED_SECTIONS = ("experiment_name", "training", "resources")


def canonical_json(doc):
    return json.dumps(doc, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":")) + "\n"


def load_layer(path, label, kind):
    """Read a YAML or JSON layer file; return parsed value or None when empty."""
    text = read_text(path, label)
    if kind == "json":
        if not text.strip():
            return None
        return parse_json(text, label)
    return parse_yaml(text, label)


def merge_layers(layers, defaults, prefix):
    """Merge expanded (source, value) layers; return (doc, conflicts)."""
    conflicts = []
    merged = None
    for source, value in layers:
        if value is None:
            continue  # empty document: absent layer
        if merged is None:
            merged = wrap(value, source)
        else:
            merged = merge_into(merged, value, source, "", conflicts, prefix)
    doc = unwrap(merged) if merged is not None else None
    # Defaults injection: fill missing required sections from defaults.yaml.
    if isinstance(doc, dict) and isinstance(defaults, dict):
        for key in REQUIRED_SECTIONS:
            if key not in doc and key in defaults:
                doc[key] = copy.deepcopy(defaults[key])
    return doc, conflicts


def synthesize(base_path, defaults_path, extra_layers, env, fragments_dir, run_id=None,
               hardware=None, schema=None):
    """Layer base + defaults + [hardware defaults] + extra layers, expand, interpolate,
    then check hardware constraints, the JSON schema and the built-in validation.

    Returns (doc, fragment_warnings, conflict_warnings) where conflict warnings are
    (pointer, text) tuples in merge order.
    """
    prefix = "" if run_id is None else run_id + " "
    if not os.path.isdir(fragments_dir):
        raise SynthError("MISSING_FILE", "fragments directory not found: %s" % fragments_dir,
                         fragments_dir)
    layers = [("base.yaml", load_layer(base_path, "base.yaml", "yaml")),
              ("defaults.yaml", load_layer(defaults_path, "defaults.yaml", "yaml"))]
    layers.extend(extra_layers)

    resolver = FragmentResolver(fragments_dir, prefix)
    layers = [(source, resolver.expand(value)) for source, value in layers]
    defaults = layers[1][1]

    doc, conflicts = merge_layers(layers, defaults, prefix)
    if doc is None:
        raise SynthError("INVALID_STRUCTURE", "merged document is empty (null), expected an object")

    profile = None
    if hardware is not None:
        try:
            name, profile = select_profile(doc, hardware, env)
        except SynthError as exc:
            if exc.code != "UNKNOWN_PROFILE":
                raise
            raise RunViolations([(exc.code, exc.message, exc.path)],
                                list(resolver.warnings), conflicts)
        hw_defaults = profile.get("defaults")
        if hw_defaults is not None:
            hw_layer = ("hardware.yaml", resolver.expand(copy.deepcopy(hw_defaults)))
            layers = layers[:2] + [hw_layer] + layers[2:]
            doc, conflicts = merge_layers(layers, defaults, prefix)

    doc = interpolate(doc, env)
    found = []
    if profile is not None:
        found.extend(check_constraints(doc, profile, name))
    if schema is not None:
        try:
            errors = schema_validator.validate(schema, doc)
        except schema_validator.SchemaDefinitionError as exc:
            raise SynthError("INVALID_INPUT", "schema.json is not a valid schema: %s" % exc,
                             "schema.json")
        found.extend(("SCHEMA_ERROR", msg, ptr) for ptr, msg in errors)
    if found:
        raise RunViolations(found, list(resolver.warnings), conflicts)
    validate(doc)
    return doc, list(resolver.warnings), conflicts


# ---------------------------------------------------------------- hardware


def load_hardware(path):
    if not os.path.isfile(path):
        raise SynthError("MISSING_FILE", "hardware.yaml not found: %s" % path)
    data = parse_yaml(read_text(path, "hardware.yaml"), "hardware.yaml")
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise SynthError("INVALID_INPUT", "hardware.yaml must be a mapping of profiles")
    default_profile = data.get("default_profile")
    if default_profile is not None and not isinstance(default_profile, str):
        raise SynthError("INVALID_INPUT", "hardware.yaml default_profile must be a string")
    if isinstance(data.get("profiles"), dict):
        entries = data["profiles"]
    else:
        entries = {k: v for k, v in data.items() if k != "default_profile"}
    profiles = {}
    for name, entry in entries.items():
        if not isinstance(entry, dict):
            raise SynthError("INVALID_INPUT", "hardware profile %r must be a mapping" % name)
        for key in ("defaults", "constraints"):
            if entry.get(key) is not None and not isinstance(entry[key], dict):
                raise SynthError("INVALID_INPUT",
                                 "hardware profile %r: %s must be a mapping" % (name, key))
        mws = entry.get("max_world_size")
        if mws is not None and not is_positive_int(mws):
            raise SynthError("INVALID_INPUT",
                             "hardware profile %r: max_world_size must be a positive integer"
                             % name)
        profiles[name] = entry
    return {"default_profile": default_profile, "profiles": profiles}


def select_profile(doc, hardware, env):
    res = doc.get("resources") if isinstance(doc, dict) else None
    if isinstance(res, dict) and "profile" in res:
        raw = res["profile"]
        if not isinstance(raw, str):
            raise SynthError("INVALID_VALUE",
                             "resources.profile must be a string, got %s" % json_type(raw))
        name = interpolate(raw, env)
    elif hardware["default_profile"] is not None:
        name = hardware["default_profile"]
    else:
        raise SynthError("UNKNOWN_PROFILE",
                         "resources.profile is not set and hardware.yaml has no default_profile",
                         "/resources/profile")
    if name not in hardware["profiles"]:
        raise SynthError("UNKNOWN_PROFILE", "hardware profile %r is not defined" % name,
                         "/resources/profile")
    return name, hardware["profiles"][name]


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def check_constraints(doc, profile, name):
    res = doc.get("resources") if isinstance(doc, dict) else None
    if not isinstance(res, dict):
        return []
    rules = []  # (field, kind, limit)
    if _is_number(profile.get("max_world_size")):
        rules.append(("world_size", "max", profile["max_world_size"]))
    for key, limit in (profile.get("constraints") or {}).items():
        if not _is_number(limit):
            continue
        if key.endswith("_multiple_of"):
            rules.append((key[:-len("_multiple_of")], "multiple_of", limit))
        elif key.startswith("max_"):
            rules.append((key[4:], "max", limit))
        elif key.startswith("min_"):
            rules.append((key[4:], "min", limit))
    out = []
    seen = set()
    for field, kind, limit in rules:
        value = res.get(field)
        if not _is_number(value) or (field, kind, limit) in seen:
            continue
        seen.add((field, kind, limit))
        ptr = "/resources/" + escape_pointer_token(field)
        if kind == "max" and value > limit:
            msg = "resources.%s %s exceeds max_%s %s of profile %r" % (
                field, value, field, limit, name)
        elif kind == "min" and value < limit:
            msg = "resources.%s %s is below min_%s %s of profile %r" % (
                field, value, field, limit, name)
        elif kind == "multiple_of" and (limit == 0 or value % limit != 0):
            msg = "resources.%s %s is not a multiple of %s required by profile %r" % (
                field, value, limit, name)
        else:
            continue
        out.append(("HARDWARE_CONSTRAINT", msg, ptr))
    return out


def load_schema(path):
    if not os.path.isfile(path):
        raise SynthError("MISSING_FILE", "schema.json not found: %s" % path)
    schema = parse_json(read_text(path, "schema.json"), "schema.json")
    if not isinstance(schema, (dict, bool)):
        raise SynthError("INVALID_INPUT", "schema.json must contain a JSON object")
    return schema


def load_policies(opts):
    """Load optional --schema / --hardware inputs (absent flag -> None)."""
    schema = load_schema(opts["--schema"]) if "--schema" in opts else None
    hardware = load_hardware(opts["--hardware"]) if "--hardware" in opts else None
    return schema, hardware


def build(opts):
    base_path = opts["--base"]
    overrides_dir = opts["--overrides"]
    flags_path = opts["--flags"]

    if not os.path.isfile(base_path):
        raise SynthError("MISSING_FILE", "base file not found: %s" % base_path)
    defaults_path = os.path.join(overrides_dir, "defaults.yaml")
    if not os.path.isfile(defaults_path):
        raise SynthError("MISSING_FILE", "overrides/defaults.yaml not found: %s" % defaults_path)
    # Parse order matters for which error is reported first.
    load_layer(base_path, "base.yaml", "yaml")
    load_layer(defaults_path, "defaults.yaml", "yaml")
    extra = []
    run_path = os.path.join(overrides_dir, "run.yaml")
    if os.path.isfile(run_path):
        extra.append(("run.yaml", load_layer(run_path, "run.yaml", "yaml")))
    if os.path.isfile(flags_path):
        extra.append(("flags.json", load_layer(flags_path, "flags.json", "json")))
    env = parse_env(opts["--env"])
    schema, hardware = load_policies(opts)
    doc, frag_warnings, conflicts = synthesize(
        base_path, defaults_path, extra, env, opts["--fragments"],
        hardware=hardware, schema=schema)
    return doc, frag_warnings + [text for _, text in conflicts]


def write_text(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def write_outputs(out_dir, doc, warnings):
    os.makedirs(out_dir, exist_ok=True)
    write_text(os.path.join(out_dir, "final_spec.json"), canonical_json(doc))
    write_text(os.path.join(out_dir, "warnings.txt"), "".join(w + "\n" for w in warnings))


# ---------------------------------------------------------------- manifest

RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
MANIFEST_REQUIRED = ("run_id", "override_path")


def parse_manifest(path):
    if not os.path.isfile(path):
        raise SynthError("INVALID_MANIFEST", "manifest file not found: %s" % path)
    try:
        text = read_text(path, "manifest")
    except SynthError as exc:
        raise SynthError("INVALID_MANIFEST", exc.message)
    try:
        rows = list(csv.reader(io.StringIO(text, newline=""), strict=True))
    except csv.Error as exc:
        raise SynthError("INVALID_MANIFEST", "malformed CSV: %s" % exc)

    def skip(row):
        return (not row or all(not c.strip() for c in row)
                or row[0].lstrip().startswith("#"))

    rows = [r for r in rows if not skip(r)]
    if not rows:
        raise SynthError("INVALID_MANIFEST", "manifest has no header row")
    header = [h.strip() for h in rows[0]]
    for col in MANIFEST_REQUIRED:
        if col not in header:
            raise SynthError("INVALID_MANIFEST", "manifest header missing column %r" % col)
    if len(set(header)) != len(header):
        raise SynthError("INVALID_MANIFEST", "manifest header has duplicate columns")

    base_dir = os.path.dirname(os.path.abspath(path))
    runs = []
    seen = set()
    for lineno, row in enumerate(rows[1:], start=2):
        if len(row) > len(header):
            raise SynthError("INVALID_MANIFEST", "manifest row %d has too many fields" % lineno)
        rec = {h: (row[i] if i < len(row) else "") for i, h in enumerate(header)}
        rid = rec["run_id"].strip()
        if not rid:
            raise SynthError("INVALID_MANIFEST", "manifest row %d has an empty run_id" % lineno)
        if not RUN_ID_RE.match(rid):
            raise SynthError("INVALID_MANIFEST", "invalid run_id %r (allowed: a-zA-Z0-9_-)" % rid)
        if rid in seen:
            raise SynthError("INVALID_MANIFEST", "duplicate run_id %r" % rid)
        seen.add(rid)
        override = rec["override_path"].strip()
        if not override:
            raise SynthError("INVALID_MANIFEST", "run %r has an empty override_path" % rid)
        flags = (rec.get("flags_path") or "").strip() or None
        notes = rec.get("notes")
        runs.append({
            "run_id": rid,
            "override": override,
            "flags": flags,
            "notes": notes if notes else None,
            "base_dir": base_dir,
        })
    return runs


def resolve_run_file(base_dir, raw):
    path = raw if os.path.isabs(raw) else os.path.join(base_dir, raw)
    if not os.path.isfile(path):
        raise SynthError("MISSING_FILE", "%s not found" % raw, raw)
    return path


def run_one(run, opts, env, global_flags, schema=None, hardware=None):
    rid = run["run_id"]
    override_path = resolve_run_file(run["base_dir"], run["override"])
    flags_path = resolve_run_file(run["base_dir"], run["flags"]) if run["flags"] else None

    base_path = opts["--base"]
    if not os.path.isfile(base_path):
        raise SynthError("MISSING_FILE", "base file not found: %s" % base_path, base_path)
    defaults_path = os.path.join(opts["--overrides"], "defaults.yaml")
    if not os.path.isfile(defaults_path):
        raise SynthError("MISSING_FILE", "overrides/defaults.yaml not found: %s" % defaults_path,
                         defaults_path)

    extra = [(run["override"], load_layer(override_path, run["override"], "yaml"))]
    if flags_path:
        extra.append((run["flags"], load_layer(flags_path, run["flags"], "json")))
    if global_flags is not None:
        extra.append(global_flags)
    if isinstance(env, SynthError):
        raise env
    doc, frag_warnings, conflicts = synthesize(
        base_path, defaults_path, extra, env, opts["--fragments"], rid,
        hardware=hardware, schema=schema)
    conflicts = sorted(conflicts, key=lambda c: c[0])  # stable: ties keep merge order
    return doc, frag_warnings, [text for _, text in conflicts]


def run_manifest(opts):
    runs = parse_manifest(opts["--manifest"])
    out_dir = opts["--out"]
    schema, hardware = load_policies(opts)

    try:
        env = parse_env(opts["--env"])
    except SynthError as exc:
        env = exc  # reported per run

    # Global flags: applied if present and readable; a parse error fails every run.
    global_flags = None
    global_flags_error = None
    gpath = opts["--flags"]
    if os.path.isfile(gpath):
        label = os.path.basename(gpath)
        try:
            global_flags = (label, load_layer(gpath, label, "json"))
        except SynthError as exc:
            if exc.code != "MISSING_FILE":  # unreadable files are ignored
                global_flags_error = exc

    results = []
    for run in runs:
        try:
            if global_flags_error is not None:
                raise global_flags_error
            doc, frag_w, conflict_w = run_one(run, opts, env, global_flags, schema, hardware)
            results.append((run, doc, frag_w + conflict_w, len(conflict_w), []))
        except RunViolations as exc:
            conflict_w = [t for _, t in sorted(exc.conflicts, key=lambda c: c[0])]
            results.append((run, None, exc.frag_warnings + conflict_w, len(conflict_w), [{
                "run_id": run["run_id"], "code": code,
                "message": " ".join(str(msg).split()), "path": path}
                for code, msg, path in exc.violations]))
        except SynthError as exc:
            path = exc.path if exc.path is not None else run["override"]
            results.append((run, None, [], 0, [{
                "run_id": run["run_id"], "code": exc.code,
                "message": " ".join(str(exc.message).split()), "path": path}]))

    succeeded = sum(1 for r in results if r[1] is not None)
    summary = {
        "total_runs": len(results),
        "succeeded": succeeded,
        "failed": len(results) - succeeded,
        "runs": [{
            "run_id": run["run_id"],
            "status": "ok" if doc is not None else "error",
            "warnings": len(warns),
            "conflicts": nconf,
            "notes": run["notes"],
        } for run, doc, warns, nconf, _ in results],
    }
    try:
        spec_dir = os.path.join(out_dir, "out")
        os.makedirs(spec_dir, exist_ok=True)
        for run, doc, _, _, _ in results:
            if doc is not None:
                write_text(os.path.join(spec_dir, run["run_id"] + ".json"), canonical_json(doc))
        write_text(os.path.join(out_dir, "summary.json"),
                   json.dumps(summary, indent=2, ensure_ascii=False) + "\n")
        write_text(os.path.join(out_dir, "warnings.txt"),
                   "".join(w + "\n" for r in results for w in r[2]))
        write_text(os.path.join(out_dir, "violations.ndjson"),
                   "".join(json.dumps(v, ensure_ascii=False, sort_keys=False) + "\n"
                           for r in results for v in r[4]))
    except OSError as exc:
        raise SynthError("INVALID_INPUT", "cannot write to output directory: %s" % exc)

    if succeeded == 0:
        raise SynthError("RUN_FAILURE", "all %d run(s) failed" % len(results))


def emit_error(code, message):
    envelope = {"error": {"code": code, "message": " ".join(str(message).split())}}
    sys.stderr.write(json.dumps(envelope) + "\n")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        opts = parse_args(argv)
        if "--manifest" in opts:
            run_manifest(opts)
            return 0
        doc, warnings = build(opts)
        try:
            write_outputs(opts["--out"], doc, warnings)
        except OSError as exc:
            raise SynthError("INVALID_INPUT", "cannot write to output directory: %s" % exc)
    except SynthError as exc:
        emit_error(exc.code, exc.message)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
