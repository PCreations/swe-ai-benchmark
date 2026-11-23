#!/usr/bin/env python3
"""synth_configs: merge layered YAML/JSON inputs into a canonical experiment spec."""

import csv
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

KNOWN_FLAGS = ("base", "overrides", "fragments", "flags", "env", "out", "manifest")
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

        return _ENV_TOKEN_RE.sub(sub, value)
    return value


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

    merged, conflicts = merge_layers(
        [
            (SOURCE_BASE, base),
            (SOURCE_DEFAULTS, defaults),
            (SOURCE_RUN, run_layer),
            (SOURCE_FLAGS, flags),
        ]
    )
    merged = inject_defaults(merged, defaults)
    warnings = [
        f"FRAGMENT_DEPRECATED {name} {reason}".rstrip()
        for name, reason in resolver.deprecations()
    ] + [f"CONFLICT {p} {lo} -> {w}" for p, lo, w in conflicts]
    merged = interpolate(merged, env)

    validate(merged)
    spec_text = canonical_json(merged)
    warnings_text = "".join(line + "\n" for line in warnings)

    out_dir = args["out"]
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "final_spec.json"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(spec_text)
    with open(os.path.join(out_dir, "warnings.txt"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(warnings_text)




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


def synthesize_run(args, entry, manifest_dir):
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

    merged, conflicts = merge_layers(expanded)
    merged = inject_defaults(merged, expanded[1][1])
    merged = with_path(lambda: interpolate(merged, env), override_label)
    with_path(lambda: validate(merged), override_label)
    spec_text = with_path(lambda: canonical_json(merged), override_label)

    run_id = entry["run_id"]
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
    lines = [line for _key, line in keyed]
    return spec_text, lines, len(conflicts)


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

    os.makedirs(os.path.join(out_dir, "out"), exist_ok=True)
    summary_runs = []
    all_warnings = []
    violations = []
    succeeded = 0
    for entry in runs:
        run_id = entry["run_id"]
        try:
            spec_text, warnings, conflicts = synthesize_run(args, entry, manifest_dir)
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
        violations.append(_violation(None, "RUN_FAILURE", message, manifest_path))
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
