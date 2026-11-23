#!/usr/bin/env python3
"""meshctl - manage mesh resources from YAML specs; prints JSON to stdout."""
import json
import os
import re
import sys

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*[a-z0-9]$")
SEMVER_LOOSE_RE = re.compile(r"^\d+\.\d+\.\d+$")
MEM_RE = re.compile(r"^(\d+)(Ki|Mi|Gi|Ti)?$")
CPU_RE = re.compile(r"^(\d+)(m)?$")
MEM_MULT = {None: 1, "Ki": 1024, "Mi": 1024 ** 2, "Gi": 1024 ** 3, "Ti": 1024 ** 4}

STATE_ENV = "MESHCTL_STATE_FILE"
DEFAULT_STATE = ".meshctl_state.json"


def out(obj):
    sys.stdout.write(json.dumps(obj, indent=2) + "\n")
    sys.stdout.flush()


def err(field, message, etype):
    return {"field": field, "message": message, "type": etype}


def fail(errors):
    out({"errors": errors})
    return 1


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
        json.dump(state, fh, indent=2)
    os.replace(tmp, path)


# ------------------------------------------------------------- validation

def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def is_empty(v):
    return v is None or (isinstance(v, str) and v.strip() == "")


def parse_quantity(value, kind):
    """Return normalized integer amount (bytes / millicores) or None if invalid."""
    if is_int(value):
        if value < 0:
            return None
        return value * (1 if kind == "memory" else 1000)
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
    return int(m.group(1)) * (1 if m.group(2) else 1000)


def find_forbidden(node, path, errors):
    if isinstance(node, dict):
        for k, v in node.items():
            child = "%s.%s" % (path, k)
            if k == "autoScaling":
                errors.append(err(child, "field autoScaling is forbidden", "forbidden"))
            find_forbidden(v, child, errors)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            find_forbidden(v, "%s[%d]" % (path, i), errors)


def validate_resource(kind, raw, errors):
    base = "spec.resources.%s" % kind
    if not isinstance(raw, dict):
        errors.append(err(base, "%s must be an object with limit and request" % kind, "invalid"))
        return None
    result = {}
    limit = raw.get("limit")
    request = raw.get("request")
    limit_val = request_val = None
    if is_empty(limit):
        errors.append(err(base + ".limit", "%s limit is required" % kind, "required"))
    else:
        limit_val = parse_quantity(limit, kind)
        if limit_val is None:
            errors.append(err(base + ".limit", "invalid %s quantity: %r" % (kind, limit), "invalid"))
        result["limit"] = limit if isinstance(limit, str) else str(limit) if is_int(limit) else limit
    if request is None:
        if limit_val is not None:
            result["request"] = result["limit"]
            request_val = limit_val
    else:
        request_val = parse_quantity(request, kind)
        if request_val is None:
            errors.append(err(base + ".request", "invalid %s quantity: %r" % (kind, request), "invalid"))
        result["request"] = request if isinstance(request, str) else str(request) if is_int(request) else request
    if kind == "cpu":
        # Normalize CPU quantities to millicores.
        if limit_val is not None:
            result["limit"] = "%dm" % limit_val
        if request_val is not None:
            result["request"] = "%dm" % request_val
    if limit_val is not None and request_val is not None and request_val > limit_val:
        errors.append(err(base + ".request",
                          "%s request %s exceeds limit %s" % (kind, result["request"], result["limit"]),
                          "invalid"))
    return result


def validate(doc):
    errors = []
    metadata = doc.get("metadata")
    name = None
    if metadata is not None and not isinstance(metadata, dict):
        errors.append(err("metadata", "metadata must be an object", "invalid"))
        metadata = {}
    metadata = metadata or {}
    raw_name = metadata.get("name")
    if is_empty(raw_name):
        errors.append(err("metadata.name", "metadata.name is required", "required"))
    elif not isinstance(raw_name, str) or not NAME_RE.match(raw_name):
        errors.append(err("metadata.name",
                          "metadata.name must match ^[a-z0-9][a-z0-9-]*[a-z0-9]$", "invalid"))
    else:
        name = raw_name

    spec = doc.get("spec")
    if spec is None:
        spec = {}
    if not isinstance(spec, dict):
        errors.append(err("spec", "spec must be an object", "invalid"))
        spec = {}

    find_forbidden(spec, "spec", errors)

    out_spec = {}

    # instances
    inst = spec.get("instances")
    if inst is None:
        out_spec["instances"] = 1
    elif not is_int(inst) or inst < 1:
        errors.append(err("spec.instances", "instances must be a positive integer", "invalid"))
    else:
        out_spec["instances"] = inst

    # runtime
    if "runtime" in spec and spec["runtime"] is not None:
        rt = spec["runtime"]
        if not isinstance(rt, str) or not SEMVER_LOOSE_RE.match(rt):
            errors.append(err("spec.runtime",
                              "runtime must be a semantic version major.minor.patch", "invalid"))
        else:
            out_spec["runtime"] = rt

    # resources
    resources = spec.get("resources")
    if resources is None:
        resources = {}
    out_res = {}
    if not isinstance(resources, dict):
        errors.append(err("spec.resources", "resources must be an object", "invalid"))
        resources = {}
    mem = resources.get("memory")
    if mem is None:
        out_res["memory"] = {"limit": "1Gi", "request": "1Gi"}
    else:
        r = validate_resource("memory", mem, errors)
        if r is not None:
            out_res["memory"] = r
    cpu = resources.get("cpu")
    if cpu is not None:
        r = validate_resource("cpu", cpu, errors)
        if r is not None:
            out_res["cpu"] = r
    out_spec["resources"] = out_res

    # access
    access = spec.get("access")
    if access is None:
        access = {}
    enabled = True
    if not isinstance(access, dict):
        errors.append(err("spec.access", "access must be an object", "invalid"))
    else:
        auth = access.get("authentication")
        if auth is None:
            auth = {}
        if not isinstance(auth, dict):
            errors.append(err("spec.access.authentication",
                              "authentication must be an object", "invalid"))
        else:
            e = auth.get("enabled")
            if e is None:
                enabled = True
            elif not isinstance(e, bool):
                errors.append(err("spec.access.authentication.enabled",
                                  "enabled must be a boolean", "invalid"))
            else:
                enabled = e
    out_spec["access"] = {"authentication": {"enabled": enabled}}

    # migration
    migration = spec.get("migration")
    if migration is None:
        migration = {}
    strategy = "FullStop"
    if not isinstance(migration, dict):
        errors.append(err("spec.migration", "migration must be an object", "invalid"))
    else:
        s = migration.get("strategy")
        if s is not None and s != "FullStop":
            errors.append(err("spec.migration.strategy",
                              "migration strategy must be \"FullStop\"", "invalid"))
    out_spec["migration"] = {"strategy": strategy}

    resource = {
        "metadata": {"name": name},
        "spec": out_spec,
        "status": {"state": "Running"},
    }
    return resource, errors


# --------------------------------------------------------------- commands

def cmd_create(args):
    path = None
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-f", "--filename", "--file"):
            if i + 1 >= len(args):
                return fail([err("", "flag %s requires a file path" % a, "parse")])
            path = args[i + 1]
            i += 2
            continue
        if a.startswith("--filename=") or a.startswith("--file="):
            path = a.split("=", 1)[1]
        elif a.startswith("-f") and len(a) > 2:
            path = a[2:]
        i += 1
    if not path:
        return fail([err("", "create requires -f <path>", "parse")])

    try:
        import yaml
    except ImportError:
        return fail([err("", "PyYAML is not installed", "parse")])
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as e:
        return fail([err("", "cannot read file %s: %s" % (path, e), "parse")])
    try:
        doc = yaml.safe_load(text)
    except Exception as e:  # yaml.YAMLError and friends
        return fail([err("", "cannot parse YAML: %s" % str(e).replace("\n", " "), "parse")])
    if not isinstance(doc, dict):
        return fail([err("", "YAML document must be a mapping", "parse")])

    resource, errors = validate(doc)
    if errors:
        return fail(errors)
    state = load_state()
    name = resource["metadata"]["name"]
    if name in state["meshes"]:
        return fail([err("metadata.name", "mesh %r already exists" % name, "duplicate")])
    state["meshes"][name] = resource
    save_state(state)
    out(resource)
    return 0


def cmd_list(args):
    state = load_state()
    items = [
        {"name": n, "status": {"state": r.get("status", {}).get("state", "Running")}}
        for n, r in sorted(state["meshes"].items(), key=lambda kv: kv[0])
    ]
    out(items)
    return 0


def _need_name(args):
    if not args or args[0] == "":
        return None
    return args[0]


def cmd_describe(args):
    name = _need_name(args)
    if name is None:
        return fail([err("metadata.name", "mesh name is required", "required")])
    state = load_state()
    r = state["meshes"].get(name)
    if r is None:
        return fail([err("metadata.name", "mesh %r not found" % name, "not_found")])
    out(r)
    return 0


def cmd_delete(args):
    name = _need_name(args)
    if name is None:
        return fail([err("metadata.name", "mesh name is required", "required")])
    state = load_state()
    if name not in state["meshes"]:
        return fail([err("metadata.name", "mesh %r not found" % name, "not_found")])
    del state["meshes"][name]
    save_state(state)
    out({"message": "mesh %r deleted" % name, "metadata": {"name": name}})
    return 0


COMMANDS = {
    "create": cmd_create,
    "list": cmd_list,
    "describe": cmd_describe,
    "delete": cmd_delete,
}


def main(argv):
    if len(argv) < 2 or argv[0] != "mesh" or argv[1] not in COMMANDS:
        return fail([err("", "usage: meshctl.py mesh {create -f <path>|list|describe <name>|delete <name>}",
                         "invalid")])
    return COMMANDS[argv[1]](argv[2:])


if __name__ == "__main__":
    try:
        code = main(sys.argv[1:])
    except Exception as e:  # never write to stderr
        out({"errors": [err("", "internal error: %s" % e, "invalid")]})
        code = 1
    sys.exit(code)
