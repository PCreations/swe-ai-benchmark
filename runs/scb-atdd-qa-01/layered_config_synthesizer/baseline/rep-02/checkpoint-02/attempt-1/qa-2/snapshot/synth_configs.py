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


def fail(code, message):
    raise SynthError(code, message)


# --------------------------------------------------------------------------- #
# CLI parsing
# --------------------------------------------------------------------------- #

KNOWN_FLAGS = ("--base", "--overrides", "--fragments", "--flags", "--env", "--out")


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
            if name not in KNOWN_FLAGS:
                if name.startswith("-"):
                    fail("INVALID_INPUT", "unknown flag: %s" % name)
                fail("INVALID_INPUT", "unexpected argument or subcommand: %s" % name)
            if i + 1 >= len(argv):
                fail("INVALID_INPUT", "missing value for flag %s" % name)
            val = argv[i + 1]
            i += 2
        if name not in KNOWN_FLAGS:
            fail("INVALID_INPUT", "unknown flag: %s" % name)
        if val == "":
            fail("INVALID_INPUT", "empty value for flag %s" % name)
        if name == "--out" and name in values:
            fail("INVALID_INPUT", "duplicate --out flag")
        values[name] = val  # last occurrence wins
    for name in KNOWN_FLAGS:
        if name not in values:
            fail("INVALID_INPUT", "missing required flag %s" % name)
    return values


# --------------------------------------------------------------------------- #
# YAML / JSON loading
# --------------------------------------------------------------------------- #

if yaml is not None:

    class StrictLoader(yaml.SafeLoader):
        pass

    # Restrict implicit resolvers to JSON-compatible types:
    # only true/false are booleans, no timestamps.
    StrictLoader.yaml_implicit_resolvers = {
        k: [(tag, rx) for (tag, rx) in v
            if tag not in ("tag:yaml.org,2002:bool", "tag:yaml.org,2002:timestamp")]
        for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }
    StrictLoader.add_implicit_resolver(
        "tag:yaml.org,2002:bool",
        re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
        list("tTfF"),
    )

    def _construct_bool(loader, node):
        value = loader.construct_scalar(node)
        return value.lower() == "true"

    StrictLoader.add_constructor("tag:yaml.org,2002:bool", _construct_bool)

    def _construct_timestamp(loader, node):
        return loader.construct_scalar(node)

    StrictLoader.add_constructor("tag:yaml.org,2002:timestamp", _construct_timestamp)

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
                hkey = _key_to_str(key)
            except TypeError:
                raise yaml.constructor.ConstructorError(
                    None, None, "unsupported mapping key", key_node.start_mark)
            if hkey in seen:
                raise yaml.constructor.ConstructorError(
                    None, None, "duplicate key %r" % hkey, key_node.start_mark)
            seen.add(hkey)
        loader.flatten_mapping(node)
        result = {}
        for key_node, value_node in node.value:
            key = loader.construct_object(key_node, deep=True)
            value = loader.construct_object(value_node, deep=True)
            result[_key_to_str(key)] = value
        return result

    StrictLoader.add_constructor("tag:yaml.org,2002:map", _construct_mapping)

    def _construct_seq(loader, node):
        return loader.construct_sequence(node, deep=True)

    StrictLoader.add_constructor("tag:yaml.org,2002:seq", _construct_seq)


def _key_to_str(key):
    if isinstance(key, str):
        return key
    if key is None:
        return "null"
    if isinstance(key, bool):
        return "true" if key else "false"
    if isinstance(key, (int, float)):
        return str(key)
    raise TypeError("unsupported key type")


def _check_json_types(value, label):
    """Ensure the value only contains standard JSON types."""
    if value is None or isinstance(value, (bool, str)):
        return
    if isinstance(value, int):
        return
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            fail("PARSE_ERROR", "%s: non-finite numbers are not valid JSON values" % label)
        return
    if isinstance(value, list):
        for item in value:
            _check_json_types(item, label)
        return
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str):
                fail("PARSE_ERROR", "%s: non-string mapping key" % label)
            _check_json_types(v, label)
        return
    fail("PARSE_ERROR", "%s: unsupported value type %s" % (label, type(value).__name__))


def read_text(path, label):
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        fail("MISSING_FILE", "%s could not be read: %s" % (label, exc.strerror or exc))
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        fail("PARSE_ERROR", "%s is not valid UTF-8" % label)
    if text.startswith("﻿"):
        text = text[1:]
    return text


def load_yaml(path, label):
    text = read_text(path, label)
    if yaml is None:
        fail("PARSE_ERROR", "%s: YAML support unavailable (PyYAML not installed)" % label)
    try:
        docs = list(yaml.load_all(text, Loader=StrictLoader))
    except yaml.YAMLError as exc:
        msg = str(exc).replace("\n", " ")
        fail("PARSE_ERROR", "%s could not be parsed: %s" % (label, msg))
    except RecursionError:
        fail("PARSE_ERROR", "%s could not be parsed: recursive structure" % label)
    if len(docs) == 0:
        data = None
    elif len(docs) == 1:
        data = docs[0]
    else:
        fail("PARSE_ERROR", "%s contains multiple YAML documents" % label)
    _check_json_types(data, label)
    return data


def _reject_constant(name):
    raise ValueError("invalid JSON constant %s" % name)


def _json_pairs(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("duplicate key %r" % k)
        result[k] = v
    return result


def load_json(path, label):
    text = read_text(path, label)
    if text.strip() == "":
        return None
    try:
        data = json.loads(text, object_pairs_hook=_json_pairs,
                          parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        fail("PARSE_ERROR", "%s could not be parsed: %s" % (label, exc))
    return data


def parse_env(path):
    """Parse env.list (KEY=VALUE per line, blank lines and # comments ignored)."""
    if not os.path.isfile(path):
        fail("MISSING_FILE", "env.list not found: %s" % path)
    text = read_text(path, "env.list")
    env = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        if key:
            env[key] = _clean_env_value(value)
    return env


_QUOTED_RE = re.compile(r"""^(["'])(.*)\1(?:\s+#.*)?$""", re.S)


def _clean_env_value(value):
    """Trim an env.list value: drop matching surrounding quotes and
    trailing inline comments (` # ...`) on unquoted values."""
    value = value.strip()
    m = _QUOTED_RE.match(value)
    if m:
        return m.group(2)
    m = re.search(r"\s+#", value)
    if m:
        value = value[:m.start()]
    return value.strip()


# --------------------------------------------------------------------------- #
# Fragments
# --------------------------------------------------------------------------- #

FRAGMENT_RE = re.compile(r"^\{\{\s*fragment\s*:\s*(.*?)\s*\}\}$", re.S)
FRAGMENT_NAME_RE = re.compile(r"^[a-z0-9_]+$")

# Paths (tuples) that must hold an object in the final document.
OBJECT_PATHS = {(), ("training",), ("resources",), ("resources", "accelerators", "*")}
# Paths that must hold an array in the final document.
ARRAY_PATHS = {("resources", "accelerators")}


class FragmentResolver(object):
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
        data = load_yaml(path, "fragments/meta.yaml")
        if data is None:
            return {}
        if not isinstance(data, dict):
            fail("INVALID_STRUCTURE", "fragments/meta.yaml must contain an object")
        return data

    def _deprecation(self, name, content_meta):
        reason = None
        entry = self.meta.get(name)
        if isinstance(entry, dict) and entry.get("deprecated_reason") is not None:
            reason = entry["deprecated_reason"]
        elif isinstance(content_meta, dict) and content_meta.get("deprecated_reason") is not None:
            reason = content_meta["deprecated_reason"]
        if reason is None or name in self.warned:
            return
        self.warned.add(name)
        if not isinstance(reason, str):
            reason = json.dumps(reason, sort_keys=True, ensure_ascii=False)
        self.warnings.append(("FRAGMENT_DEPRECATED %s %s" % (name, reason)).rstrip())

    def _load(self, name):
        if name in self.cache:
            return self.cache[name]
        path = os.path.join(self.dir, name + ".yaml")
        if name == "meta" or not os.path.isfile(path):
            fail("UNKNOWN_FRAGMENT", "fragment %s not found (expected fragments/%s.yaml)"
                 % (name, name))
        data = load_yaml(path, "fragments/%s.yaml" % name)
        content_meta = None
        if isinstance(data, dict) and "_meta" in data:
            data = dict(data)
            content_meta = data.pop("_meta")
        self.cache[name] = (data, content_meta)
        return self.cache[name]

    @staticmethod
    def placeholder_name(value):
        if not isinstance(value, str) or "{{" not in value or "fragment" not in value:
            return None
        m = FRAGMENT_RE.match(value.strip())
        if not m:
            if re.search(r"\{\{\s*fragment\s*:", value):
                fail("INVALID_TEMPLATE", "fragment placeholder must be the entire value: %r"
                     % value)
            return None
        name = m.group(1)
        if not FRAGMENT_NAME_RE.match(name):
            fail("INVALID_TEMPLATE", "invalid fragment name %r" % name)
        return name

    def expand_fragment(self, name, stack, path=None):
        if name in stack:
            cycle = stack[stack.index(name):] + [name]
            fail("FRAGMENT_CYCLE", "fragment cycle detected: %s" % " -> ".join(cycle))
        data, content_meta = self._load(name)
        self._deprecation(name, content_meta)
        return self.expand(data, stack + [name], path)

    def expand(self, value, stack, path):
        """Recursively replace placeholders. `path` is the document path
        (tuple) or None when inside a list / fragment-relative context."""
        name = self.placeholder_name(value)
        if name is not None:
            result = self.expand_fragment(name, stack, path)
            if path is not None and path in OBJECT_PATHS and not isinstance(result, dict):
                fail("INVALID_TEMPLATE",
                     "fragment %s evaluates to %s but %s requires an object"
                     % (name, json_type(result), pointer(list(path)) or "/"))
            if path is not None and path in ARRAY_PATHS and not isinstance(result, list):
                fail("INVALID_TEMPLATE",
                     "fragment %s evaluates to %s but %s requires an array"
                     % (name, json_type(result), pointer(list(path))))
            return result
        if isinstance(value, dict):
            out = {}
            for k in sorted(value.keys()):
                sub_path = path + (k,) if path is not None else None
                out[k] = self.expand(value[k], stack, sub_path)
            return {k: out[k] for k in value.keys()}
        if isinstance(value, list):
            sub_path = path + ("*",) if path is not None else None
            return [self.expand(v, stack, sub_path) for v in value]
        return value


def check_fragment_positions(raw_layers, expanded_layers):
    """Array-valued fragments placed where another layer holds an object."""
    def collect_objects(value, path, acc):
        if isinstance(value, dict):
            acc.add(path)
            for k, v in value.items():
                collect_objects(v, path + (k,), acc)

    def find_array_fragments(raw, exp, path, acc):
        if FragmentResolver.placeholder_name(raw) is not None:
            if isinstance(exp, list):
                acc.append((path, FragmentResolver.placeholder_name(raw)))
            return
        if isinstance(raw, dict) and isinstance(exp, dict):
            for k, v in raw.items():
                if k in exp:
                    find_array_fragments(v, exp[k], path + (k,), acc)

    obj_paths = []
    for data in expanded_layers:
        acc = set()
        collect_objects(data, (), acc)
        obj_paths.append(acc)
    for i, (raw, exp) in enumerate(zip(raw_layers, expanded_layers)):
        found = []
        find_array_fragments(raw, exp, (), found)
        for path, name in found:
            for j, objs in enumerate(obj_paths):
                if j != i and path in objs:
                    fail("INVALID_TEMPLATE",
                         "fragment %s evaluates to array but %s requires an object"
                         % (name, pointer(list(path)) or "/"))


# --------------------------------------------------------------------------- #
# Environment interpolation
# --------------------------------------------------------------------------- #

ENV_RE = re.compile(r"\$\{([^}]*)\}")


def interpolate(value, env):
    if isinstance(value, str):
        if "${" not in value:
            return value

        def repl(m):
            var = m.group(1)
            if var not in env:
                fail("UNKNOWN_ENV_VAR", "%s is not defined" % var)
            return env[var]
        return ENV_RE.sub(repl, value).strip()
    if isinstance(value, dict):
        out = {}
        for k in sorted(value.keys()):
            out[k] = interpolate(value[k], env)
        return out
    if isinstance(value, list):
        return [interpolate(v, env) for v in value]
    return value


# --------------------------------------------------------------------------- #
# Merge
# --------------------------------------------------------------------------- #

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


def escape_pointer(token):
    return token.replace("~", "~0").replace("/", "~1")


def pointer(path):
    if not path:
        return ""
    return "".join("/" + escape_pointer(p) for p in path)


class Node(object):
    """Value annotated with the source layer that last set it."""
    __slots__ = ("value", "source")

    def __init__(self, value, source):
        self.value = value
        self.source = source


def annotate(value, source):
    if isinstance(value, dict):
        return Node({k: annotate(v, source) for k, v in value.items()}, source)
    return Node(value, source)


def strip(node):
    if isinstance(node.value, dict):
        return {k: strip(v) for k, v in node.value.items()}
    return node.value


def merge_into(lower, upper_value, source, path, warnings):
    """Merge a raw value from `source` over annotated node `lower`."""
    if isinstance(lower.value, dict) and isinstance(upper_value, dict):
        lower.source = source
        for key in sorted(upper_value.keys()):
            sub = upper_value[key]
            if key in lower.value:
                lower.value[key] = merge_into(lower.value[key], sub, source,
                                              path + [key], warnings)
            else:
                lower.value[key] = annotate(sub, source)
        return lower
    if json_type(lower.value) != json_type(upper_value):
        warnings.append("CONFLICT %s %s -> %s" % (pointer(path) or "/", lower.source, source))
    return annotate(upper_value, source)


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #

def is_positive_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def validate(doc):
    if not isinstance(doc, dict):
        fail("INVALID_STRUCTURE",
             "merged configuration must be an object, got %s" % json_type(doc))

    for key in ("experiment_name", "training", "resources"):
        if key not in doc:
            fail("MISSING_KEY", "%s is required" % key)

    name = doc["experiment_name"]
    if not isinstance(name, str):
        fail("INVALID_VALUE", "experiment_name must be a string")
    if name.strip() == "":
        fail("MISSING_KEY", "experiment_name must contain at least one non-whitespace character")

    if not isinstance(doc["training"], dict):
        fail("INVALID_VALUE", "training must be an object")

    resources = doc["resources"]
    if not isinstance(resources, dict):
        fail("INVALID_VALUE", "resources must be an object")

    if "accelerators" not in resources and "profile" not in resources:
        fail("MISSING_KEY", "resources must include either accelerators or profile")

    if "accelerators" in resources:
        accs = resources["accelerators"]
        if not isinstance(accs, list):
            fail("INVALID_VALUE", "resources.accelerators must be an array")
        for idx, acc in enumerate(accs):
            where = "resources.accelerators[%d]" % idx
            if not isinstance(acc, dict):
                fail("INVALID_VALUE", "%s must be an object" % where)
            if "type" not in acc or not isinstance(acc["type"], str):
                fail("INVALID_VALUE", "%s.type must be a string" % where)
            if "count" not in acc or not is_positive_int(acc["count"]):
                fail("INVALID_VALUE", "%s.count must be a positive integer" % where)

    if "profile" in resources and not isinstance(resources["profile"], str):
        fail("INVALID_VALUE", "resources.profile must be a string")

    if "world_size" in resources and not is_positive_int(resources["world_size"]):
        fail("INVALID_VALUE", "resources.world_size must be a positive integer")


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def run(argv):
    args = parse_args(argv)
    base_path = args["--base"]
    overrides_dir = args["--overrides"]
    fragments_dir = args["--fragments"]
    flags_path = args["--flags"]
    env_path = args["--env"]
    out_dir = args["--out"]

    defaults_path = os.path.join(overrides_dir, "defaults.yaml")
    run_path = os.path.join(overrides_dir, "run.yaml")

    if not os.path.isfile(base_path):
        fail("MISSING_FILE", "base file not found: %s" % base_path)
    if not os.path.isfile(defaults_path):
        fail("MISSING_FILE", "overrides/defaults.yaml not found: %s" % defaults_path)

    base = load_yaml(base_path, "base.yaml")
    defaults = load_yaml(defaults_path, "defaults.yaml")
    run_layer = None
    has_run = os.path.isfile(run_path)
    if has_run:
        run_layer = load_yaml(run_path, "run.yaml")
    flags = None
    if os.path.isfile(flags_path):
        flags = load_json(flags_path, "flags.json")
    env = parse_env(env_path)

    layers = [("base.yaml", base), ("defaults.yaml", defaults)]
    if has_run:
        layers.append(("run.yaml", run_layer))
    layers.append(("flags.json", flags))

    for source, data in layers:
        if (data is not None and not isinstance(data, dict)
                and FragmentResolver.placeholder_name(data) is None):
            fail("INVALID_STRUCTURE",
                 "%s must contain an object at the top level, got %s"
                 % (source, json_type(data)))

    # Fragment expansion (per layer, before merging).
    resolver = FragmentResolver(fragments_dir)
    raw_layers = [data for _, data in layers]
    layers = [(source, resolver.expand(data, [], ())) for source, data in layers]
    check_fragment_positions(raw_layers, [data for _, data in layers])
    defaults = layers[1][1]

    warnings = list(resolver.warnings)
    merged = None
    for source, data in layers:
        if data is None:
            continue  # empty / absent layer
        if merged is None:
            merged = annotate(data, source)
        else:
            merged = merge_into(merged, data, source, [], warnings)

    doc = strip(merged) if merged is not None else None

    # Defaults injection: fill missing top-level sections from defaults.yaml.
    if isinstance(doc, dict) and isinstance(defaults, dict):
        for key, value in defaults.items():
            if key not in doc:
                doc[key] = value

    # Environment interpolation happens after conflicts are computed.
    doc = interpolate(doc, env)

    validate(doc)

    spec_text = json.dumps(doc, sort_keys=True, ensure_ascii=False,
                           separators=(",", ":")) + "\n"
    warn_text = "".join(w + "\n" for w in warnings) if warnings else "\n"

    if not os.path.isdir(out_dir):
        try:
            os.makedirs(out_dir)
        except OSError as exc:
            fail("INVALID_INPUT", "cannot create output directory %s: %s" % (out_dir, exc))
    with open(os.path.join(out_dir, "final_spec.json"), "w", encoding="utf-8") as fh:
        fh.write(spec_text)
    with open(os.path.join(out_dir, "warnings.txt"), "w", encoding="utf-8") as fh:
        fh.write(warn_text)


def main():
    try:
        run(sys.argv[1:])
    except SynthError as err:
        envelope = {"error": {"code": err.code, "message": err.message}}
        sys.stderr.write(json.dumps(envelope) + "\n")
        return 1
    except Exception as exc:  # last-resort guard
        envelope = {"error": {"code": "INVALID_INPUT", "message": "unexpected error: %s" % exc}}
        sys.stderr.write(json.dumps(envelope) + "\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
