#!/usr/bin/env python3
"""synth_configs: merge layered YAML/JSON inputs into a canonical experiment spec."""
import copy
import json
import os
import re
import sys

import yaml


class SynthError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


# --------------------------------------------------------------------- CLI

KNOWN_FLAGS = ("--base", "--overrides", "--fragments", "--flags", "--env", "--out")
NO_DUPLICATE_FLAGS = ("--out",)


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
    missing = [f for f in KNOWN_FLAGS if f not in values]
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
        raise SynthError("PARSE_ERROR", "%s: non-finite numbers are not allowed" % label)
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
        raise SynthError("MISSING_FILE", "%s could not be read (%s): %s" % (label, path, exc))
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise SynthError("PARSE_ERROR", "%s is not valid UTF-8: %s" % (label, exc))


def parse_yaml(text, label):
    try:
        docs = list(yaml.load_all(text, Loader=StrictLoader))
    except yaml.YAMLError as exc:
        msg = " ".join(str(exc).split())
        raise SynthError("PARSE_ERROR", "%s: invalid YAML: %s" % (label, msg))
    except RecursionError:
        raise SynthError("PARSE_ERROR", "%s: YAML nesting too deep" % label)
    if len(docs) > 1:
        raise SynthError("PARSE_ERROR", "%s: multiple YAML documents are not supported" % label)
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
        raise SynthError("PARSE_ERROR", "%s: invalid JSON: %s" % (label, exc))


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
    def __init__(self, fragments_dir):
        self.dir = fragments_dir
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
        self.warnings.append("FRAGMENT_DEPRECATED %s %s" % (name, reason))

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


def merge_into(lower, value, source, pointer, warnings):
    """Merge raw `value` (from `source`) over Node `lower`; return the result Node."""
    lower_type = node_type(lower)
    upper_type = json_type(value)
    if lower_type == "object" and upper_type == "object":
        for key, sub in value.items():
            child_ptr = pointer + "/" + escape_pointer_token(key)
            if key in lower.value:
                lower.value[key] = merge_into(lower.value[key], sub, source, child_ptr, warnings)
            else:
                lower.value[key] = wrap(sub, source)
        return lower
    if lower_type != upper_type:
        warnings.append("CONFLICT %s %s -> %s" % (pointer or "/", lower.source, source))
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


def build(opts):
    base_path = opts["--base"]
    overrides_dir = opts["--overrides"]
    flags_path = opts["--flags"]
    fragments_dir = opts["--fragments"]
    env_path = opts["--env"]

    if not os.path.isfile(base_path):
        raise SynthError("MISSING_FILE", "base file not found: %s" % base_path)
    defaults_path = os.path.join(overrides_dir, "defaults.yaml")
    if not os.path.isfile(defaults_path):
        raise SynthError("MISSING_FILE", "overrides/defaults.yaml not found: %s" % defaults_path)
    run_path = os.path.join(overrides_dir, "run.yaml")

    layers = []
    layers.append(("base.yaml", parse_yaml(read_text(base_path, "base.yaml"), "base.yaml")))
    defaults = parse_yaml(read_text(defaults_path, "defaults.yaml"), "defaults.yaml")
    layers.append(("defaults.yaml", defaults))
    if os.path.isfile(run_path):
        layers.append(("run.yaml", parse_yaml(read_text(run_path, "run.yaml"), "run.yaml")))
    if os.path.isfile(flags_path):
        text = read_text(flags_path, "flags.json")
        if text.strip():
            layers.append(("flags.json", parse_json(text, "flags.json")))
    env = parse_env(env_path)
    if not os.path.isdir(fragments_dir):
        raise SynthError("MISSING_FILE", "fragments directory not found: %s" % fragments_dir)

    resolver = FragmentResolver(fragments_dir)
    layers = [(source, resolver.expand(value)) for source, value in layers]
    defaults = layers[1][1]

    warnings = list(resolver.warnings)
    merged = None
    for source, value in layers:
        if value is None:
            continue  # empty document: absent layer
        if merged is None:
            merged = wrap(value, source)
        else:
            merged = merge_into(merged, value, source, "", warnings)

    doc = unwrap(merged) if merged is not None else None

    # Defaults injection: fill missing required sections from defaults.yaml.
    if isinstance(doc, dict) and isinstance(defaults, dict):
        for key in REQUIRED_SECTIONS:
            if key not in doc and key in defaults:
                doc[key] = defaults[key]

    if doc is None:
        raise SynthError("INVALID_STRUCTURE", "merged document is empty (null), expected an object")
    doc = interpolate(doc, env)
    validate(doc)
    return doc, warnings


def write_outputs(out_dir, doc, warnings):
    os.makedirs(out_dir, exist_ok=True)
    spec_text = canonical_json(doc)
    warn_text = "".join(w + "\n" for w in warnings)
    with open(os.path.join(out_dir, "final_spec.json"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(spec_text)
    with open(os.path.join(out_dir, "warnings.txt"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(warn_text)


def emit_error(code, message):
    envelope = {"error": {"code": code, "message": " ".join(str(message).split())}}
    sys.stderr.write(json.dumps(envelope) + "\n")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        opts = parse_args(argv)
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
