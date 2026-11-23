#!/usr/bin/env python3
"""meshctl - manage mesh resources from YAML specs, printing JSON to stdout."""
import json
import os
import re
import sys

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*[a-z0-9]$")
SEMVER_RE = re.compile(r"^(0|[0-9]+)\.([0-9]+)\.([0-9]+)$")
MEM_RE = re.compile(r"^([0-9]+)(Ki|Mi|Gi|Ti)?$")
CPU_RE = re.compile(r"^([0-9]+)(m)?$")
MEM_MULT = {None: 1, "Ki": 1024, "Mi": 1024 ** 2, "Gi": 1024 ** 3, "Ti": 1024 ** 4}

STATE_ENV = "MESHCTL_STATE_FILE"
DEFAULT_STATE = ".meshctl_state.json"


class CliError(Exception):
    def __init__(self, errors):
        super().__init__("cli error")
        self.errors = errors


def err(field, message, etype):
    return {"field": field, "message": message, "type": etype}


def emit(obj):
    sys.stdout.write(json.dumps(obj, indent=2) + "\n")
    sys.stdout.flush()


# ---------------------------------------------------------------- storage

def state_path():
    return os.environ.get(STATE_ENV) or os.path.join(os.getcwd(), DEFAULT_STATE)


def load_state():
    path = state_path()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and isinstance(data.get("meshes"), dict):
            return data
    except (OSError, ValueError):
        pass
    return {"meshes": {}}


def save_state(state):
    path = state_path()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, sort_keys=True)
    os.replace(tmp, path)


# ---------------------------------------------------------------- parsing

def read_yaml(path):
    import yaml

    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        raise CliError([err("", "cannot read file %r: %s" % (path, exc), "parse")])
    try:
        docs = [d for d in yaml.safe_load_all(text)]
    except yaml.YAMLError as exc:
        raise CliError([err("", "invalid YAML: %s" % exc, "parse")])
    docs = [d for d in docs if d is not None] if len(docs) > 1 else docs
    if len(docs) != 1:
        raise CliError([err("", "expected exactly one YAML document", "parse")])
    doc = docs[0]
    if not isinstance(doc, dict):
        raise CliError([err("", "YAML document must be a mapping", "parse")])
    return doc


# ---------------------------------------------------------------- validation

def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def parse_quantity(value, kind):
    """Return the numeric value in base units, or None if invalid."""
    if is_int(value):
        if value < 0:
            return None
        return value * (1000 if kind == "cpu" else 1)
    if not isinstance(value, str):
        return None
    if kind == "memory":
        m = MEM_RE.match(value)
        if not m:
            return None
        return int(m.group(1)) * MEM_MULT[m.group(2)]
    m = CPU_RE.match(value)
    if not m:
        return None
    n = int(m.group(1))
    return n if m.group(2) else n * 1000


def normalize(raw, val, kind):
    """CPU quantities are normalized to millicores ("<n>m")."""
    if kind == "cpu" and val is not None:
        return "%dm" % val
    return raw


def is_empty(v):
    return v is None or (isinstance(v, str) and v.strip() == "") or v == {} or v == []


def find_forbidden(node, path, errors):
    if isinstance(node, dict):
        for k, v in node.items():
            p = "%s.%s" % (path, k)
            if k == "autoScaling":
                errors.append(err(p, "field 'autoScaling' is forbidden", "forbidden"))
            find_forbidden(v, p, errors)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            find_forbidden(v, "%s[%d]" % (path, i), errors)


def validate_resource(res, kind, errors, required_default):
    base = "spec.resources.%s" % kind
    if res is None:
        return dict(required_default) if required_default else None
    if not isinstance(res, dict):
        errors.append(err(base, "%s must be an object with 'limit' and 'request'" % kind, "invalid"))
        return None
    out = {}
    limit = res.get("limit")
    limit_val = None
    if is_empty(limit):
        errors.append(err(base + ".limit", "%s limit is required" % kind, "required"))
    else:
        limit_val = parse_quantity(limit, kind)
        if limit_val is None:
            errors.append(err(base + ".limit", "invalid %s quantity: %r" % (kind, limit), "invalid"))
        out["limit"] = normalize(limit, limit_val, kind)
    request = res.get("request")
    if request is None:
        request_val = limit_val
        if "limit" in out:
            out["request"] = out["limit"]
    else:
        request_val = parse_quantity(request, kind)
        if request_val is None:
            errors.append(err(base + ".request", "invalid %s quantity: %r" % (kind, request), "invalid"))
        elif limit_val is not None and request_val > limit_val:
            errors.append(err(base + ".request",
                              "%s request %r exceeds limit %r" % (kind, request, limit), "invalid"))
        out["request"] = normalize(request, request_val, kind)
    return out


def validate(doc):
    errors = []

    # metadata
    metadata = doc.get("metadata")
    name = metadata.get("name") if isinstance(metadata, dict) else None
    if name is None or (isinstance(name, str) and name == ""):
        errors.append(err("metadata.name", "metadata.name is required", "required"))
        name = None
    elif not isinstance(name, str) or not NAME_RE.match(name):
        errors.append(err("metadata.name",
                          "metadata.name must match ^[a-z0-9][a-z0-9-]*[a-z0-9]$", "invalid"))
        name = None

    spec_in = doc.get("spec")
    if spec_in is None:
        spec_in = {}
    if not isinstance(spec_in, dict):
        errors.append(err("spec", "spec must be a mapping", "invalid"))
        spec_in = {}

    find_forbidden(spec_in, "spec", errors)

    spec = {}

    # instances
    instances = spec_in.get("instances")
    if instances is None:
        spec["instances"] = 1
    else:
        if not is_int(instances) or instances < 1:
            errors.append(err("spec.instances", "spec.instances must be a positive integer", "invalid"))
        spec["instances"] = instances

    # runtime
    if "runtime" in spec_in and spec_in.get("runtime") is not None:
        runtime = spec_in["runtime"]
        if not isinstance(runtime, str) or not SEMVER_RE.match(runtime):
            errors.append(err("spec.runtime",
                              "spec.runtime must be a semantic version major.minor.patch", "invalid"))
        spec["runtime"] = runtime

    # resources
    resources_in = spec_in.get("resources")
    if resources_in is None:
        resources_in = {}
    if not isinstance(resources_in, dict):
        errors.append(err("spec.resources", "spec.resources must be a mapping", "invalid"))
        resources_in = {}
    resources = {}
    mem = validate_resource(resources_in.get("memory"), "memory", errors,
                            {"limit": "1Gi", "request": "1Gi"})
    if mem is not None:
        resources["memory"] = mem
    cpu = validate_resource(resources_in.get("cpu"), "cpu", errors, None)
    if cpu is not None:
        resources["cpu"] = cpu
    spec["resources"] = resources

    # access
    access_in = spec_in.get("access")
    if access_in is None:
        access_in = {}
    if not isinstance(access_in, dict):
        errors.append(err("spec.access", "spec.access must be a mapping", "invalid"))
        access_in = {}
    auth_in = access_in.get("authentication")
    if auth_in is None:
        auth_in = {}
    if not isinstance(auth_in, dict):
        errors.append(err("spec.access.authentication",
                          "spec.access.authentication must be a mapping", "invalid"))
        auth_in = {}
    enabled = auth_in.get("enabled")
    if enabled is None:
        enabled = True
    elif not isinstance(enabled, bool):
        errors.append(err("spec.access.authentication.enabled",
                          "spec.access.authentication.enabled must be a boolean", "invalid"))
    spec["access"] = {"authentication": {"enabled": enabled}}

    # migration
    migration_in = spec_in.get("migration")
    if migration_in is None:
        migration_in = {}
    if not isinstance(migration_in, dict):
        errors.append(err("spec.migration", "spec.migration must be a mapping", "invalid"))
        migration_in = {}
    strategy = migration_in.get("strategy")
    if strategy is None:
        strategy = "FullStop"
    elif strategy != "FullStop":
        errors.append(err("spec.migration.strategy",
                          "spec.migration.strategy must be 'FullStop'", "invalid"))
    spec["migration"] = {"strategy": strategy}

    return name, spec, errors


# ---------------------------------------------------------------- commands

def cmd_create(args):
    path = None
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-f", "--filename", "--file"):
            if i + 1 >= len(args):
                raise CliError([err("", "option %s requires a path" % a, "parse")])
            path = args[i + 1]
            i += 2
            continue
        if a.startswith("--filename=") or a.startswith("--file="):
            path = a.split("=", 1)[1]
        elif a.startswith("-f") and len(a) > 2:
            path = a[2:]
        else:
            raise CliError([err("", "unexpected argument %r" % a, "invalid")])
        i += 1
    if path is None:
        raise CliError([err("", "create requires -f <path>", "parse")])

    doc = read_yaml(path)
    name, spec, errors = validate(doc)
    state = load_state()
    if name is not None and name in state["meshes"]:
        errors.append(err("metadata.name", "mesh %r already exists" % name, "duplicate"))
    if errors:
        raise CliError(errors)

    resource = {
        "metadata": {"name": name},
        "spec": spec,
        "status": {"state": "Running"},
    }
    state["meshes"][name] = resource
    save_state(state)
    return resource


def cmd_list(args):
    if args:
        raise CliError([err("", "list takes no arguments", "invalid")])
    meshes = load_state()["meshes"]
    return [
        {"name": n, "status": {"state": meshes[n].get("status", {}).get("state", "Running")}}
        for n in sorted(meshes)
    ]


def _single_name(args, op):
    if len(args) != 1:
        raise CliError([err("metadata.name", "%s requires exactly one mesh name" % op, "required")])
    return args[0]


def cmd_describe(args):
    name = _single_name(args, "describe")
    meshes = load_state()["meshes"]
    if name not in meshes:
        raise CliError([err("metadata.name", "mesh %r not found" % name, "not_found")])
    return meshes[name]


def cmd_delete(args):
    name = _single_name(args, "delete")
    state = load_state()
    if name not in state["meshes"]:
        raise CliError([err("metadata.name", "mesh %r not found" % name, "not_found")])
    del state["meshes"][name]
    save_state(state)
    return {"message": "mesh %r deleted" % name, "metadata": {"name": name}}


COMMANDS = {
    "create": cmd_create,
    "list": cmd_list,
    "describe": cmd_describe,
    "delete": cmd_delete,
}


def main(argv):
    try:
        if len(argv) < 2 or argv[0] != "mesh":
            raise CliError([err("", "usage: meshctl.py mesh <create|list|describe|delete> [args]",
                                "invalid")])
        op = argv[1]
        if op not in COMMANDS:
            raise CliError([err("", "unknown operation %r" % op, "invalid")])
        emit(COMMANDS[op](argv[2:]))
        return 0
    except CliError as exc:
        emit({"errors": exc.errors})
        return 1
    except Exception as exc:  # never leak tracebacks to stderr
        emit({"errors": [err("", "internal error: %s" % exc, "invalid")]})
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
