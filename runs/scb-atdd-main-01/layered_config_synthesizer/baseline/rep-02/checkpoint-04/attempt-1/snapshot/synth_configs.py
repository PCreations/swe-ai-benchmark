#!/usr/bin/env python3
"""synth_configs: merge layered YAML/JSON inputs into a canonical experiment spec."""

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


# --------------------------------------------------------------------------
# CLI parsing
# --------------------------------------------------------------------------

KNOWN_FLAGS = ("base", "overrides", "fragments", "flags", "env", "out")
ALL_FLAGS = KNOWN_FLAGS + ("manifest", "schema", "hardware")
MANIFEST_REQUIRED = ("base", "overrides", "fragments", "manifest", "env", "out")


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
        if name not in ALL_FLAGS:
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
    required = MANIFEST_REQUIRED if "manifest" in values else KNOWN_FLAGS
    missing = [f for f in required if f not in values]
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


def load_flags(path, label="flags.json"):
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
        raise SynthError("MISSING_FILE", "env.list not found: %s" % path)
    text = read_text(path, "env.list")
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
# Fragments
# --------------------------------------------------------------------------

_FRAG_FULL = re.compile(r"^\s*\{\{\s*fragment\s*:(.*)\}\}\s*$", re.S)
_FRAG_ANY = re.compile(r"\{\{\s*fragment\s*:")
_FRAG_NAME = re.compile(r"^[a-z0-9_]+$")

# Positions (JSON pointers relative to a layer root) that require a given type.
_REQUIRED_TYPES = {
    "": "object",
    "/training": "object",
    "/resources": "object",
    "/resources/accelerators": "array",
    "/experiment_name": "string",
    "/resources/profile": "string",
}
_ACCEL_ITEM = re.compile(r"^/resources/accelerators/[0-9]+$")


def _required_type(pointer):
    if pointer in _REQUIRED_TYPES:
        return _REQUIRED_TYPES[pointer]
    if _ACCEL_ITEM.match(pointer):
        return "object"
    return None


def _deep_copy(value):
    if isinstance(value, dict):
        return {k: _deep_copy(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_deep_copy(v) for v in value]
    return value


def _reason_text(reason):
    return reason if isinstance(reason, str) else json.dumps(reason, ensure_ascii=False)


class FragmentResolver(object):
    def __init__(self, fragments_dir, run_id=None):
        self.dir = fragments_dir
        self.run_id = run_id
        self.raw = {}
        self.resolved = {}
        self.meta = self._load_meta()
        self.warned = set()
        self.warnings = []

    def _load_meta(self):
        path = os.path.join(self.dir, "meta.yaml")
        if not os.path.isfile(path):
            return {}
        data = load_yaml(path, "fragments/meta.yaml")
        if data is None:
            return {}
        if not isinstance(data, dict):
            raise SynthError("PARSE_ERROR", "fragments/meta.yaml must be a mapping")
        return data

    def _deprecation_reason(self, name, raw):
        entry = self.meta.get(name)
        if isinstance(entry, dict) and entry.get("deprecated_reason") is not None:
            return _reason_text(entry["deprecated_reason"])
        if isinstance(raw, dict) and isinstance(raw.get("_meta"), dict):
            reason = raw["_meta"].get("deprecated_reason")
            if reason is not None:
                return _reason_text(reason)
        return None

    def _load(self, name):
        if name in self.raw:
            return self.raw[name]
        path = os.path.join(self.dir, name + ".yaml")
        if not os.path.isfile(path):
            raise SynthError(
                "UNKNOWN_FRAGMENT", "fragment %s not found" % name, "fragments/%s.yaml" % name
            )
        data = load_yaml(path, "fragments/%s.yaml" % name)
        self.raw[name] = data
        return data

    def _parse_ref(self, value):
        m = _FRAG_FULL.match(value)
        if m is None:
            if _FRAG_ANY.search(value):
                raise SynthError(
                    "INVALID_TEMPLATE",
                    "fragment placeholder must be the entire value: %s" % value,
                )
            return None
        name = m.group(1).strip()
        if not _FRAG_NAME.match(name):
            raise SynthError("INVALID_TEMPLATE", "invalid fragment name: %s" % name)
        return name

    def fragment(self, name, stack):
        if name in stack:
            cycle = stack[stack.index(name):] + [name]
            raise SynthError(
                "FRAGMENT_CYCLE", "fragment cycle detected: %s" % " -> ".join(cycle)
            )
        raw = self._load(name)
        if name not in self.warned:
            reason = self._deprecation_reason(name, raw)
            if reason is not None:
                self.warned.add(name)
                if self.run_id is None:
                    self.warnings.append("FRAGMENT_DEPRECATED %s %s" % (name, reason))
                else:
                    self.warnings.append(
                        "FRAGMENT_DEPRECATED %s %s %s" % (self.run_id, name, reason)
                    )
        if name not in self.resolved:
            content = raw
            if isinstance(content, dict) and "_meta" in content:
                content = {k: v for k, v in content.items() if k != "_meta"}
            self.resolved[name] = self._expand(content, stack + [name], None)
        return _deep_copy(self.resolved[name])

    def _expand(self, value, stack, pointer):
        if isinstance(value, str):
            name = self._parse_ref(value)
            if name is None:
                return value
            result = self.fragment(name, stack)
            if pointer is not None:
                req = _required_type(pointer)
                if req is not None and json_type(result) != req:
                    raise SynthError(
                        "INVALID_TEMPLATE",
                        "fragment %s evaluates to %s but %s requires %s"
                        % (name, json_type(result), pointer or "/", req),
                    )
            return result
        if isinstance(value, list):
            return [
                self._expand(v, stack, None if pointer is None else "%s/%d" % (pointer, i))
                for i, v in enumerate(value)
            ]
        if isinstance(value, dict):
            return {
                k: self._expand(
                    v, stack, None if pointer is None else pointer + "/" + pointer_escape(k)
                )
                for k, v in value.items()
            }
        return value

    def expand_layer(self, data):
        if data is None:
            return None
        return self._expand(data, [], "")


# --------------------------------------------------------------------------
# Environment interpolation
# --------------------------------------------------------------------------

_ENV_TOKEN = re.compile(r"\$\{([^}]*)\}")


def interpolate(value, env, pointer, touched):
    if isinstance(value, str):
        if not _ENV_TOKEN.search(value):
            return value

        def repl(m):
            key = m.group(1)
            if key not in env:
                raise SynthError("UNKNOWN_ENV_VAR", "%s is not defined" % key, pointer)
            return env[key]

        touched.add(pointer)
        return _ENV_TOKEN.sub(repl, value)
    if isinstance(value, list):
        return [interpolate(v, env, "%s/%d" % (pointer, i), touched) for i, v in enumerate(value)]
    if isinstance(value, dict):
        out = {}
        for k in sorted(value.keys()):
            out[k] = interpolate(value[k], env, pointer + "/" + pointer_escape(k), touched)
        return out
    return value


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


def merge_into(node, value, source, pointer, warnings, run_id=None):
    """Merge `value` (higher precedence) onto `node`; return resulting node."""
    if node is None:
        return Node(value, source)
    if isinstance(value, dict) and node.is_object():
        node.source = source
        for key in sorted(value.keys()):
            child_ptr = pointer + "/" + pointer_escape(key)
            node.children[key] = merge_into(
                node.children.get(key), value[key], source, child_ptr, warnings, run_id
            )
        return node
    new_type = json_type(value)
    if new_type != node.type_name():
        if run_id is None:
            warnings.append("CONFLICT %s %s -> %s" % (pointer, node.source, source))
        else:
            warnings.append(
                (pointer, "CONFLICT %s %s %s -> %s" % (run_id, pointer, node.source, source))
            )
    return Node(value, source)


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------


def is_positive_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def validate(doc, interpolated=frozenset()):
    if isinstance(doc, dict):
        name = doc.get("experiment_name")
        if "/experiment_name" in interpolated and isinstance(name, str) and name.strip() == "":
            raise SynthError("MISSING_KEY", "experiment_name is empty after interpolation", "/experiment_name")
        res = doc.get("resources")
        if (
            "/resources/profile" in interpolated
            and isinstance(res, dict)
            and isinstance(res.get("profile"), str)
            and res["profile"].strip() == ""
        ):
            raise SynthError("MISSING_KEY", "resources.profile is empty after interpolation", "/resources/profile")
    if not isinstance(doc, dict):
        raise SynthError(
            "INVALID_STRUCTURE", "merged document must be an object, got %s" % json_type(doc), ""
        )

    if "experiment_name" not in doc:
        raise SynthError("MISSING_KEY", "experiment_name is required", "/experiment_name")
    if "training" not in doc:
        raise SynthError("MISSING_KEY", "training is required", "/training")
    if "resources" not in doc:
        raise SynthError("MISSING_KEY", "resources is required", "/resources")

    name = doc["experiment_name"]
    if not isinstance(name, str):
        raise SynthError("INVALID_VALUE", "experiment_name must be a string", "/experiment_name")
    if name.strip() == "" or not any(not ch.isspace() and ch.isprintable() for ch in name):
        raise SynthError("INVALID_VALUE", "experiment_name must contain non-whitespace characters", "/experiment_name")

    if not isinstance(doc["training"], dict):
        raise SynthError("INVALID_VALUE", "training must be an object", "/training")

    resources = doc["resources"]
    if not isinstance(resources, dict):
        raise SynthError("INVALID_VALUE", "resources must be an object", "/resources")

    if "accelerators" not in resources and "profile" not in resources:
        raise SynthError(
            "MISSING_KEY", "resources must include either accelerators or profile", "/resources"
        )

    if "profile" in resources and not isinstance(resources["profile"], str):
        raise SynthError("INVALID_VALUE", "resources.profile must be a string", "/resources/profile")

    if "accelerators" in resources:
        accels = resources["accelerators"]
        if not isinstance(accels, list):
            raise SynthError("INVALID_VALUE", "resources.accelerators must be an array", "/resources/accelerators")
        for idx, item in enumerate(accels):
            if not isinstance(item, dict):
                raise SynthError(
                    "INVALID_VALUE", "resources.accelerators[%d] must be an object" % idx,
                    "/resources/accelerators/%d" % idx,
                )
            if "type" not in item or not isinstance(item["type"], str):
                raise SynthError(
                    "INVALID_VALUE", "resources.accelerators[%d].type must be a string" % idx,
                    "/resources/accelerators/%d/type" % idx,
                )
            if "count" not in item or not is_positive_int(item["count"]):
                raise SynthError(
                    "INVALID_VALUE",
                    "resources.accelerators[%d].count must be a positive integer" % idx,
                    "/resources/accelerators/%d/count" % idx,
                )

    if "world_size" in resources and not is_positive_int(resources["world_size"]):
        raise SynthError("INVALID_VALUE", "resources.world_size must be a positive integer", "/resources/world_size")


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

REQUIRED_SECTIONS = ("experiment_name", "training", "resources")


def run(argv):
    args = parse_args(argv)
    if "manifest" in args:
        return run_manifest(args)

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
    env = load_env(args["env"])

    resolver = FragmentResolver(args["fragments"])
    base = resolver.expand_layer(base)
    defaults = resolver.expand_layer(defaults)
    run_layer = resolver.expand_layer(run_layer)
    flags = resolver.expand_layer(flags)

    layers = [
        ("base.yaml", base),
        ("defaults.yaml", defaults),
        ("run.yaml", run_layer),
        ("flags.json", flags),
    ]

    warnings = list(resolver.warnings)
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

    interpolated = set()
    merged = interpolate(merged, env, "", interpolated)

    validate(merged, interpolated)

    out_dir = args["out"]
    os.makedirs(out_dir, exist_ok=True)
    spec_text = json.dumps(merged, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n"
    warn_text = "".join(w + "\n" for w in warnings)
    with open(os.path.join(out_dir, "final_spec.json"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(spec_text)
    with open(os.path.join(out_dir, "warnings.txt"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(warn_text)
    return 0


# --------------------------------------------------------------------------
# Manifest mode (Part 3)
# --------------------------------------------------------------------------

_RUN_ID_OK = re.compile(r"^[a-zA-Z0-9_-]+$")
MANIFEST_REQUIRED_COLUMNS = ("run_id", "override_path")


def _resolve_manifest_path(manifest_dir, value):
    if os.path.isabs(value):
        return value
    return os.path.join(manifest_dir, value)


def parse_manifest(path):
    """Return list of run dicts; raise SynthError(INVALID_MANIFEST) on failure."""
    if not os.path.isfile(path):
        raise SynthError("MISSING_FILE", "manifest not found: %s" % path, path)
    text = read_text(path, "runs_manifest.csv")
    try:
        rows = list(csv.reader(io.StringIO(text, newline=""), strict=True))
    except csv.Error as exc:
        raise SynthError("INVALID_MANIFEST", "manifest is not valid CSV: %s" % exc, path)

    def skip(row):
        if not row or all(cell.strip() == "" for cell in row):
            return True
        return row[0].lstrip().startswith("#")

    rows = [r for r in rows if not skip(r)]
    if not rows:
        raise SynthError("INVALID_MANIFEST", "manifest header row is missing", path)
    header = [h.strip() for h in rows[0]]
    if header and header[0].startswith("\ufeff"):
        header[0] = header[0][1:]
    missing = [c for c in MANIFEST_REQUIRED_COLUMNS if c not in header]
    if missing:
        raise SynthError(
            "INVALID_MANIFEST", "manifest header missing column(s): %s" % ", ".join(missing), path
        )
    if len(set(header)) != len(header):
        raise SynthError("INVALID_MANIFEST", "manifest header has duplicate columns", path)
    idx = {name: i for i, name in enumerate(header)}

    def cell(row, name):
        i = idx.get(name)
        if i is None or i >= len(row):
            return None
        return row[i]

    manifest_dir = os.path.dirname(os.path.abspath(path))
    runs = []
    seen = set()
    for lineno, row in enumerate(rows[1:], start=2):
        run_id = (cell(row, "run_id") or "").strip()
        if run_id == "":
            raise SynthError("INVALID_MANIFEST", "row %d: run_id is empty" % lineno, path)
        if not _RUN_ID_OK.match(run_id):
            raise SynthError(
                "INVALID_MANIFEST", "row %d: run_id %r contains invalid characters" % (lineno, run_id),
                path,
            )
        if run_id in seen:
            raise SynthError("INVALID_MANIFEST", "duplicate run_id: %s" % run_id, path)
        seen.add(run_id)
        override = (cell(row, "override_path") or "").strip()
        if override == "":
            raise SynthError(
                "INVALID_MANIFEST", "row %d: override_path is empty for run %s" % (lineno, run_id),
                path,
            )
        flags = (cell(row, "flags_path") or "").strip()
        notes = cell(row, "notes")
        if notes is not None and notes == "":
            notes = None
        runs.append(
            {
                "run_id": run_id,
                "override_raw": override,
                "override_path": _resolve_manifest_path(manifest_dir, override),
                "flags_raw": flags or None,
                "flags_path": _resolve_manifest_path(manifest_dir, flags) if flags else None,
                "notes": notes,
            }
        )
    return runs


def _require_file(path, label):
    if not os.path.isfile(path):
        raise SynthError("MISSING_FILE", "%s not found" % label, label)


def _with_path(exc, default_path):
    if exc.path is None:
        exc.path = default_path
    return exc


def build_run(args, entry):
    """Synthesize one run. Returns (spec_dict, warnings_list). Raises SynthError."""
    run_id = entry["run_id"]
    base_path = args["base"]
    defaults_path = os.path.join(args["overrides"], "defaults.yaml")
    base_label = os.path.basename(base_path) or "base.yaml"
    defaults_label = "defaults.yaml"
    override_label = entry["override_raw"]
    flags_label = entry["flags_raw"]
    global_flags_path = args.get("flags")
    global_label = os.path.basename(global_flags_path) if global_flags_path else "flags.json"

    _require_file(base_path, base_path)
    _require_file(defaults_path, defaults_path)
    _require_file(entry["override_path"], override_label)
    if entry["flags_path"] is not None:
        _require_file(entry["flags_path"], flags_label)
    if not os.path.isfile(args["env"]):
        raise SynthError("MISSING_FILE", "%s not found" % args["env"], args["env"])

    def guarded(label, fn):
        try:
            return fn()
        except SynthError as exc:
            raise _with_path(exc, label)

    base = guarded(base_label, lambda: load_yaml(base_path, base_label))
    defaults = guarded(defaults_label, lambda: load_yaml(defaults_path, defaults_label))
    override = guarded(override_label, lambda: load_yaml(entry["override_path"], override_label))
    run_flags = None
    if entry["flags_path"] is not None:
        run_flags = guarded(flags_label, lambda: load_flags(entry["flags_path"], flags_label))
    global_flags = None
    if global_flags_path and os.path.isfile(global_flags_path) and os.access(global_flags_path, os.R_OK):
        global_flags = guarded(global_label, lambda: load_flags(global_flags_path, global_label))
    env = guarded(args["env"], lambda: load_env(args["env"]))

    hardware = None
    hw_path = args.get("hardware")
    if hw_path is not None:
        hardware = guarded(hw_path, lambda: load_hardware(hw_path))
    schema = None
    schema_path = args.get("schema")
    if schema_path is not None:
        schema = guarded(schema_path, lambda: load_schema(schema_path))

    resolver = guarded(args["fragments"], lambda: FragmentResolver(args["fragments"], run_id))
    expanded = {}
    for label, data in (
        (base_label, base),
        (defaults_label, defaults),
        (override_label, override),
        (flags_label, run_flags),
        (global_label, global_flags),
    ):
        expanded[label] = guarded(label, lambda d=data: resolver.expand_layer(d))

    def merge_layers(layers, conflicts):
        root = None
        for source, data in layers:
            if data is None:
                continue
            root = merge_into(root, data, source, "", conflicts, run_id)
        merged = root.to_plain() if root is not None else None
        if isinstance(merged, dict) and isinstance(defaults, dict):
            for key in REQUIRED_SECTIONS:
                if key not in merged and key in defaults:
                    merged[key] = defaults[key]
        return merged

    lower = [(base_label, expanded[base_label]), (defaults_label, expanded[defaults_label])]
    upper = [
        (override_label, expanded[override_label]),
        (flags_label, expanded[flags_label]),
        (global_label, expanded[global_label]),
    ]

    profile_name = None
    profile = None
    hw_label = os.path.basename(hw_path) if hw_path else "hardware.yaml"
    hw_layers = []
    if hardware is not None:
        # Resolve the profile from the config without hardware defaults.
        prelim = merge_layers(lower + upper, [])
        raw_profile = None
        if isinstance(prelim, dict) and isinstance(prelim.get("resources"), dict):
            raw_profile = prelim["resources"].get("profile")
        if raw_profile is not None:
            if not isinstance(raw_profile, str):
                raise SynthError(
                    "INVALID_VALUE", "resources.profile must be a string", "/resources/profile"
                )
            profile_name = interpolate(raw_profile, env, "/resources/profile", set())
            if profile_name.strip() == "" and _ENV_TOKEN.search(raw_profile):
                raise SynthError(
                    "MISSING_KEY", "resources.profile is empty after interpolation",
                    "/resources/profile",
                )
        else:
            profile_name = hardware["default_profile"]
            if profile_name is None:
                raise SynthError(
                    "UNKNOWN_PROFILE",
                    "resources.profile is not set and hardware has no default_profile",
                    "/resources/profile",
                )
        profile = hardware["profiles"].get(profile_name)
        if profile is None:
            raise SynthError(
                "UNKNOWN_PROFILE", "unknown hardware profile: %s" % profile_name,
                "/resources/profile",
            )
        hw_defaults = profile.get("defaults")
        if hw_defaults is not None:
            hw_defaults = guarded(hw_label, lambda: resolver.expand_layer(hw_defaults))
            hw_layers.append((hw_label, hw_defaults))

    conflicts = []
    merged = merge_layers(lower + hw_layers + upper, conflicts)

    interpolated = set()
    conflicts.sort(key=lambda item: item[0])  # stable: keeps layer order per pointer
    conflict_lines = [line for _, line in conflicts]
    frag_warnings = list(resolver.warnings)

    merged = interpolate(merged, env, "", interpolated)
    validate(merged, interpolated)

    violations = []
    if profile is not None:
        violations.extend(check_hardware(merged, profile_name, profile))
    if schema is not None:
        violations.extend(check_schema(merged, schema))
    if violations:
        raise RunViolations(violations, frag_warnings, conflict_lines)

    return merged, frag_warnings, conflict_lines


class RunViolations(Exception):
    """Blocking post-merge violations; carries the run's non-blocking warnings."""

    def __init__(self, violations, frag_warnings, conflict_lines):
        super().__init__("run violations")
        self.violations = violations
        self.frag_warnings = frag_warnings
        self.conflict_lines = conflict_lines


# --------------------------------------------------------------------------
# Hardware profiles & schema (Part 4)
# --------------------------------------------------------------------------


def load_hardware(path):
    label = os.path.basename(path) or "hardware.yaml"
    if not os.path.isfile(path):
        raise SynthError("MISSING_FILE", "%s not found" % path, path)
    data = load_yaml(path, label)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise SynthError("PARSE_ERROR", "%s must be a mapping" % label, label)
    default_profile = data.get("default_profile")
    if isinstance(data.get("profiles"), dict):
        entries = data["profiles"]
    else:
        entries = {k: v for k, v in data.items() if k != "default_profile"}
    if default_profile is not None and not isinstance(default_profile, str):
        raise SynthError("PARSE_ERROR", "%s: default_profile must be a string" % label, label)
    profiles = {}
    for name, entry in entries.items():
        where = "%s: profile %s" % (label, name)
        if not isinstance(entry, dict):
            raise SynthError("PARSE_ERROR", "%s must be a mapping" % where, label)
        accels = entry.get("accelerators", [])
        if not isinstance(accels, list):
            raise SynthError("PARSE_ERROR", "%s: accelerators must be a list" % where, label)
        for item in accels:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("type"), str)
                or not (isinstance(item.get("count"), int) and not isinstance(item.get("count"), bool))
            ):
                raise SynthError(
                    "PARSE_ERROR", "%s: accelerators entries need type (str) and count (int)" % where,
                    label,
                )
        if "max_world_size" in entry and not is_positive_int(entry["max_world_size"]):
            raise SynthError("PARSE_ERROR", "%s: max_world_size must be a positive int" % where, label)
        if entry.get("defaults") is not None and not isinstance(entry["defaults"], dict):
            raise SynthError("PARSE_ERROR", "%s: defaults must be a mapping" % where, label)
        cons = entry.get("constraints")
        if cons is not None and not isinstance(cons, (dict, list)):
            raise SynthError("PARSE_ERROR", "%s: constraints must be a mapping" % where, label)
        profiles[name] = entry
    return {"profiles": profiles, "default_profile": default_profile}


def load_schema(path):
    label = os.path.basename(path) or "schema.json"
    if not os.path.isfile(path):
        raise SynthError("MISSING_FILE", "%s not found" % path, path)
    text = read_text(path, label)
    try:
        data = json.loads(text, parse_constant=_reject_constant)
    except ValueError as exc:
        raise SynthError("PARSE_ERROR", "%s: %s" % (label, exc), label)
    if not isinstance(data, (dict, bool)):
        raise SynthError("PARSE_ERROR", "%s: schema must be an object" % label, label)
    import jsonschema

    try:
        jsonschema.Draft7Validator.check_schema(data)
    except jsonschema.exceptions.SchemaError as exc:
        raise SynthError("PARSE_ERROR", "%s: invalid JSON Schema: %s" % (label, exc.message), label)
    return data


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _lookup_field(doc, field):
    """Find a constraint field: dotted path, else resources.<f>, training.<f>, top-level."""
    candidates = []
    if "." in field:
        candidates.append(field.split("."))
    else:
        candidates += [["resources", field], ["training", field], [field]]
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
            return "/" + "/".join(pointer_escape(p) for p in parts), cur
    return None, None


def _violation(code, message, path):
    return {"code": code, "message": message, "path": path}


def _constraint_items(cons):
    if isinstance(cons, dict):
        return sorted(cons.items())
    items = []
    for c in cons or []:
        if isinstance(c, dict):
            if "rule" in c and "value" in c:
                items.append((c["rule"], c["value"]))
            else:
                items.extend(sorted(c.items()))
    return items


def check_hardware(doc, profile_name, profile):
    out = []
    resources = doc.get("resources") if isinstance(doc, dict) else None
    resources = resources if isinstance(resources, dict) else {}
    ws = resources.get("world_size")
    max_ws = profile.get("max_world_size")
    if max_ws is not None and _is_number(ws) and ws > max_ws:
        out.append(_violation(
            "HARDWARE_CONSTRAINT",
            "resources.world_size %s exceeds max_world_size %s of profile %s" % (ws, max_ws, profile_name),
            "/resources/world_size",
        ))

    # Requested accelerators must be available in the profile.
    prof_accels = {}
    for item in profile.get("accelerators") or []:
        prof_accels[item["type"]] = prof_accels.get(item["type"], 0) + item["count"]
    accels = resources.get("accelerators")
    if isinstance(accels, list) and profile.get("accelerators") is not None:
        for idx, item in enumerate(accels):
            if not isinstance(item, dict):
                continue
            t, c = item.get("type"), item.get("count")
            if t not in prof_accels:
                out.append(_violation(
                    "HARDWARE_CONSTRAINT",
                    "accelerator type %s is not provided by profile %s" % (t, profile_name),
                    "/resources/accelerators/%d/type" % idx,
                ))
            elif _is_number(c) and c > prof_accels[t]:
                out.append(_violation(
                    "HARDWARE_CONSTRAINT",
                    "accelerator %s count %s exceeds %s available in profile %s"
                    % (t, c, prof_accels[t], profile_name),
                    "/resources/accelerators/%d/count" % idx,
                ))

    for rule, limit in _constraint_items(profile.get("constraints")):
        if not isinstance(rule, str) or not _is_number(limit):
            continue
        if rule.endswith("_multiple_of"):
            field, kind = rule[: -len("_multiple_of")], "multiple_of"
        elif rule.startswith("max_"):
            field, kind = rule[4:], "max"
        elif rule.startswith("min_"):
            field, kind = rule[4:], "min"
        else:
            continue
        ptr, value = _lookup_field(doc, field)
        if ptr is None or not _is_number(value):
            continue
        bad = False
        if kind == "multiple_of":
            bad = limit != 0 and (value % limit) != 0
            desc = "must be a multiple of %s" % limit
        elif kind == "max":
            bad = value > limit
            desc = "must be <= %s" % limit
        else:
            bad = value < limit
            desc = "must be >= %s" % limit
        if bad:
            out.append(_violation(
                "HARDWARE_CONSTRAINT",
                "%s %s %s (profile %s, constraint %s)" % (field, value, desc, profile_name, rule),
                ptr,
            ))
    return out


def check_schema(doc, schema):
    import jsonschema

    validator = jsonschema.Draft7Validator(schema)
    errors = []
    for err in validator.iter_errors(doc):
        ptr = "".join("/" + pointer_escape(str(p)) for p in err.absolute_path)
        errors.append(_violation("SCHEMA_ERROR", err.message, ptr))
    errors.sort(key=lambda v: (v["path"], v["message"]))
    return errors


def _write_text(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def _dump(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def run_manifest(args):
    out_dir = args["out"]
    os.makedirs(out_dir, exist_ok=True)
    spec_dir = os.path.join(out_dir, "out")

    try:
        runs = parse_manifest(args["manifest"])
    except SynthError as exc:
        violation = {
            "run_id": None,
            "code": exc.code,
            "message": exc.message,
            "path": exc.path if exc.path is not None else args["manifest"],
        }
        _write_text(
            os.path.join(out_dir, "violations.ndjson"),
            json.dumps(violation, ensure_ascii=False, separators=(",", ":")) + "\n",
        )
        _write_text(os.path.join(out_dir, "warnings.txt"), "")
        summary = {"total_runs": 0, "succeeded": 0, "failed": 0, "runs": []}
        _write_text(os.path.join(out_dir, "summary.json"), _dump(summary) + "\n")
        raise

    os.makedirs(spec_dir, exist_ok=True)
    summary_runs = []
    all_warnings = []
    violations = []
    succeeded = 0
    for entry in runs:
        run_id = entry["run_id"]
        spec_path = os.path.join(spec_dir, run_id + ".json")
        try:
            merged, frag_warnings, conflict_lines = build_run(args, entry)
        except RunViolations as rv:
            for v in rv.violations:
                violations.append(
                    {"run_id": run_id, "code": v["code"], "message": v["message"], "path": v["path"]}
                )
            if os.path.isfile(spec_path):
                os.remove(spec_path)
            run_warnings = rv.frag_warnings + rv.conflict_lines
            all_warnings.extend(run_warnings)
            summary_runs.append(
                {"run_id": run_id, "status": "error", "warnings": len(run_warnings),
                 "conflicts": len(rv.conflict_lines), "notes": entry["notes"]}
            )
            continue
        except SynthError as exc:
            violations.append(
                {
                    "run_id": run_id,
                    "code": exc.code,
                    "message": exc.message,
                    "path": exc.path if exc.path is not None else "",
                }
            )
            if os.path.isfile(spec_path):
                os.remove(spec_path)
            summary_runs.append(
                {"run_id": run_id, "status": "error", "warnings": 0, "conflicts": 0,
                 "notes": entry["notes"]}
            )
            continue
        except RecursionError:
            violations.append(
                {"run_id": run_id, "code": "PARSE_ERROR", "message": "input nesting too deep",
                 "path": entry["override_raw"]}
            )
            summary_runs.append(
                {"run_id": run_id, "status": "error", "warnings": 0, "conflicts": 0,
                 "notes": entry["notes"]}
            )
            continue
        _write_text(spec_path, _dump(merged) + "\n")
        succeeded += 1
        run_warnings = frag_warnings + conflict_lines
        all_warnings.extend(run_warnings)
        summary_runs.append(
            {
                "run_id": run_id,
                "status": "ok",
                "warnings": len(run_warnings),
                "conflicts": len(conflict_lines),
                "notes": entry["notes"],
            }
        )

    summary = {
        "total_runs": len(runs),
        "succeeded": succeeded,
        "failed": len(runs) - succeeded,
        "runs": summary_runs,
    }
    _write_text(
        os.path.join(out_dir, "summary.json"),
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
    )
    _write_text(os.path.join(out_dir, "warnings.txt"), "".join(w + "\n" for w in all_warnings))
    _write_text(
        os.path.join(out_dir, "violations.ndjson"), "".join(json.dumps(v, ensure_ascii=False, separators=(",", ":")) + "\n" for v in violations)
    )
    if succeeded == 0:
        raise SynthError("RUN_FAILURE", "all %d run(s) failed" % len(runs))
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
