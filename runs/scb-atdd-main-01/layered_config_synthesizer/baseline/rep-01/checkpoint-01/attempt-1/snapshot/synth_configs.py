#!/usr/bin/env python3
"""synth_configs: merge layered YAML/JSON inputs into a canonical experiment spec."""
import json
import math
import os
import re
import sys

import yaml


class SynthError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# YAML loading (JSON types only, duplicate keys rejected)
# ---------------------------------------------------------------------------

class StrictLoader(yaml.SafeLoader):
    pass


# Rebuild implicit resolvers: keep only JSON-compatible types and restrict
# booleans to true/false (no yes/no/on/off), drop timestamps.
StrictLoader.yaml_implicit_resolvers = {}
for _first, _resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items():
    kept = [(tag, rx) for tag, rx in _resolvers
            if tag not in ("tag:yaml.org,2002:bool", "tag:yaml.org,2002:timestamp")]
    if kept:
        StrictLoader.yaml_implicit_resolvers[_first] = kept
StrictLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool",
    re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
    list("tTfF"),
)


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
                None, None, "unhashable key", key_node.start_mark)
        if key in seen:
            raise yaml.constructor.ConstructorError(
                None, None, "duplicate key %r" % (key,), key_node.start_mark)
        seen.add(key)
    loader.flatten_mapping(node)
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=True)
        if not isinstance(key, str):
            if isinstance(key, bool):
                key = "true" if key else "false"
            elif key is None:
                key = "null"
            elif isinstance(key, (int, float)):
                key = str(key)
            else:
                raise yaml.constructor.ConstructorError(
                    None, None, "non-scalar mapping key", key_node.start_mark)
        result[key] = loader.construct_object(value_node, deep=True)
    return result


StrictLoader.add_constructor("tag:yaml.org,2002:map", _construct_mapping)


def _check_json_types(value, label):
    if value is None or isinstance(value, (bool, int, str)):
        return
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            raise SynthError("PARSE_ERROR", "%s: non-finite number not allowed" % label)
        return
    if isinstance(value, list):
        for v in value:
            _check_json_types(v, label)
        return
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str):
                raise SynthError("PARSE_ERROR", "%s: non-string key" % label)
            _check_json_types(v, label)
        return
    raise SynthError("PARSE_ERROR", "%s: unsupported value type %s" % (label, type(value).__name__))


def _read_text(path, label):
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


def load_yaml(path, label):
    text = _read_text(path, label)
    try:
        data = yaml.load(text, Loader=StrictLoader)
    except yaml.YAMLError as exc:
        msg = str(exc).replace("\n", " ")
        raise SynthError("PARSE_ERROR", "%s could not be parsed: %s" % (label, msg))
    except RecursionError:
        raise SynthError("PARSE_ERROR", "%s could not be parsed: recursive structure" % label)
    _check_json_types(data, label)
    return data


def _json_pairs(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError("duplicate key %r" % k)
        out[k] = v
    return out


def _reject_constant(name):
    raise ValueError("invalid constant %s" % name)


def load_json(path, label):
    text = _read_text(path, label)
    if text.strip() == "":
        return None, False
    try:
        data = json.loads(text, object_pairs_hook=_json_pairs, parse_constant=_reject_constant)
    except ValueError as exc:
        raise SynthError("PARSE_ERROR", "%s could not be parsed: %s" % (label, exc))
    return data, True


def parse_env(path):
    """Parse KEY=VALUE lines. Values are unused in Part 1."""
    env = {}
    if not path or not os.path.isfile(path):
        return env
    try:
        with open(path, "rb") as fh:
            text = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return env
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        env[key.strip()] = value
    return env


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
    return "object"


def pointer(path):
    return "".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in path)


class Merger:
    def __init__(self):
        self.doc = None
        self.has_doc = False
        self.origin = {}  # path tuple -> source name
        self.warnings = []

    def _source_of(self, path):
        for i in range(len(path), -1, -1):
            src = self.origin.get(path[:i])
            if src is not None:
                return src
        return None

    def _set_origin(self, path, source):
        n = len(path)
        for p in [p for p in self.origin if len(p) >= n and p[:n] == path]:
            del self.origin[p]
        self.origin[path] = source

    def apply(self, layer, source):
        if not self.has_doc:
            self.doc = layer
            self.has_doc = True
            self._set_origin((), source)
            return
        self.doc = self._merge(self.doc, layer, (), source)

    def _merge(self, low, high, path, source):
        if isinstance(low, dict) and isinstance(high, dict):
            for key in high:
                sub = path + (key,)
                if key in low:
                    low[key] = self._merge(low[key], high[key], sub, source)
                else:
                    low[key] = high[key]
                    self._set_origin(sub, source)
            return low
        if json_type(low) != json_type(high):
            loser = self._source_of(path)
            self.warnings.append("CONFLICT %s %s -> %s" % (pointer(path), loser, source))
        self._set_origin(path, source)
        return high


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

REQUIRED_SECTIONS = ("experiment_name", "training", "resources")


def is_pos_int(v):
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


def validate(doc):
    if not isinstance(doc, dict):
        raise SynthError("INVALID_STRUCTURE",
                         "merged document must be an object, got %s" % json_type(doc))
    for key in REQUIRED_SECTIONS:
        if key not in doc:
            raise SynthError("MISSING_KEY", "%s is required" % key)

    name = doc["experiment_name"]
    if not isinstance(name, str):
        raise SynthError("INVALID_VALUE", "experiment_name must be a string")
    if name.strip() == "" or not any(ch.isprintable() and not ch.isspace() for ch in name):
        raise SynthError("INVALID_VALUE", "experiment_name must contain non-whitespace characters")

    if not isinstance(doc["training"], dict):
        raise SynthError("INVALID_VALUE", "training must be an object")

    res = doc["resources"]
    if not isinstance(res, dict):
        raise SynthError("INVALID_VALUE", "resources must be an object")
    if "accelerators" not in res and "profile" not in res:
        raise SynthError("MISSING_KEY",
                         "resources.accelerators or resources.profile is required")
    if "accelerators" in res:
        accs = res["accelerators"]
        if not isinstance(accs, list):
            raise SynthError("INVALID_VALUE", "resources.accelerators must be an array")
        for i, acc in enumerate(accs):
            where = "resources.accelerators[%d]" % i
            if not isinstance(acc, dict):
                raise SynthError("INVALID_VALUE", "%s must be an object" % where)
            if not isinstance(acc.get("type"), str):
                raise SynthError("INVALID_VALUE", "%s.type must be a string" % where)
            if not is_pos_int(acc.get("count")):
                raise SynthError("INVALID_VALUE", "%s.count must be a positive integer" % where)
    if "profile" in res and not isinstance(res["profile"], str):
        raise SynthError("INVALID_VALUE", "resources.profile must be a string")
    if "world_size" in res and not is_pos_int(res["world_size"]):
        raise SynthError("INVALID_VALUE", "resources.world_size must be a positive integer")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

FLAGS = ("--base", "--overrides", "--flags", "--env", "--out")


def parse_args(argv):
    values = {}
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg.startswith("--") and "=" in arg:
            name, val = arg.split("=", 1)
            i += 1
        else:
            name = arg
            if name not in FLAGS:
                if name.startswith("-"):
                    raise SynthError("INVALID_INPUT", "unknown flag %s" % name)
                raise SynthError("INVALID_INPUT", "unexpected argument %s" % name)
            if i + 1 >= len(argv):
                raise SynthError("INVALID_INPUT", "flag %s requires a value" % name)
            val = argv[i + 1]
            i += 2
        if name not in FLAGS:
            raise SynthError("INVALID_INPUT", "unknown flag %s" % name)
        if name == "--out" and name in values:
            raise SynthError("INVALID_INPUT", "duplicate --out flag")
        values[name] = val
    for name in FLAGS:
        if name not in values:
            raise SynthError("INVALID_INPUT", "missing required flag %s" % name)
    return values


def run(argv):
    args = parse_args(argv)
    base_path = args["--base"]
    overrides_dir = args["--overrides"]
    flags_path = args["--flags"]
    out_dir = args["--out"]

    if not os.path.isfile(base_path):
        raise SynthError("MISSING_FILE", "base file not found: %s" % base_path)
    defaults_path = os.path.join(overrides_dir, "defaults.yaml")
    if not os.path.isfile(defaults_path):
        raise SynthError("MISSING_FILE", "overrides/defaults.yaml not found: %s" % defaults_path)
    run_path = os.path.join(overrides_dir, "run.yaml")

    base = load_yaml(base_path, "base.yaml")
    defaults = load_yaml(defaults_path, "defaults.yaml")
    run_layer, has_run = None, False
    if os.path.isfile(run_path):
        run_layer, has_run = load_yaml(run_path, "run.yaml"), True
    flags_layer, has_flags = None, False
    if os.path.isfile(flags_path):
        flags_layer, has_flags = load_json(flags_path, "flags.json")
    parse_env(args["--env"])

    merger = Merger()
    merger.apply(base, "base.yaml")
    if has_run and run_layer is not None:
        merger.apply(run_layer, "run.yaml")
    if has_flags and flags_layer is not None:
        merger.apply(flags_layer, "flags.json")
    doc = merger.doc

    # Defaults injection: fill missing required top-level sections only.
    if isinstance(doc, dict) and isinstance(defaults, dict):
        for key in REQUIRED_SECTIONS:
            if key not in doc and key in defaults:
                doc[key] = defaults[key]

    validate(doc)

    if not os.path.isdir(out_dir):
        try:
            os.makedirs(out_dir, exist_ok=True)
        except OSError as exc:
            raise SynthError("INVALID_INPUT", "cannot create output directory %s: %s" % (out_dir, exc))

    spec = json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n"
    warnings_text = "".join(w + "\n" for w in merger.warnings)
    with open(os.path.join(out_dir, "final_spec.json"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(spec)
    with open(os.path.join(out_dir, "warnings.txt"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(warnings_text)


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    try:
        run(argv)
    except SynthError as exc:
        envelope = {"error": {"code": exc.code, "message": exc.message}}
        sys.stderr.write(json.dumps(envelope, ensure_ascii=False) + "\n")
        return 1
    except Exception as exc:  # pragma: no cover - defensive
        envelope = {"error": {"code": "INVALID_INPUT", "message": "unexpected error: %s" % exc}}
        sys.stderr.write(json.dumps(envelope, ensure_ascii=False) + "\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
