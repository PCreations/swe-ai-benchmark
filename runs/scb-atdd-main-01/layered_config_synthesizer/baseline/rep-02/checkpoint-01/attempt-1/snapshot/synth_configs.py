#!/usr/bin/env python3
"""synth_configs: merge layered YAML/JSON inputs into a canonical experiment spec."""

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
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


# --------------------------------------------------------------------------
# CLI parsing
# --------------------------------------------------------------------------

KNOWN_FLAGS = ("base", "overrides", "flags", "env", "out")


def parse_args(argv):
    values = {}
    i = 0
    while i < len(argv):
        arg = argv[i]
        if not arg.startswith("--") or arg == "--":
            raise SynthError("INVALID_INPUT", "unexpected argument or subcommand: %s" % arg)
        name = arg[2:]
        value = None
        if "=" in name:
            name, value = name.split("=", 1)
        if name not in KNOWN_FLAGS:
            raise SynthError("INVALID_INPUT", "unknown flag: --%s" % name)
        if value is None:
            if i + 1 >= len(argv):
                raise SynthError("INVALID_INPUT", "flag --%s requires a value" % name)
            value = argv[i + 1]
            i += 2
        else:
            i += 1
        if value == "":
            raise SynthError("INVALID_INPUT", "flag --%s requires a non-empty value" % name)
        if name == "out" and "out" in values:
            raise SynthError("INVALID_INPUT", "duplicate --out flag")
        values[name] = value  # last occurrence wins
    missing = [f for f in KNOWN_FLAGS if f not in values]
    if missing:
        raise SynthError(
            "INVALID_INPUT", "missing required flag(s): %s" % ", ".join("--" + m for m in missing)
        )
    return values


# --------------------------------------------------------------------------
# YAML loading (JSON types only, strict duplicate keys)
# --------------------------------------------------------------------------

_INT_DEC = re.compile(r"^[-+]?[0-9]+$")
_INT_OCT = re.compile(r"^0o[0-7]+$")
_INT_HEX = re.compile(r"^0x[0-9a-fA-F]+$")
_FLOAT = re.compile(r"^[-+]?(\.[0-9]+|[0-9]+(\.[0-9]*)?)([eE][-+]?[0-9]+)?$")
_BOOL = {"true": True, "True": True, "TRUE": True, "false": False, "False": False, "FALSE": False}
_NULL = {"", "~", "null", "Null", "NULL"}

TAG_STR = "tag:yaml.org,2002:str"
TAG_INT = "tag:yaml.org,2002:int"
TAG_FLOAT = "tag:yaml.org,2002:float"
TAG_BOOL = "tag:yaml.org,2002:bool"
TAG_NULL = "tag:yaml.org,2002:null"
TAG_MERGE = "tag:yaml.org,2002:merge"
TAG_MAP = "tag:yaml.org,2002:map"
TAG_SEQ = "tag:yaml.org,2002:seq"


if yaml is not None:

    class StrictLoader(yaml.SafeLoader):
        def resolve(self, kind, value, implicit):
            if kind is yaml.ScalarNode and implicit[0]:
                if value == "<<":
                    return TAG_MERGE
                if value in _NULL:
                    return TAG_NULL
                if value in _BOOL:
                    return TAG_BOOL
                if _INT_DEC.match(value) or _INT_OCT.match(value) or _INT_HEX.match(value):
                    return TAG_INT
                if _FLOAT.match(value):
                    return TAG_FLOAT
                return TAG_STR
            if kind is yaml.ScalarNode:
                return TAG_STR
            if kind is yaml.SequenceNode:
                return TAG_SEQ
            return TAG_MAP

        def construct_mapping(self, node, deep=False):
            if isinstance(node, yaml.MappingNode):
                seen = set()
                for key_node, _ in node.value:
                    if key_node.tag == TAG_MERGE:
                        continue
                    key = self.construct_object(key_node, deep=True)
                    try:
                        hkey = _key_to_str(key)
                    except TypeError:
                        raise yaml.constructor.ConstructorError(
                            None, None, "unsupported mapping key", key_node.start_mark
                        )
                    if hkey in seen:
                        raise yaml.constructor.ConstructorError(
                            None, None, "duplicate key %r" % hkey, key_node.start_mark
                        )
                    seen.add(hkey)
            return super().construct_mapping(node, deep=deep)

    def _construct_int(loader, node):
        value = loader.construct_scalar(node).replace("_", "")
        if _INT_HEX.match(value):
            return int(value[2:], 16)
        if _INT_OCT.match(value):
            return int(value[2:], 8)
        return int(value, 10)

    def _construct_float(loader, node):
        value = loader.construct_scalar(node)
        low = value.lower()
        if low in (".inf", "+.inf", "-.inf", ".nan"):
            raise yaml.constructor.ConstructorError(
                None, None, "non-finite float not allowed", node.start_mark
            )
        return float(value)

    def _construct_bool(loader, node):
        value = loader.construct_scalar(node)
        if value in _BOOL:
            return _BOOL[value]
        raise yaml.constructor.ConstructorError(None, None, "invalid boolean %r" % value, node.start_mark)

    def _construct_null(loader, node):
        return None

    StrictLoader.add_constructor(TAG_INT, _construct_int)
    StrictLoader.add_constructor(TAG_FLOAT, _construct_float)
    StrictLoader.add_constructor(TAG_BOOL, _construct_bool)
    StrictLoader.add_constructor(TAG_NULL, _construct_null)


def _key_to_str(key):
    if isinstance(key, str):
        return key
    if key is None:
        return "null"
    if isinstance(key, bool):
        return "true" if key else "false"
    if isinstance(key, (int, float)):
        return json.dumps(key)
    raise TypeError("unsupported key")


def _to_json_types(value, label):
    """Normalize a loaded structure into plain JSON types; reject anything else."""
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            raise SynthError("PARSE_ERROR", "%s: non-finite number not allowed" % label)
        return value
    if isinstance(value, list):
        return [_to_json_types(v, label) for v in value]
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            try:
                sk = _key_to_str(k)
            except TypeError:
                raise SynthError("PARSE_ERROR", "%s: unsupported mapping key type" % label)
            out[sk] = _to_json_types(v, label)
        return out
    raise SynthError("PARSE_ERROR", "%s: unsupported value type %s" % (label, type(value).__name__))


def read_text(path, label):
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError as exc:
        raise SynthError("MISSING_FILE", "%s could not be read: %s" % (label, exc.strerror or exc))
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise SynthError("PARSE_ERROR", "%s is not valid UTF-8" % label)


def load_yaml(path, label):
    text = read_text(path, label)
    if yaml is None:
        raise SynthError("PARSE_ERROR", "%s: PyYAML is not installed" % label)
    try:
        docs = list(yaml.load_all(text, Loader=StrictLoader))
    except yaml.YAMLError as exc:
        msg = str(exc).replace("\n", " ")
        raise SynthError("PARSE_ERROR", "%s: %s" % (label, msg))
    except (ValueError, TypeError, RecursionError) as exc:
        raise SynthError("PARSE_ERROR", "%s: %s" % (label, exc))
    if len(docs) == 0:
        return None
    if len(docs) > 1:
        raise SynthError("PARSE_ERROR", "%s: multiple YAML documents are not supported" % label)
    return _to_json_types(docs[0], label)


def _reject_constant(name):
    raise ValueError("invalid JSON constant %s" % name)


def _json_pairs(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError("duplicate key %r" % k)
        out[k] = v
    return out


def load_flags(path):
    label = "flags.json"
    if not os.path.isfile(path):
        return None
    text = read_text(path, label)
    if text.strip() == "":
        return None
    try:
        data = json.loads(text, object_pairs_hook=_json_pairs, parse_constant=_reject_constant)
    except ValueError as exc:
        raise SynthError("PARSE_ERROR", "%s: %s" % (label, exc))
    if not isinstance(data, dict):
        raise SynthError("PARSE_ERROR", "%s: top-level value must be a JSON object" % label)
    return data


def load_env(path):
    env = {}
    if not os.path.isfile(path):
        return env
    try:
        with open(path, "rb") as fh:
            text = fh.read().decode("utf-8-sig", errors="replace")
    except OSError:
        return env
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key:
            env[key] = value
    return env


# --------------------------------------------------------------------------
# Merging
# --------------------------------------------------------------------------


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
    return "unknown"


def pointer_escape(token):
    return token.replace("~", "~0").replace("/", "~1")


class Node(object):
    """Merged value with provenance (source of the layer that set it)."""

    __slots__ = ("value", "source", "children")

    def __init__(self, value, source):
        self.source = source
        if isinstance(value, dict):
            self.value = None
            self.children = {k: Node(v, source) for k, v in value.items()}
        else:
            self.value = value
            self.children = None

    def is_object(self):
        return self.children is not None

    def type_name(self):
        return "object" if self.is_object() else json_type(self.value)

    def to_plain(self):
        if self.is_object():
            return {k: c.to_plain() for k, c in self.children.items()}
        return self.value


def merge_into(node, value, source, pointer, warnings):
    """Merge `value` (higher precedence) onto `node`; return resulting node."""
    if node is None:
        return Node(value, source)
    if isinstance(value, dict) and node.is_object():
        node.source = source
        for key in sorted(value.keys()):
            child_ptr = pointer + "/" + pointer_escape(key)
            node.children[key] = merge_into(
                node.children.get(key), value[key], source, child_ptr, warnings
            )
        return node
    new_type = json_type(value)
    if new_type != node.type_name():
        warnings.append("CONFLICT %s %s -> %s" % (pointer, node.source, source))
    return Node(value, source)


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------


def is_positive_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def validate(doc):
    if not isinstance(doc, dict):
        raise SynthError(
            "INVALID_STRUCTURE", "merged document must be an object, got %s" % json_type(doc)
        )

    if "experiment_name" not in doc:
        raise SynthError("MISSING_KEY", "experiment_name is required")
    if "training" not in doc:
        raise SynthError("MISSING_KEY", "training is required")
    if "resources" not in doc:
        raise SynthError("MISSING_KEY", "resources is required")

    name = doc["experiment_name"]
    if not isinstance(name, str):
        raise SynthError("INVALID_VALUE", "experiment_name must be a string")
    if name.strip() == "" or not any(not ch.isspace() and ch.isprintable() for ch in name):
        raise SynthError("INVALID_VALUE", "experiment_name must contain non-whitespace characters")

    if not isinstance(doc["training"], dict):
        raise SynthError("INVALID_VALUE", "training must be an object")

    resources = doc["resources"]
    if not isinstance(resources, dict):
        raise SynthError("INVALID_VALUE", "resources must be an object")

    if "accelerators" not in resources and "profile" not in resources:
        raise SynthError(
            "MISSING_KEY", "resources must include either accelerators or profile"
        )

    if "profile" in resources and not isinstance(resources["profile"], str):
        raise SynthError("INVALID_VALUE", "resources.profile must be a string")

    if "accelerators" in resources:
        accels = resources["accelerators"]
        if not isinstance(accels, list):
            raise SynthError("INVALID_VALUE", "resources.accelerators must be an array")
        for idx, item in enumerate(accels):
            if not isinstance(item, dict):
                raise SynthError(
                    "INVALID_VALUE", "resources.accelerators[%d] must be an object" % idx
                )
            if "type" not in item or not isinstance(item["type"], str):
                raise SynthError(
                    "INVALID_VALUE", "resources.accelerators[%d].type must be a string" % idx
                )
            if "count" not in item or not is_positive_int(item["count"]):
                raise SynthError(
                    "INVALID_VALUE",
                    "resources.accelerators[%d].count must be a positive integer" % idx,
                )

    if "world_size" in resources and not is_positive_int(resources["world_size"]):
        raise SynthError("INVALID_VALUE", "resources.world_size must be a positive integer")


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

REQUIRED_SECTIONS = ("experiment_name", "training", "resources")


def run(argv):
    args = parse_args(argv)

    base_path = args["base"]
    overrides_dir = args["overrides"]
    defaults_path = os.path.join(overrides_dir, "defaults.yaml")
    run_path = os.path.join(overrides_dir, "run.yaml")

    if not os.path.isfile(base_path):
        raise SynthError("MISSING_FILE", "base.yaml not found: %s" % base_path)
    if not os.path.isfile(defaults_path):
        raise SynthError("MISSING_FILE", "overrides/defaults.yaml not found: %s" % defaults_path)

    base = load_yaml(base_path, "base.yaml")
    defaults = load_yaml(defaults_path, "defaults.yaml")
    run_layer = load_yaml(run_path, "run.yaml") if os.path.isfile(run_path) else None
    flags = load_flags(args["flags"])
    load_env(args["env"])  # parsed but unused in Part 1

    layers = [
        ("base.yaml", base),
        ("defaults.yaml", defaults),
        ("run.yaml", run_layer),
        ("flags.json", flags),
    ]

    warnings = []
    root = None
    for source, data in layers:
        if data is None:
            continue  # absent or empty layer
        root = merge_into(root, data, source, "", warnings)

    merged = root.to_plain() if root is not None else None

    # Defaults injection: fill missing required top-level sections only.
    if isinstance(merged, dict) and isinstance(defaults, dict):
        for key in REQUIRED_SECTIONS:
            if key not in merged and key in defaults:
                merged[key] = defaults[key]

    validate(merged)

    out_dir = args["out"]
    os.makedirs(out_dir, exist_ok=True)
    spec_text = json.dumps(merged, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n"
    warn_text = "".join(w + "\n" for w in warnings)
    with open(os.path.join(out_dir, "final_spec.json"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(spec_text)
    with open(os.path.join(out_dir, "warnings.txt"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(warn_text)
    return 0


def main():
    try:
        code = run(sys.argv[1:])
    except SynthError as exc:
        envelope = {"error": {"code": exc.code, "message": exc.message}}
        sys.stderr.write(json.dumps(envelope, ensure_ascii=False) + "\n")
        return 1
    except RecursionError:
        envelope = {"error": {"code": "PARSE_ERROR", "message": "input nesting too deep"}}
        sys.stderr.write(json.dumps(envelope) + "\n")
        return 1
    return code


if __name__ == "__main__":
    sys.exit(main())
