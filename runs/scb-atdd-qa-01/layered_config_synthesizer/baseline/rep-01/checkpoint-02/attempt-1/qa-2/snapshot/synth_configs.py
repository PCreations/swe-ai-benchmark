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


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

KNOWN_FLAGS = ("--base", "--overrides", "--fragments", "--flags", "--env", "--out")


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
            if name not in KNOWN_FLAGS:
                if name.startswith("-"):
                    raise SynthError("INVALID_INPUT", "unknown flag: %s" % name)
                raise SynthError("INVALID_INPUT", "unexpected argument or subcommand: %s" % name)
            if i + 1 >= len(argv):
                raise SynthError("INVALID_INPUT", "flag %s requires a value" % name)
            value = argv[i + 1]
            i += 2
        if name not in KNOWN_FLAGS:
            raise SynthError("INVALID_INPUT", "unknown flag: %s" % name)
        if name == "--out" and name in values:
            raise SynthError("INVALID_INPUT", "duplicate --out flag")
        values[name] = value
    for flag in KNOWN_FLAGS:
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
        data = parse_yaml(read_text(path, "fragments/meta.yaml"), "fragments/meta.yaml")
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
        data = parse_yaml(read_text(path, label), label)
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
                self.warnings.append("FRAGMENT_DEPRECATED %s %s" % (name, reason))
            result = self.expand(data, path, stack + (name,))
            if isinstance(result, list):
                raise SynthError("INVALID_TEMPLATE",
                                 "fragment '%s' at %s evaluates to array; fragment content "
                                 "must be an object or scalar" % (name, pointer(path) or "/"))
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


def interpolate(value, env):
    if isinstance(value, str):
        if "${" not in value:
            return value

        def repl(m):
            key = m.group(1).strip()
            if key not in env:
                raise SynthError("UNKNOWN_ENV_VAR", "%s is not defined" % key)
            return env[key]
        return _ENV_RE.sub(repl, value)
    if isinstance(value, dict):
        return {k: interpolate(v, env) for k, v in value.items()}
    if isinstance(value, list):
        return [interpolate(v, env) for v in value]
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
        self.warnings = []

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
            frag_type = self.inlined.get(tuple(path))
            if ("object" in (json_type(low), json_type(high))
                    and frag_type not in (None, "object", "null")):
                raise SynthError("INVALID_TEMPLATE",
                                 "fragment at %s evaluates to %s where an object is required"
                                 % (pointer(path) or "/", frag_type))
            loser = self._source_of(path)
            self.warnings.append("CONFLICT %s %s -> %s" % (pointer(path), loser, source))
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


def validate(doc):
    if not isinstance(doc, dict):
        raise SynthError("INVALID_STRUCTURE",
                         "merged document must be an object, got %s" % json_type(doc))

    if "experiment_name" not in doc or doc["experiment_name"] is None:
        raise SynthError("MISSING_KEY", "experiment_name is required")
    name = doc["experiment_name"]
    if not isinstance(name, str):
        raise SynthError("INVALID_VALUE", "experiment_name must be a string")
    if not name.strip():
        raise SynthError("MISSING_KEY", "experiment_name must contain non-whitespace characters")

    if "training" not in doc or doc["training"] is None:
        raise SynthError("MISSING_KEY", "training is required")
    if not isinstance(doc["training"], dict):
        raise SynthError("INVALID_VALUE", "training must be an object")

    if "resources" not in doc or doc["resources"] is None:
        raise SynthError("MISSING_KEY", "resources is required")
    res = doc["resources"]
    if not isinstance(res, dict):
        raise SynthError("INVALID_VALUE", "resources must be an object")

    has_acc = "accelerators" in res
    has_profile = "profile" in res
    if not has_acc and not has_profile:
        raise SynthError("MISSING_KEY",
                         "resources must include either resources.accelerators or resources.profile")

    if has_acc:
        acc = res["accelerators"]
        if not isinstance(acc, list):
            raise SynthError("INVALID_VALUE", "resources.accelerators must be an array")
        for i, item in enumerate(acc):
            if not isinstance(item, dict):
                raise SynthError("INVALID_VALUE",
                                 "resources.accelerators[%d] must be an object" % i)
            if not isinstance(item.get("type"), str):
                raise SynthError("INVALID_VALUE",
                                 "resources.accelerators[%d].type must be a string" % i)
            if not is_positive_int(item.get("count")):
                raise SynthError("INVALID_VALUE",
                                 "resources.accelerators[%d].count must be a positive integer" % i)

    if has_profile and not isinstance(res["profile"], str):
        raise SynthError("INVALID_VALUE", "resources.profile must be a string")

    if "world_size" in res and not is_positive_int(res["world_size"]):
        raise SynthError("INVALID_VALUE", "resources.world_size must be a positive integer")


# ---------------------------------------------------------------------------
# Main pipeline
# ---------------------------------------------------------------------------

def _strip_inline_comment(value):
    m = re.search(r"\s#", value)
    if m:
        value = value[:m.start()]
    return value.strip()


def parse_env(path):
    env = {}
    if not is_file(path):
        return env
    try:
        with open(path, "rb") as fh:
            text = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return env
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        if line.startswith("export "):
            key = key[len("export "):]
        value = value.strip()
        if value[:1] in ("\"", "'") and value.find(value[0], 1) != -1:
            q = value[0]
            end = value.find(q, 1)
            rest = value[end + 1:].strip()
            if not rest or rest.startswith("#"):
                value = value[1:end]
            else:
                value = _strip_inline_comment(value)
        else:
            value = _strip_inline_comment(value)
        key = key.strip()
        if not key:
            continue
        env[key] = value
    return env


def run(argv):
    if yaml is None:
        raise SynthError("PARSE_ERROR", "PyYAML is required but not installed")
    args = parse_args(argv)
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

    base = parse_yaml(read_text(base_path, "base.yaml"), "base.yaml")
    defaults = parse_yaml(read_text(defaults_path, "overrides/defaults.yaml"),
                          "overrides/defaults.yaml")

    run_path = os.path.join(overrides_dir, "run.yaml")
    run_layer = None
    if is_file(run_path):
        run_layer = parse_yaml(read_text(run_path, "overrides/run.yaml"), "overrides/run.yaml")

    flags_layer = None
    if is_file(flags_path):
        text = read_text(flags_path, "flags.json")
        if text.strip():
            flags_layer = parse_json(text, "flags.json")

    if not is_file(env_path):
        raise SynthError("MISSING_FILE", "env.list not found: %s" % env_path)
    read_text(env_path, "env.list")
    env = parse_env(env_path)

    resolver = FragmentResolver(args["--fragments"])
    base = resolver.expand(base)
    defaults = resolver.expand(defaults)
    run_layer = resolver.expand(run_layer)
    flags_layer = resolver.expand(flags_layer)

    layers = ((base, "base.yaml"), (defaults, "defaults.yaml"),
              (run_layer, "run.yaml"), (flags_layer, "flags.json"))
    for layer, source in layers:
        if layer is not None and not isinstance(layer, dict):
            if () in resolver.inlined:
                raise SynthError("INVALID_TEMPLATE",
                                 "fragment inlined at the root of %s must be an object, got %s"
                                 % (source, json_type(layer)))
            raise SynthError("INVALID_STRUCTURE",
                             "%s must contain an object at the top level, got %s"
                             % (source, json_type(layer)))

    merger = Merger(resolver.inlined)
    for layer, source in layers:
        if layer is None:
            continue  # absent / empty layer
        merger.apply(layer, source)

    doc = merger.doc if merger.has_doc else None
    if not isinstance(doc, dict):
        raise SynthError("INVALID_STRUCTURE",
                         "merged document must be an object, got %s" % json_type(doc))

    # Defaults injection: fill missing top-level sections only.
    if isinstance(defaults, dict):
        for key, value in defaults.items():
            if key not in doc:
                doc[key] = value

    _check_template_positions(doc, resolver.inlined)
    doc = interpolate(doc, env)
    validate(doc)

    spec_text = json.dumps(doc, sort_keys=True, ensure_ascii=False,
                           separators=(",", ":"), allow_nan=False) + "\n"
    all_warnings = resolver.warnings + merger.warnings
    warn_text = ("\n".join(all_warnings) + "\n") if all_warnings else ""

    try:
        os.makedirs(out_dir, exist_ok=True)
        with open(os.path.join(out_dir, "final_spec.json"), "w", encoding="utf-8",
                  newline="\n") as fh:
            fh.write(spec_text)
        with open(os.path.join(out_dir, "warnings.txt"), "w", encoding="utf-8",
                  newline="\n") as fh:
            fh.write(warn_text)
    except OSError as exc:
        raise SynthError("INVALID_INPUT", "cannot write to output directory %s: %s" % (out_dir, exc))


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
