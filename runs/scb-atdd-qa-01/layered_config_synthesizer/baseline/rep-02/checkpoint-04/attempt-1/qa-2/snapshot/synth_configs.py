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
    def __init__(self, code, message, path=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.path = path


def fail(code, message, path=None):
    raise SynthError(code, message, path)


class MultiError(SynthError):
    """Several blocking violations for a single run: list of (code, message, path)."""

    def __init__(self, errors):
        code, message, path = errors[0]
        SynthError.__init__(self, code, message, path)
        self.errors = errors


# --------------------------------------------------------------------------- #
# CLI parsing
# --------------------------------------------------------------------------- #

KNOWN_FLAGS = ("--base", "--overrides", "--fragments", "--flags", "--env", "--out",
               "--manifest", "--schema", "--hardware")
REQUIRED_FLAGS = ("--base", "--overrides", "--fragments", "--flags", "--env", "--out")
MANIFEST_REQUIRED_FLAGS = ("--base", "--overrides", "--fragments", "--manifest", "--env",
                           "--out")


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
    required = MANIFEST_REQUIRED_FLAGS if "--manifest" in values else REQUIRED_FLAGS
    for name in required:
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


_QUOTED_RE = re.compile(r"""^(["'])(.*)\1$""", re.S)


def _clean_env_value(value):
    """Trim an env.list value and drop matching surrounding quotes."""
    value = value.strip()
    m = _QUOTED_RE.match(value)
    if m:
        return m.group(2).strip()
    # Unquoted values: drop an inline " # comment".
    value = re.split(r"\s+#", value, 1)[0].strip()
    return value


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
    def __init__(self, fragments_dir, run_id=None):
        self.run_id = run_id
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
        if self.run_id is not None:
            msg = "FRAGMENT_DEPRECATED %s %s %s" % (self.run_id, name, reason)
        else:
            msg = "FRAGMENT_DEPRECATED %s %s" % (name, reason)
        self.warnings.append(msg.rstrip())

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


INT_PATHS = (("resources", "world_size"), ("resources", "accelerators", None, "count"))
INT_LITERAL_RE = re.compile(r"^[+]?[0-9]+$")


def _int_path(path):
    for pattern in INT_PATHS:
        if len(pattern) == len(path) and all(
                p is None or p == q for p, q in zip(pattern, path)):
            return True
    return False


def interpolate(value, env, path=()):
    result = _interpolate(value, env, path)
    return result


def _interpolate(value, env, path):
    if isinstance(value, str):
        out = _interp_str(value, env, path)
        if out is not value:
            out = out.strip()
            if _int_path(path) and INT_LITERAL_RE.match(out):
                return int(out)
        return out
    if isinstance(value, dict):
        out = {}
        for k in sorted(value.keys()):
            nk = _interp_str(k, env, path + (k,))
            out[nk] = _interpolate(value[k], env, path + (nk,))
        return out
    if isinstance(value, list):
        return [_interpolate(v, env, path + (str(i),)) for i, v in enumerate(value)]
    return value


def _interp_str(value, env, path):
    if True:
        if "${" not in value:
            return value

        def repl(m):
            var = m.group(1)
            if var not in env and var.strip() in env:
                var = var.strip()
            if var not in env:
                fail("UNKNOWN_ENV_VAR", "%s is not defined" % var,
                     pointer(list(path)) or "/")
            return env[var]
        return ENV_RE.sub(repl, value)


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


MERGE_ENV = {}


def _effective_type(value, path):
    """JSON type a value will have once interpolated (int-typed fields are
    coerced from integer literals)."""
    if isinstance(value, str) and "${" in value and _int_path(tuple(path)):
        try:
            out = _interp_str(value, MERGE_ENV, tuple(path)).strip()
        except SynthError:
            return "string"
        if INT_LITERAL_RE.match(out):
            return "number"
    return json_type(value)


def merge_into(lower, upper_value, source, path, warnings, run_id=None):
    """Merge a raw value from `source` over annotated node `lower`."""
    if isinstance(lower.value, dict) and isinstance(upper_value, dict):
        lower.source = source
        for key in sorted(upper_value.keys()):
            sub = upper_value[key]
            if key in lower.value:
                lower.value[key] = merge_into(lower.value[key], sub, source,
                                              path + [key], warnings, run_id)
            else:
                lower.value[key] = annotate(sub, source)
        return lower
    if _effective_type(lower.value, path) != _effective_type(upper_value, path):
        ptr = pointer(path) or "/"
        if run_id is not None:
            warnings.append((ptr, "CONFLICT %s %s %s -> %s"
                             % (run_id, ptr, lower.source, source)))
        else:
            warnings.append((ptr, "CONFLICT %s %s -> %s" % (ptr, lower.source, source)))
    return annotate(upper_value, source)


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #

def is_positive_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def validate(doc, has_profile=False):
    if not isinstance(doc, dict):
        fail("INVALID_STRUCTURE",
             "merged configuration must be an object, got %s" % json_type(doc), "/")

    for key in ("experiment_name", "training", "resources"):
        if key not in doc:
            fail("MISSING_KEY", "%s is required" % key, "/" + key)

    name = doc["experiment_name"]
    if not isinstance(name, str):
        fail("INVALID_VALUE", "experiment_name must be a string", "/experiment_name")
    if name.strip() == "":
        fail("MISSING_KEY", "experiment_name must contain at least one non-whitespace character",
             "/experiment_name")

    if not isinstance(doc["training"], dict):
        fail("INVALID_VALUE", "training must be an object", "/training")

    resources = doc["resources"]
    if not isinstance(resources, dict):
        fail("INVALID_VALUE", "resources must be an object", "/resources")

    if "accelerators" not in resources and "profile" not in resources and not has_profile:
        fail("MISSING_KEY", "resources must include either accelerators or profile",
             "/resources")

    if "accelerators" in resources:
        accs = resources["accelerators"]
        if not isinstance(accs, list):
            fail("INVALID_VALUE", "resources.accelerators must be an array",
                 "/resources/accelerators")
        for idx, acc in enumerate(accs):
            where = "resources.accelerators[%d]" % idx
            ptr = "/resources/accelerators/%d" % idx
            if not isinstance(acc, dict):
                fail("INVALID_VALUE", "%s must be an object" % where, ptr)
            if "type" not in acc or not isinstance(acc["type"], str):
                fail("INVALID_VALUE", "%s.type must be a string" % where, ptr + "/type")
            if "count" not in acc or not is_positive_int(acc["count"]):
                fail("INVALID_VALUE", "%s.count must be a positive integer" % where,
                     ptr + "/count")

    if "profile" in resources and not isinstance(resources["profile"], str):
        fail("INVALID_VALUE", "resources.profile must be a string", "/resources/profile")

    if "world_size" in resources and not is_positive_int(resources["world_size"]):
        fail("INVALID_VALUE", "resources.world_size must be a positive integer",
             "/resources/world_size")


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def run(argv):
    args = parse_args(argv)
    if "--manifest" in args:
        return run_manifest(args)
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
    MERGE_ENV.clear()
    MERGE_ENV.update(env)

    layers = [(os.path.basename(base_path) or "base.yaml", base),
              ("defaults.yaml", defaults)]
    if has_run:
        layers.append(("run.yaml", run_layer))
    layers.append((os.path.basename(flags_path) or "flags.json", flags))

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

    conflicts = []
    merged = None
    for source, data in layers:
        if data is None:
            continue  # empty / absent layer
        if merged is None:
            merged = annotate(data, source)
        else:
            merged = merge_into(merged, data, source, [], conflicts)
    # Conflicts ordered by JSON pointer (stable: layer order for equal pointers).
    warnings = list(resolver.warnings) + [
        text for _, text in sorted(conflicts, key=lambda t: t[0])]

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
    warn_text = "\n".join(warnings) + "\n"

    if not os.path.isdir(out_dir):
        try:
            os.makedirs(out_dir)
        except OSError as exc:
            fail("INVALID_INPUT", "cannot create output directory %s: %s" % (out_dir, exc))
    with open(os.path.join(out_dir, "final_spec.json"), "w", encoding="utf-8") as fh:
        fh.write(spec_text)
    with open(os.path.join(out_dir, "warnings.txt"), "w", encoding="utf-8",
              newline="") as fh:
        fh.write(warn_text)


# --------------------------------------------------------------------------- #
# Manifest mode (Part 3)
# --------------------------------------------------------------------------- #

RUN_ID_RE = re.compile(r"^[a-zA-Z0-9_-]+$")
MANIFEST_COLUMNS = ("run_id", "override_path", "flags_path", "notes")


class ManifestError(SynthError):
    def __init__(self, message, run_id=None, path=None):
        SynthError.__init__(self, "INVALID_MANIFEST", message, path)
        self.run_id = run_id


def resolve_rel(base_dir, path):
    if os.path.isabs(path):
        return path
    return os.path.join(base_dir, path)


def parse_manifest(manifest_path):
    import csv
    import io

    if not os.path.isfile(manifest_path):
        raise ManifestError("manifest not found: %s" % manifest_path, path=manifest_path)
    try:
        with open(manifest_path, "rb") as fh:
            raw = fh.read()
        text = raw.decode("utf-8")
    except OSError as exc:
        raise ManifestError("manifest could not be read: %s" % exc, path=manifest_path)
    except UnicodeDecodeError:
        raise ManifestError("manifest is not valid UTF-8", path=manifest_path)
    if text.startswith("﻿"):
        text = text[1:]
    try:
        records = list(csv.reader(io.StringIO(text, newline=""), strict=True))
    except csv.Error as exc:
        raise ManifestError("manifest could not be parsed: %s" % exc, path=manifest_path)

    def skip(rec):
        if not rec or all(f.strip() == "" for f in rec):
            return True
        return rec[0].lstrip().startswith("#")

    records = [r for r in records if not skip(r)]
    if not records:
        raise ManifestError("manifest is missing a header row", path=manifest_path)
    header = [h.strip() for h in records[0]]
    for col in ("run_id", "override_path"):
        if col not in header:
            raise ManifestError("manifest header is missing required column %s" % col,
                                path=manifest_path)
    index = {}
    for i, name in enumerate(header):
        if name not in index:
            index[name] = i

    manifest_dir = os.path.dirname(os.path.abspath(manifest_path))
    rows = []
    seen = set()
    for rec in records[1:]:
        def get(col):
            i = index.get(col)
            if i is None or i >= len(rec):
                return ""
            return rec[i].strip()
        run_id = get("run_id")
        if run_id == "":
            raise ManifestError("run_id must be a non-empty string", path=manifest_path)
        if not RUN_ID_RE.match(run_id):
            raise ManifestError("run_id %r contains invalid characters" % run_id,
                                path=manifest_path)
        if run_id in seen:
            raise ManifestError("duplicate run_id %s" % run_id, path=manifest_path)
        seen.add(run_id)
        override = get("override_path")
        if override == "":
            raise ManifestError("run %s is missing override_path" % run_id,
                                path=manifest_path)
        flags = get("flags_path") or None
        notes = rec[index["notes"]] if ("notes" in index and index["notes"] < len(rec)) \
            else ""
        rows.append({
            "run_id": run_id,
            "override_label": override,
            "override_path": resolve_rel(manifest_dir, override),
            "flags_label": flags,
            "flags_path": resolve_rel(manifest_dir, flags) if flags else None,
            "notes": notes if notes != "" else None,
        })
    return rows


def process_run(row, args, warnings):
    """Build the spec for one manifest row. Appends (sort_key, text) tuples
    to `warnings`. Returns canonical JSON text or raises SynthError."""
    run_id = row["run_id"]
    base_path = args["--base"]
    overrides_dir = args["--overrides"]
    fragments_dir = args["--fragments"]
    global_flags_path = args.get("--flags")
    env_path = args["--env"]
    defaults_path = os.path.join(overrides_dir, "defaults.yaml")

    # Run-specific files first (most specific failure).
    for label, path in ((row["override_label"], row["override_path"]),
                        (row["flags_label"], row["flags_path"])):
        if path is None:
            continue
        if not os.path.isfile(path):
            if os.path.isdir(path):
                fail("MISSING_FILE", "%s is a directory, not a file" % label, label)
            fail("MISSING_FILE", "%s not found" % label, label)
    if not os.path.isfile(base_path):
        fail("MISSING_FILE", "%s not found" % base_path, base_path)
    if not os.path.isfile(defaults_path):
        fail("MISSING_FILE", "%s not found" % defaults_path, defaults_path)
    if not os.path.isfile(env_path):
        fail("MISSING_FILE", "%s not found" % env_path, env_path)
    hardware_path = args.get("--hardware")
    schema_path = args.get("--schema")
    for path in (hardware_path, schema_path):
        if path is not None and not os.path.isfile(path):
            fail("MISSING_FILE", "%s not found" % path, path)

    def guarded(fn, path, label):
        try:
            return fn(path, label)
        except SynthError as err:
            if err.path is None:
                err.path = label
            if err.code == "PARSE_ERROR":
                err.message = "%s is invalid" % label
            raise

    base = guarded(load_yaml, base_path, "base.yaml")
    defaults = guarded(load_yaml, defaults_path, "defaults.yaml")
    run_layer = guarded(load_yaml, row["override_path"], row["override_label"])
    layers = [("base.yaml", base), ("defaults.yaml", defaults),
              (row["override_label"], run_layer)]
    if row["flags_path"] is not None:
        layers.append((row["flags_label"],
                       guarded(load_json, row["flags_path"], row["flags_label"])))
    if global_flags_path and os.path.isfile(global_flags_path) \
            and os.access(global_flags_path, os.R_OK):
        glabel = os.path.basename(global_flags_path)
        layers.append((glabel, guarded(load_json, global_flags_path, glabel)))
    try:
        env = parse_env(env_path)
    except SynthError as err:
        if err.path is None:
            err.path = env_path
        raise
    MERGE_ENV.clear()
    MERGE_ENV.update(env)

    for source, data in layers:
        if (data is not None and not isinstance(data, dict)
                and FragmentResolver.placeholder_name(data) is None):
            fail("INVALID_STRUCTURE",
                 "%s must contain an object at the top level, got %s"
                 % (source, json_type(data)), source)

    resolver = FragmentResolver(fragments_dir, run_id)
    raw_layers = [data for _, data in layers]
    try:
        expanded = []
        for source, data in layers:
            try:
                expanded.append((source, resolver.expand(data, [], ())))
            except SynthError as err:
                if err.path is None:
                    err.path = source
                raise
        layers = expanded
        check_fragment_positions(raw_layers, [data for _, data in layers])
    finally:
        for w in resolver.warnings:
            warnings.append(("", w))
    defaults = layers[1][1]

    def merge_layers(layer_list, conflicts):
        merged = None
        for source, data in layer_list:
            if data is None:
                continue
            if merged is None:
                merged = annotate(data, source)
            else:
                merged = merge_into(merged, data, source, [], conflicts, run_id)
        return strip(merged) if merged is not None else None

    # ---- Hardware profile resolution (Part 4) ----
    profile = None
    profile_name = None
    if hardware_path is not None:
        hardware = guarded(load_yaml, hardware_path, "hardware.yaml")
        profiles, default_profile = parse_hardware(hardware)
        pre = merge_layers(layers, [])
        ref = None
        if isinstance(pre, dict) and isinstance(pre.get("resources"), dict):
            ref = pre["resources"].get("profile")
        if ref is None:
            ref = default_profile
        if isinstance(ref, str) and "${" in ref:
            ref = _interp_str(ref, env, ("resources", "profile"))
        if not isinstance(ref, str) or ref not in profiles:
            if ref is None:
                msg = "resources.profile is not set and hardware.yaml has no default_profile"
            else:
                msg = "hardware profile %s is not defined in hardware.yaml" % (
                    ref if isinstance(ref, str) else json.dumps(ref))
            if isinstance(ref, str):
                msg = "Profile %s not found" % ref
            fail("UNKNOWN_PROFILE", msg, "/resources/profile")
        profile_name = ref
        profile = profiles[ref]
        hw_defaults = profile.get("defaults")
        if hw_defaults is not None:
            if not isinstance(hw_defaults, dict):
                fail("INVALID_STRUCTURE",
                     "hardware profile %s defaults must be an object" % ref, "hardware.yaml")
            hw_defaults = resolver_expand(fragments_dir, run_id, hw_defaults, warnings)
            layers = layers[:2] + [("hardware.yaml", hw_defaults)] + layers[2:]

    conflicts = []
    try:
        doc = merge_layers(layers, conflicts)
    finally:
        warnings.extend(conflicts)

    if isinstance(doc, dict) and isinstance(defaults, dict):
        for key, value in defaults.items():
            if key not in doc:
                doc[key] = value

    doc = interpolate(doc, env)
    validate(doc, has_profile=profile is not None)

    errors = []
    if profile is not None:
        errors.extend(check_hardware(doc, profile_name, profile))
    if schema_path is not None:
        schema = guarded(load_json, schema_path, "schema.json")
        errors.extend(check_schema(doc, schema))
    if errors:
        raise MultiError(errors)
    return json.dumps(doc, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":")) + "\n"


def resolver_expand(fragments_dir, run_id, data, warnings):
    resolver = FragmentResolver(fragments_dir, run_id)
    try:
        return resolver.expand(data, [], ())
    finally:
        seen = set(w for _, w in warnings)
        for w in resolver.warnings:
            if w not in seen:
                warnings.append(("", w))


# --------------------------------------------------------------------------- #
# Hardware profiles & schema validation (Part 4)
# --------------------------------------------------------------------------- #

def parse_hardware(data):
    """Return (profiles dict, default_profile name or None)."""
    if data is None:
        return {}, None
    if not isinstance(data, dict):
        fail("INVALID_STRUCTURE", "hardware.yaml must contain an object", "hardware.yaml")
    default_profile = data.get("default_profile")
    if default_profile is not None and not isinstance(default_profile, str):
        fail("INVALID_STRUCTURE", "hardware.yaml default_profile must be a string",
             "hardware.yaml")
    if isinstance(data.get("profiles"), dict):
        source = data["profiles"]
    else:
        source = data
    profiles = {}
    for name, entry in source.items():
        if name == "default_profile" or not isinstance(entry, dict):
            continue
        profiles[name] = entry
    return profiles, default_profile


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _lookup_field(doc, field):
    """Locate a constrained field; returns (pointer, value) or (None, None)."""
    if "." in field or "/" in field:
        parts = [p for p in re.split(r"[./]", field) if p]
        candidates = [parts]
    else:
        candidates = [["resources", field], [field], ["training", field]]
    for parts in candidates:
        cur = doc
        ok = True
        for p in parts:
            if isinstance(cur, dict) and p in cur:
                cur = cur[p]
            else:
                ok = False
                break
        if ok:
            return pointer(parts), cur
    return None, None


def _fmt_num(value):
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def check_hardware(doc, name, profile):
    errors = []
    rules = []  # (field, kind, limit)
    if profile.get("max_world_size") is not None:
        rules.append(("world_size", "max", profile["max_world_size"]))
    if profile.get("min_world_size") is not None:
        rules.append(("world_size", "min", profile["min_world_size"]))
    constraints = profile.get("constraints")
    if isinstance(constraints, dict):
        for key in sorted(constraints.keys()):
            limit = constraints[key]
            if key.endswith("_multiple_of"):
                rules.append((key[:-len("_multiple_of")], "multiple_of", limit))
            elif key.startswith("max_"):
                rules.append((key[4:], "max", limit))
            elif key.startswith("min_"):
                rules.append((key[4:], "min", limit))
            elif key.endswith("_max"):
                rules.append((key[:-4], "max", limit))
            elif key.endswith("_min"):
                rules.append((key[:-4], "min", limit))
    elif isinstance(constraints, list):
        for item in constraints:
            if isinstance(item, dict):
                for key in sorted(item.keys()):
                    limit = item[key]
                    if key.endswith("_multiple_of"):
                        rules.append((key[:-len("_multiple_of")], "multiple_of", limit))
                    elif key.startswith("max_"):
                        rules.append((key[4:], "max", limit))
                    elif key.startswith("min_"):
                        rules.append((key[4:], "min", limit))

    seen = set()
    for field, kind, limit in rules:
        if (field, kind) in seen or not _is_number(limit):
            continue
        seen.add((field, kind))
        ptr, value = _lookup_field(doc, field)
        if ptr is None or not _is_number(value):
            continue
        if kind == "max" and value > limit:
            errors.append(("HARDWARE_CONSTRAINT",
                           "%s must be at most %s" % (field, _fmt_num(limit)), ptr))
        elif kind == "min" and value < limit:
            errors.append(("HARDWARE_CONSTRAINT",
                           "%s must be at least %s" % (field, _fmt_num(limit)), ptr))
        elif kind == "multiple_of" and limit != 0 and value % limit != 0:
            errors.append(("HARDWARE_CONSTRAINT",
                           "%s must be multiple of %s" % (field, _fmt_num(limit)), ptr))
    return errors


def check_schema(doc, schema):
    try:
        import jsonschema
    except ImportError:
        fail("INVALID_INPUT", "jsonschema package is not installed", "schema.json")
    if schema is None:
        return []
    if not isinstance(schema, (dict, bool)):
        fail("INVALID_INPUT", "schema.json must contain a JSON Schema object", "schema.json")
    try:
        jsonschema.Draft7Validator.check_schema(schema)
    except jsonschema.exceptions.SchemaError as exc:
        fail("INVALID_INPUT", "schema.json is not a valid JSON Schema: %s" % exc.message,
             "schema.json")
    validator = jsonschema.Draft7Validator(schema)
    errors = []
    for err in validator.iter_errors(doc):
        path = pointer([str(p) for p in err.absolute_path]) or "/"
        errors.append(("SCHEMA_ERROR", err.message, path))
    errors.sort(key=lambda e: (e[2], e[1]))
    return errors


def _write(path, text):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)


def _ensure_dir(path):
    if not os.path.isdir(path):
        try:
            os.makedirs(path)
        except OSError as exc:
            fail("INVALID_INPUT", "cannot create output directory %s: %s" % (path, exc))


def _violation(run_id, code, message, path):
    return json.dumps({"run_id": run_id, "code": code, "message": message,
                       "path": path if path is not None else ""},
                      ensure_ascii=False, separators=(",", ":")) + "\n"


def run_manifest(args):
    out_dir = args["--out"]
    for flag, label in (("--hardware", "hardware.yaml"), ("--schema", "schema.json")):
        path = args.get(flag)
        if path is not None and not os.path.isfile(path):
            fail("MISSING_FILE", "%s not found" % label, path)
    try:
        rows = parse_manifest(args["--manifest"])
    except ManifestError as err:
        try:
            _ensure_dir(out_dir)
            _write(os.path.join(out_dir, "violations.ndjson"),
                   _violation(None, err.code, err.message, err.path))
            _write(os.path.join(out_dir, "warnings.txt"), "\n")
            _write(os.path.join(out_dir, "summary.json"), json.dumps(
                {"total_runs": 0, "succeeded": 0, "failed": 0, "runs": []},
                indent=2) + "\n")
        except (OSError, SynthError):
            pass
        raise

    _ensure_dir(out_dir)
    spec_dir = os.path.join(out_dir, "out")
    _ensure_dir(spec_dir)

    summary_runs = []
    warn_lines = []
    violations = []
    succeeded = 0
    for row in rows:
        run_id = row["run_id"]
        warnings = []
        status = "ok"
        try:
            spec_text = process_run(row, args, warnings)
        except MultiError as err:
            status = "error"
            for code, message, path in err.errors:
                violations.append(_violation(run_id, code, message, path))
        except SynthError as err:
            status = "error"
            violations.append(_violation(run_id, err.code, err.message, err.path))
        except Exception as exc:  # defensive: never abort other runs
            status = "error"
            violations.append(_violation(run_id, "INVALID_INPUT",
                                         "unexpected error: %s" % exc,
                                         row["override_label"]))
        if status == "ok":
            _write(os.path.join(spec_dir, run_id + ".json"), spec_text)
            succeeded += 1
        conf = sorted((t for t in warnings if t[1].startswith("CONFLICT ")),
                      key=lambda t: t[0])  # stable
        other = sorted(t for t in warnings if not t[1].startswith("CONFLICT "))
        ordered = conf + other
        warn_lines.extend(text for _, text in ordered)
        n_conf = sum(1 for _, text in ordered if text.startswith("CONFLICT "))
        summary_runs.append({
            "run_id": run_id,
            "status": status,
            "warnings": len(ordered),
            "conflicts": n_conf,
            "notes": row["notes"],
        })

    summary = {
        "total_runs": len(rows),
        "succeeded": succeeded,
        "failed": len(rows) - succeeded,
        "runs": summary_runs,
    }
    _write(os.path.join(out_dir, "summary.json"),
           json.dumps(summary, indent=2, ensure_ascii=False) + "\n")
    _write(os.path.join(out_dir, "warnings.txt"),
           "\n".join(warn_lines) + "\n")
    if succeeded == 0:
        msg = ("all %d runs failed" % len(rows)) if rows else "manifest contains no runs"
    _write(os.path.join(out_dir, "violations.ndjson"), "".join(violations))

    if succeeded == 0:
        fail("RUN_FAILURE", msg)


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
