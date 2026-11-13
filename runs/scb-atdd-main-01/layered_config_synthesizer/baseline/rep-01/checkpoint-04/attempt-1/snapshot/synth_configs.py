#!/usr/bin/env python3
"""synth_configs: merge layered YAML/JSON inputs into a canonical experiment spec."""
import copy
import json
import math
import os
import re
import sys

import yaml


class SynthError(Exception):
    def __init__(self, code, message, path=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.path = path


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
    """Parse KEY=VALUE lines; blank lines and # comments are ignored."""
    env = {}
    if not path or not os.path.isfile(path):
        raise SynthError("MISSING_FILE", "env file not found: %s" % path)
    text = _read_text(path, "env.list")
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        if key:
            env[key] = value
    return env


# ---------------------------------------------------------------------------
# Fragments
# ---------------------------------------------------------------------------

FRAGMENT_RX = re.compile(r"^\{\{fragment:([a-z0-9_]+)\}\}$")
FRAGMENT_LIKE_RX = re.compile(r"\{\{\s*fragment\s*:")


def _object_required(path):
    if path in ((), ("training",), ("resources",)):
        return True
    return (len(path) == 3 and path[0] == "resources" and path[1] == "accelerators"
            and isinstance(path[2], int))


class FragmentResolver:
    def __init__(self, fragments_dir, run_id=None):
        self.dir = fragments_dir
        self.run_id = run_id
        self.cache = {}
        self.warned = set()
        self.warnings = []
        self.meta = {}
        if fragments_dir:
            meta_path = os.path.join(fragments_dir, "meta.yaml")
            if os.path.isfile(meta_path):
                meta = load_yaml(meta_path, "fragments/meta.yaml")
                if isinstance(meta, dict):
                    self.meta = meta

    def _deprecation(self, name, content):
        entry = self.meta.get(name)
        if isinstance(entry, dict) and entry.get("deprecated_reason") is not None:
            return entry["deprecated_reason"]
        if isinstance(content, dict) and isinstance(content.get("_meta"), dict):
            reason = content["_meta"].get("deprecated_reason")
            if reason is not None:
                return reason
        return None

    def _load(self, name, stack):
        if name in stack:
            cycle = stack[stack.index(name):] + [name]
            raise SynthError("FRAGMENT_CYCLE",
                             "fragment cycle detected: %s" % " -> ".join(cycle))
        if name in self.cache:
            return self.cache[name]
        path = os.path.join(self.dir, name + ".yaml") if self.dir else None
        if not path or not os.path.isfile(path):
            raise SynthError("UNKNOWN_FRAGMENT", "fragment %s not found" % name,
                             "fragments/%s.yaml" % name)
        content = load_yaml(path, "fragments/%s.yaml" % name)
        reason = self._deprecation(name, content)
        if reason is not None and name not in self.warned:
            self.warned.add(name)
            if self.run_id is not None:
                self.warnings.append("FRAGMENT_DEPRECATED %s %s %s" % (self.run_id, name, reason))
            else:
                self.warnings.append("FRAGMENT_DEPRECATED %s %s" % (name, reason))
        if isinstance(content, dict) and "_meta" in content:
            content = {k: v for k, v in content.items() if k != "_meta"}
        resolved = self._expand(content, stack + [name], (), [])
        self.cache[name] = resolved
        return resolved

    def _expand(self, value, stack, path, inserted):
        if isinstance(value, dict):
            return {k: self._expand(v, stack, path + (k,), inserted) for k, v in value.items()}
        if isinstance(value, list):
            return [self._expand(v, stack, path + (i,), inserted) for i, v in enumerate(value)]
        if isinstance(value, str) and FRAGMENT_LIKE_RX.search(value):
            m = FRAGMENT_RX.match(value.strip())
            if not m:
                raise SynthError("INVALID_TEMPLATE", "invalid fragment placeholder %r" % value)
            content = copy.deepcopy(self._load(m.group(1), stack))
            inserted.append((path, m.group(1)))
            return content
        return value

    def expand_layer(self, layer, label):
        inserted = []
        result = self._expand(layer, [], (), inserted)
        # Fragment-inserted values must be compatible with their position.
        for path, name in inserted:
            node = result
            for p in path:
                node = node[p]
            if _object_required(path) and not isinstance(node, dict):
                raise SynthError("INVALID_TEMPLATE",
                                 "fragment %s inlined at %s in %s evaluates to %s, object required"
                                 % (name, pointer(path) or "/", label, json_type(node)))
        return result


# ---------------------------------------------------------------------------
# Environment interpolation
# ---------------------------------------------------------------------------

ENV_RX = re.compile(r"\$\{([^}]*)\}")


def interpolate(value, env, path, touched):
    if isinstance(value, dict):
        return {k: interpolate(v, env, path + (k,), touched) for k, v in value.items()}
    if isinstance(value, list):
        return [interpolate(v, env, path + (i,), touched) for i, v in enumerate(value)]
    if isinstance(value, str) and ENV_RX.search(value):
        def repl(m):
            name = m.group(1)
            if name not in env:
                raise SynthError("UNKNOWN_ENV_VAR", "%s is not defined" % name,
                                 pointer(path) or "/")
            return env[name]
        touched.add(path)
        return ENV_RX.sub(repl, value)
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
    return "object"


def pointer(path):
    return "".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in path)


class Merger:
    def __init__(self, run_id=None):
        self.run_id = run_id
        self.doc = None
        self.has_doc = False
        self.origin = {}  # path tuple -> source name
        self.warnings = []
        self.conflicts = []  # (pointer, warning)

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
            if self.run_id is not None:
                self.warnings.append("CONFLICT %s %s %s -> %s"
                                     % (self.run_id, pointer(path), loser, source))
            else:
                self.warnings.append("CONFLICT %s %s -> %s" % (pointer(path), loser, source))
            self.conflicts.append((pointer(path), self.warnings[-1]))
        self._set_origin(path, source)
        return high


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

REQUIRED_SECTIONS = ("experiment_name", "training", "resources")


def is_pos_int(v):
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


def validate(doc, touched=frozenset()):
    def _empty_interp(path, v):
        return path in touched and isinstance(v, str) and v.strip() == ""

    if isinstance(doc, dict):
        if _empty_interp(("experiment_name",), doc.get("experiment_name")):
            raise SynthError("MISSING_KEY", "experiment_name is empty after interpolation")
        res = doc.get("resources")
        if isinstance(res, dict):
            if _empty_interp(("resources", "profile"), res.get("profile")):
                raise SynthError("MISSING_KEY", "resources.profile is empty after interpolation")
            accs = res.get("accelerators")
            if isinstance(accs, list):
                for i, acc in enumerate(accs):
                    if isinstance(acc, dict) and _empty_interp(
                            ("resources", "accelerators", i, "type"), acc.get("type")):
                        raise SynthError(
                            "MISSING_KEY",
                            "resources.accelerators[%d].type is empty after interpolation" % i)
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
# Hardware profiles & schema
# ---------------------------------------------------------------------------

def load_hardware(path):
    if not path or not os.path.isfile(path):
        raise SynthError("MISSING_FILE", "hardware file not found: %s" % path, path)
    data = load_yaml(path, "hardware.yaml")
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise SynthError("PARSE_ERROR", "hardware.yaml must be a mapping", path)
    default_profile = data.get("default_profile")
    if isinstance(data.get("profiles"), dict):
        profiles = data["profiles"]
    else:
        profiles = {k: v for k, v in data.items()
                    if k != "default_profile" and isinstance(v, dict)}
    if default_profile is not None and not isinstance(default_profile, str):
        raise SynthError("PARSE_ERROR", "hardware.yaml default_profile must be a string", path)
    return {"profiles": profiles, "default_profile": default_profile}


def load_schema(path):
    if not path or not os.path.isfile(path):
        raise SynthError("MISSING_FILE", "schema file not found: %s" % path, path)
    data, present = load_json(path, "schema.json")
    if not present:
        data = {}
    if not isinstance(data, (dict, bool)):
        raise SynthError("PARSE_ERROR", "schema.json must be a JSON object", path)
    import jsonschema
    try:
        jsonschema.Draft7Validator.check_schema(data)
    except jsonschema.exceptions.SchemaError as exc:
        raise SynthError("PARSE_ERROR", "schema.json is not a valid Draft 7 schema: %s"
                         % exc.message, path)
    return data


def schema_errors(schema, doc):
    import jsonschema
    validator = jsonschema.Draft7Validator(schema)
    errors = []
    for err in validator.iter_errors(doc):
        path = pointer(list(err.absolute_path)) or "/"
        errors.append((path, err.message))
    errors.sort(key=lambda e: (e[0], e[1]))
    return errors


def _get_path(doc, dotted):
    node = doc
    for part in dotted.split("."):
        if isinstance(node, dict) and part in node:
            node = node[part]
        else:
            return False, None
    return True, node


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _field_lookup(doc, field):
    """Locate a constraint field: dotted path, else under resources."""
    if "." in field:
        found, val = _get_path(doc, field)
        return found, val, "/" + field.replace(".", "/")
    res = doc.get("resources") if isinstance(doc, dict) else None
    if isinstance(res, dict) and field in res:
        return True, res[field], "/resources/" + field
    if isinstance(doc, dict) and field in doc:
        return True, doc[field], "/" + field
    return False, None, "/resources/" + field


def hardware_violations(doc, name, profile):
    out = []
    rules = []
    mws = profile.get("max_world_size")
    if mws is not None:
        rules.append(("max", "world_size", mws))
    constraints = profile.get("constraints")
    if isinstance(constraints, dict):
        for key, value in constraints.items():
            if key.endswith("_multiple_of"):
                rules.append(("multiple_of", key[:-len("_multiple_of")], value))
            elif key.startswith("max_"):
                rules.append(("max", key[4:], value))
            elif key.startswith("min_"):
                rules.append(("min", key[4:], value))
    elif isinstance(constraints, list):
        for item in constraints:
            if isinstance(item, dict):
                for key, value in item.items():
                    if key.endswith("_multiple_of"):
                        rules.append(("multiple_of", key[:-len("_multiple_of")], value))
                    elif key.startswith("max_"):
                        rules.append(("max", key[4:], value))
                    elif key.startswith("min_"):
                        rules.append(("min", key[4:], value))
    seen = set()
    for kind, field, limit in rules:
        if (kind, field) in seen or not _is_num(limit):
            continue
        seen.add((kind, field))
        if field == "accelerators" or field == "accelerator_count":
            res = doc.get("resources") if isinstance(doc, dict) else None
            accs = res.get("accelerators") if isinstance(res, dict) else None
            if not isinstance(accs, list):
                continue
            value = sum(a.get("count", 0) for a in accs
                        if isinstance(a, dict) and _is_num(a.get("count")))
            found, ptr = True, "/resources/accelerators"
        else:
            found, value, ptr = _field_lookup(doc, field)
        if not found or not _is_num(value):
            continue
        bad = None
        if kind == "max" and value > limit:
            bad = "%s %s exceeds max_%s %s for profile %s" % (field, value, field, limit, name)
        elif kind == "min" and value < limit:
            bad = "%s %s is below min_%s %s for profile %s" % (field, value, field, limit, name)
        elif kind == "multiple_of" and limit != 0 and value % limit != 0:
            bad = "%s %s is not a multiple of %s for profile %s" % (field, value, limit, name)
        if bad:
            out.append({"code": "HARDWARE_CONSTRAINT", "message": bad, "path": ptr})
    return out


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

FLAGS = ("--base", "--overrides", "--fragments", "--flags", "--env", "--out", "--manifest",
         "--schema", "--hardware")
OPTIONAL_FLAGS = ("--fragments", "--manifest", "--schema", "--hardware")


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
        if name not in values and name not in OPTIONAL_FLAGS:
            raise SynthError("INVALID_INPUT", "missing required flag %s" % name)
    return values


def _fill_missing(target, defaults):
    """Recursively add keys from defaults that are absent in target."""
    for key, value in defaults.items():
        if key not in target:
            target[key] = copy.deepcopy(value)
        elif isinstance(target[key], dict) and isinstance(value, dict):
            _fill_missing(target[key], value)


# ---------------------------------------------------------------------------
# Manifest mode
# ---------------------------------------------------------------------------

RUN_ID_RX = re.compile(r"^[A-Za-z0-9_-]+$")
MANIFEST_COLUMNS = ("run_id", "override_path", "flags_path", "notes")
DOTTED_RX = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*|\[\d+\])*)\b")


def _message_pointer(message):
    m = DOTTED_RX.match(message or "")
    if not m:
        return "/"
    parts = re.findall(r"[A-Za-z_][A-Za-z0-9_]*|\d+", m.group(1))
    return pointer(parts) or "/"


def _resolve(manifest_dir, p):
    return p if os.path.isabs(p) else os.path.join(manifest_dir, p)


def parse_manifest(path):
    import csv
    import io
    if not os.path.isfile(path):
        raise SynthError("INVALID_MANIFEST", "manifest file not found: %s" % path, path)
    try:
        text = _read_text(path, "runs_manifest.csv")
    except SynthError as exc:
        raise SynthError("INVALID_MANIFEST", exc.message, path)
    try:
        rows = list(csv.reader(io.StringIO(text, newline=""), strict=True))
    except csv.Error as exc:
        raise SynthError("INVALID_MANIFEST", "manifest could not be parsed: %s" % exc, path)
    rows = [r for r in rows
            if any(c.strip() for c in r) and not (r and r[0].lstrip().startswith("#"))]
    if not rows:
        raise SynthError("INVALID_MANIFEST", "manifest header row is missing", path)
    header = [h.strip() for h in rows[0]]
    for col in ("run_id", "override_path"):
        if col not in header:
            raise SynthError("INVALID_MANIFEST", "manifest header missing column %s" % col, path)
    if len(set(header)) != len(header):
        raise SynthError("INVALID_MANIFEST", "manifest header has duplicate columns", path)
    idx = {name: header.index(name) for name in MANIFEST_COLUMNS if name in header}
    entries = []
    seen = set()
    for lineno, row in enumerate(rows[1:], start=2):
        if len(row) > len(header):
            raise SynthError("INVALID_MANIFEST",
                             "manifest row %d has more fields than the header" % lineno, path)

        def get(col):
            i = idx.get(col)
            if i is None or i >= len(row):
                return None
            return row[i]

        run_id = (get("run_id") or "").strip()
        if not run_id:
            raise SynthError("INVALID_MANIFEST", "manifest row %d has empty run_id" % lineno, path)
        if not RUN_ID_RX.match(run_id):
            raise SynthError("INVALID_MANIFEST",
                             "run_id %r contains invalid characters" % run_id, path)
        if run_id in seen:
            raise SynthError("INVALID_MANIFEST", "duplicate run_id %s" % run_id, path)
        seen.add(run_id)
        override = (get("override_path") or "").strip()
        if not override:
            raise SynthError("INVALID_MANIFEST",
                             "run %s has empty override_path" % run_id, path)
        flags = (get("flags_path") or "").strip() or None
        notes = get("notes")
        if notes == "":
            notes = None
        entries.append({"run_id": run_id, "override_path": override,
                        "flags_path": flags, "notes": notes})
    if not entries:
        raise SynthError("INVALID_MANIFEST", "manifest contains no runs", path)
    return entries


class _Cache:
    """Load shared inputs once; replay errors for each run."""

    def __init__(self):
        self.store = {}

    def get(self, key, fn):
        if key not in self.store:
            try:
                self.store[key] = ("ok", fn())
            except SynthError as exc:
                self.store[key] = ("err", exc)
        kind, val = self.store[key]
        if kind == "err":
            raise val
        return copy.deepcopy(val)


def _process_run(entry, ctx, cache):
    run_id = entry["run_id"]
    mdir = ctx["manifest_dir"]
    state = {"file": None}

    def stage(label):
        state["file"] = label

    try:
        stage(ctx["base_path"])
        if not os.path.isfile(ctx["base_path"]):
            raise SynthError("MISSING_FILE", "%s not found" % ctx["base_path"], ctx["base_path"])
        base = cache.get("base", lambda: load_yaml(ctx["base_path"], "base.yaml"))

        stage(ctx["defaults_path"])
        if not os.path.isfile(ctx["defaults_path"]):
            raise SynthError("MISSING_FILE", "%s not found" % ctx["defaults_path"],
                             ctx["defaults_path"])
        defaults = cache.get("defaults", lambda: load_yaml(ctx["defaults_path"], "defaults.yaml"))

        ov_label = entry["override_path"]
        stage(ov_label)
        ov_path = _resolve(mdir, ov_label)
        if not os.path.isfile(ov_path):
            raise SynthError("MISSING_FILE", "%s not found" % ov_label, ov_label)
        run_layer = load_yaml(ov_path, ov_label)

        rf_label = entry["flags_path"]
        run_flags, has_run_flags = None, False
        if rf_label:
            stage(rf_label)
            rf_path = _resolve(mdir, rf_label)
            if not os.path.isfile(rf_path):
                raise SynthError("MISSING_FILE", "%s not found" % rf_label, rf_label)
            run_flags, has_run_flags = load_json(rf_path, rf_label)

        gf_path = ctx["flags_path"]
        gf_label = os.path.basename(gf_path) or gf_path
        global_flags, has_global = None, False
        if gf_path and os.path.isfile(gf_path) and os.access(gf_path, os.R_OK):
            stage(gf_path)
            global_flags, has_global = cache.get("gflags", lambda: load_json(gf_path, gf_label))

        stage(ctx["env_path"])
        env = cache.get("env", lambda: parse_env(ctx["env_path"]))

        fragments_dir = ctx["fragments_dir"]
        if fragments_dir is not None and not os.path.isdir(fragments_dir):
            stage(fragments_dir)
            raise SynthError("MISSING_FILE", "fragments directory not found: %s" % fragments_dir,
                             fragments_dir)
        stage("fragments/meta.yaml")
        resolver = FragmentResolver(fragments_dir, run_id)
        state["resolver"] = resolver
        stage("base.yaml")
        base = resolver.expand_layer(base, "base.yaml")
        stage(ctx["defaults_path"])
        defaults = resolver.expand_layer(defaults, "defaults.yaml")
        stage(ov_label)
        run_layer = resolver.expand_layer(run_layer, ov_label)
        if has_run_flags:
            stage(rf_label)
            run_flags = resolver.expand_layer(run_flags, rf_label)
        if has_global:
            stage(gf_path)
            global_flags = resolver.expand_layer(global_flags, gf_label)

        hardware = schema = None
        if ctx.get("hardware_path") is not None:
            stage(ctx["hardware_path"])
            hardware = cache.get("hardware", lambda: load_hardware(ctx["hardware_path"]))
        if ctx.get("schema_path") is not None:
            stage(ctx["schema_path"])
            schema = cache.get("schema", lambda: load_schema(ctx["schema_path"]))

        stage(None)

        def build(hw_layer):
            m = Merger(run_id)
            m.apply(copy.deepcopy(base), "base.yaml")
            if hw_layer is not None:
                m.apply(copy.deepcopy(hw_layer), "hardware.yaml")
            if run_layer is not None:
                m.apply(copy.deepcopy(run_layer), ov_label)
            if has_run_flags and run_flags is not None:
                m.apply(copy.deepcopy(run_flags), rf_label)
            if has_global and global_flags is not None:
                m.apply(copy.deepcopy(global_flags), gf_label)
            d = m.doc
            if isinstance(d, dict) and isinstance(defaults, dict):
                for key in REQUIRED_SECTIONS:
                    if key not in d and key in defaults:
                        d[key] = copy.deepcopy(defaults[key])
                    elif isinstance(d.get(key), dict) and isinstance(defaults.get(key), dict):
                        _fill_missing(d[key], defaults[key])
            return m, d

        merger, doc = build(None)
        state["merger"] = merger

        profile_name = profile = None
        if hardware is not None:
            res = doc.get("resources") if isinstance(doc, dict) else None
            raw = res.get("profile") if isinstance(res, dict) else None
            if isinstance(raw, str):
                profile_name = interpolate(raw, env, ("resources", "profile"), set())
            elif raw is None:
                profile_name = hardware["default_profile"]
            if not isinstance(profile_name, str) or profile_name not in hardware["profiles"]:
                if profile_name is None:
                    msg = "resources.profile is not set and hardware.yaml has no default_profile"
                elif isinstance(profile_name, str):
                    msg = "profile %s is not defined in hardware.yaml" % profile_name
                else:
                    msg = "resources.profile must be a string"
                raise SynthError("UNKNOWN_PROFILE", msg, "/resources/profile")
            profile = hardware["profiles"][profile_name]
            hw_defaults = profile.get("defaults")
            if hw_defaults is not None:
                stage(ctx["hardware_path"])
                hw_defaults = resolver.expand_layer(copy.deepcopy(hw_defaults), "hardware.yaml")
                stage(None)
                merger, doc = build(hw_defaults)
                state["merger"] = merger

        touched = set()
        doc = interpolate(doc, env, (), touched)
        validate(doc, touched)

        blocking = []
        if profile is not None:
            blocking.extend(hardware_violations(doc, profile_name, profile))
        if schema is not None:
            for ptr, msg in schema_errors(schema, doc):
                blocking.append({"code": "SCHEMA_ERROR", "message": msg, "path": ptr})
    except SynthError as exc:
        path = exc.path
        if path is None:
            if state["file"] is not None:
                path = state["file"]
            else:
                path = _message_pointer(exc.message)
        return _counts(state, resolver_of(state)), [
            {"run_id": run_id, "code": exc.code, "message": exc.message, "path": path}]
    except RecursionError:
        return _counts(state, resolver_of(state)), [
            {"run_id": run_id, "code": "INVALID_STRUCTURE",
             "message": "document nesting too deep", "path": state["file"] or "/"}]

    result = _counts(state, resolver)
    if blocking:
        return result, [dict({"run_id": run_id}, **v) for v in blocking]
    result["doc"] = doc
    return result, None


def resolver_of(state):
    return state.get("resolver")


def _counts(state, resolver):
    merger = state.get("merger")
    if merger is None:
        return {"warnings": [], "conflicts": 0}
    conflicts = sorted(merger.conflicts, key=lambda c: c[0]) if merger else []
    warnings = (list(resolver.warnings) if resolver else []) + [w for _, w in conflicts]
    return {"warnings": warnings, "conflicts": len(conflicts)}


def _write(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def _dump_line(obj):
    return json.dumps(obj, sort_keys=False, ensure_ascii=False, separators=(",", ":"))


def run_manifest(args):
    out_dir = args["--out"]
    try:
        os.makedirs(os.path.join(out_dir, "out"), exist_ok=True)
    except OSError as exc:
        raise SynthError("INVALID_INPUT", "cannot create output directory %s: %s" % (out_dir, exc))

    manifest_path = args["--manifest"]
    try:
        entries = parse_manifest(manifest_path)
    except SynthError as exc:
        violation = {"run_id": None, "code": exc.code, "message": exc.message,
                     "path": exc.path or manifest_path}
        _write(os.path.join(out_dir, "violations.ndjson"), _dump_line(violation) + "\n")
        _write(os.path.join(out_dir, "warnings.txt"), "")
        summary = {"total_runs": 0, "succeeded": 0, "failed": 0, "runs": []}
        _write(os.path.join(out_dir, "summary.json"),
               json.dumps(summary, indent=2, ensure_ascii=False) + "\n")
        raise

    ctx = {
        "manifest_dir": os.path.dirname(os.path.abspath(manifest_path)),
        "base_path": args["--base"],
        "defaults_path": os.path.join(args["--overrides"], "defaults.yaml"),
        "flags_path": args.get("--flags"),
        "env_path": args["--env"],
        "fragments_dir": args.get("--fragments"),
        "hardware_path": args.get("--hardware"),
        "schema_path": args.get("--schema"),
    }
    cache = _Cache()
    runs, warnings_lines, violations = [], [], []
    succeeded = 0
    for entry in entries:
        result, run_violations = _process_run(entry, ctx, cache)
        warnings_lines.extend(result["warnings"])
        if run_violations is None:
            spec = json.dumps(result["doc"], sort_keys=True, separators=(",", ":"),
                              ensure_ascii=False) + "\n"
            _write(os.path.join(out_dir, "out", entry["run_id"] + ".json"), spec)
            succeeded += 1
            runs.append({"run_id": entry["run_id"], "status": "ok",
                         "warnings": len(result["warnings"]),
                         "conflicts": result["conflicts"], "notes": entry["notes"]})
        else:
            stale = os.path.join(out_dir, "out", entry["run_id"] + ".json")
            if os.path.isfile(stale):
                os.remove(stale)
            violations.extend(run_violations)
            runs.append({"run_id": entry["run_id"], "status": "error",
                         "warnings": len(result["warnings"]),
                         "conflicts": result["conflicts"], "notes": entry["notes"]})

    summary = {"total_runs": len(entries), "succeeded": succeeded,
               "failed": len(entries) - succeeded, "runs": runs}
    _write(os.path.join(out_dir, "summary.json"),
           json.dumps(summary, indent=2, ensure_ascii=False) + "\n")
    _write(os.path.join(out_dir, "warnings.txt"), "".join(w + "\n" for w in warnings_lines))
    _write(os.path.join(out_dir, "violations.ndjson"),
           "".join(_dump_line(v) + "\n" for v in violations))
    if succeeded == 0:
        raise SynthError("RUN_FAILURE", "all %d runs failed" % len(entries))


def run(argv):
    args = parse_args(argv)
    if "--manifest" in args:
        return run_manifest(args)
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
    env = parse_env(args["--env"])

    fragments_dir = args.get("--fragments")
    if fragments_dir is not None and not os.path.isdir(fragments_dir):
        raise SynthError("MISSING_FILE", "fragments directory not found: %s" % fragments_dir)
    resolver = FragmentResolver(fragments_dir)
    base = resolver.expand_layer(base, "base.yaml")
    defaults = resolver.expand_layer(defaults, "defaults.yaml")
    if has_run:
        run_layer = resolver.expand_layer(run_layer, "run.yaml")
    if has_flags:
        flags_layer = resolver.expand_layer(flags_layer, "flags.json")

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
            elif isinstance(doc.get(key), dict) and isinstance(defaults.get(key), dict):
                _fill_missing(doc[key], defaults[key])

    touched = set()
    doc = interpolate(doc, env, (), touched)

    validate(doc, touched)

    if not os.path.isdir(out_dir):
        try:
            os.makedirs(out_dir, exist_ok=True)
        except OSError as exc:
            raise SynthError("INVALID_INPUT", "cannot create output directory %s: %s" % (out_dir, exc))

    spec = json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n"
    warnings_text = "".join(w + "\n" for w in resolver.warnings + merger.warnings)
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
