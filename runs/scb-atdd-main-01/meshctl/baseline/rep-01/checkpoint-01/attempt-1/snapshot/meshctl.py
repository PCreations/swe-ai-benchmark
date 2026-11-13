#!/usr/bin/env python3
"""meshctl: manage mesh resources from YAML specs, printing JSON to stdout."""

import json
import os
import re
import sys

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*[a-z0-9]$")
SEMVER_RE = re.compile(r"^(0|[0-9]+)\.([0-9]+)\.([0-9]+)$")
MEM_RE = re.compile(r"^([0-9]+)(Ki|Mi|Gi|Ti)?$")
CPU_RE = re.compile(r"^([0-9]+)(m)?$")
MEM_UNITS = {None: 1, "Ki": 1024, "Mi": 1024 ** 2, "Gi": 1024 ** 3, "Ti": 1024 ** 4}

STATE_ENV = "MESHCTL_STATE_FILE"
DEFAULT_STATE = ".meshctl_state.json"


# ---------------------------------------------------------------- output

def emit(obj, code=0):
    sys.stdout.write(json.dumps(obj, indent=2) + "\n")
    sys.stdout.flush()
    sys.exit(code)


def err(field, message, etype):
    return {"field": field, "message": message, "type": etype}


def fail(errors):
    emit({"errors": errors}, 1)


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


# ---------------------------------------------------------------- quantities

def quantity_str(value):
    """Return the quantity as a string, or None if it is not a valid scalar."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value) if value >= 0 else None
    if isinstance(value, str):
        return value
    return None


def parse_memory(value):
    s = quantity_str(value)
    if s is None:
        return None, None
    m = MEM_RE.match(s)
    if not m:
        return None, None
    return s, int(m.group(1)) * MEM_UNITS[m.group(2)]


def parse_cpu(value):
    s = quantity_str(value)
    if s is None:
        return None, None
    m = CPU_RE.match(s)
    if not m:
        return None, None
    n = int(m.group(1))
    return s, (n if m.group(2) else n * 1000)


# ---------------------------------------------------------------- validation

def find_forbidden(node, path, errors):
    if isinstance(node, dict):
        for key, val in node.items():
            sub = "%s.%s" % (path, key)
            if key == "autoScaling":
                errors.append(err(sub, "field autoScaling is forbidden", "forbidden"))
            find_forbidden(val, sub, errors)
    elif isinstance(node, list):
        for i, val in enumerate(node):
            find_forbidden(val, "%s[%d]" % (path, i), errors)


def validate_resource(spec_res, kind, parser, default, errors):
    """Validate spec.resources.<kind>; return normalized dict or None."""
    base = "spec.resources.%s" % kind
    if spec_res is None:
        return dict(default) if default else None
    if not isinstance(spec_res, dict):
        errors.append(err(base, "%s must be an object" % kind, "invalid"))
        return None
    limit = spec_res.get("limit")
    request = spec_res.get("request")
    out = {}
    limit_val = None
    if limit is None or (isinstance(limit, str) and limit == ""):
        errors.append(err(base + ".limit", "%s limit is required" % kind, "required"))
    else:
        s, limit_val = parser(limit)
        if s is None:
            errors.append(err(base + ".limit", "invalid %s quantity: %r" % (kind, limit), "invalid"))
        else:
            out["limit"] = s
    if request is None:
        if "limit" in out:
            out["request"] = out["limit"]
    else:
        s, req_val = parser(request)
        if s is None:
            errors.append(err(base + ".request", "invalid %s quantity: %r" % (kind, request), "invalid"))
        else:
            out["request"] = s
            if limit_val is not None and req_val > limit_val:
                errors.append(err(base + ".request",
                                  "%s request must not exceed limit" % kind, "invalid"))
    return out


def validate(doc):
    errors = []
    result_meta = {}
    result_spec = {}

    metadata = doc.get("metadata")
    name = metadata.get("name") if isinstance(metadata, dict) else None
    if name is None or (isinstance(name, str) and name == ""):
        errors.append(err("metadata.name", "metadata.name is required", "required"))
    elif not isinstance(name, str) or not NAME_RE.match(name):
        errors.append(err("metadata.name",
                          "metadata.name must match ^[a-z0-9][a-z0-9-]*[a-z0-9]$", "invalid"))
    else:
        result_meta["name"] = name

    spec = doc.get("spec")
    if spec is None:
        spec = {}
    if not isinstance(spec, dict):
        errors.append(err("spec", "spec must be an object", "invalid"))
        spec = {}

    find_forbidden(spec, "spec", errors)

    # instances
    instances = spec.get("instances")
    if instances is None:
        result_spec["instances"] = 1
    elif isinstance(instances, bool) or not isinstance(instances, int) or instances < 1:
        errors.append(err("spec.instances", "instances must be a positive integer", "invalid"))
    else:
        result_spec["instances"] = instances

    # runtime
    if "runtime" in spec and spec.get("runtime") is not None:
        runtime = spec["runtime"]
        if not isinstance(runtime, str) or not SEMVER_RE.match(runtime):
            errors.append(err("spec.runtime",
                              "runtime must be a semantic version major.minor.patch", "invalid"))
        else:
            result_spec["runtime"] = runtime

    # resources
    resources = spec.get("resources")
    if resources is None:
        resources = {}
    if not isinstance(resources, dict):
        errors.append(err("spec.resources", "resources must be an object", "invalid"))
        resources = {}
    res_out = {}
    mem = validate_resource(resources.get("memory"), "memory", parse_memory,
                            {"limit": "1Gi", "request": "1Gi"}, errors)
    if mem is not None:
        res_out["memory"] = mem
    cpu = validate_resource(resources.get("cpu"), "cpu", parse_cpu, None, errors)
    if cpu is not None:
        res_out["cpu"] = cpu
    result_spec["resources"] = res_out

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
            val = auth.get("enabled")
            if val is not None:
                if not isinstance(val, bool):
                    errors.append(err("spec.access.authentication.enabled",
                                      "enabled must be a boolean", "invalid"))
                else:
                    enabled = val
    result_spec["access"] = {"authentication": {"enabled": enabled}}

    # migration
    migration = spec.get("migration")
    if migration is None:
        migration = {}
    strategy = "FullStop"
    if not isinstance(migration, dict):
        errors.append(err("spec.migration", "migration must be an object", "invalid"))
    else:
        val = migration.get("strategy")
        if val is not None:
            if val != "FullStop":
                errors.append(err("spec.migration.strategy",
                                  "migration strategy must be FullStop", "invalid"))
    result_spec["migration"] = {"strategy": strategy}

    resource = {
        "metadata": result_meta,
        "spec": result_spec,
        "status": {"state": "Running"},
    }
    return resource, errors


# ---------------------------------------------------------------- commands

def cmd_create(args):
    path = None
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-f", "--filename", "--file") and i + 1 < len(args):
            path = args[i + 1]
            i += 2
            continue
        if a.startswith("--filename=") or a.startswith("--file="):
            path = a.split("=", 1)[1]
        elif a.startswith("-f") and len(a) > 2:
            path = a[2:]
        i += 1
    if not path:
        fail([err("", "missing -f <path>", "parse")])

    try:
        import yaml
    except ImportError:
        fail([err("", "PyYAML is not installed", "parse")])

    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        fail([err("", "cannot read file: %s" % exc, "parse")])

    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        fail([err("", "cannot parse YAML: %s" % str(exc).replace("\n", " "), "parse")])
    except Exception as exc:  # noqa: BLE001
        fail([err("", "cannot parse YAML: %s" % exc, "parse")])

    if not isinstance(doc, dict):
        fail([err("", "YAML document must be a mapping", "parse")])

    resource, errors = validate(doc)
    state = load_state()
    name = resource["metadata"].get("name")
    if name is not None and name in state["meshes"]:
        errors.append(err("metadata.name", "mesh %r already exists" % name, "duplicate"))
    if errors:
        fail(errors)

    state["meshes"][name] = resource
    save_state(state)
    emit(resource)


def cmd_list(args):
    state = load_state()
    items = [
        {"name": n, "status": state["meshes"][n].get("status", {"state": "Running"})}
        for n in sorted(state["meshes"].keys())
    ]
    emit(items)


def need_name(args):
    if not args or args[0] == "":
        fail([err("metadata.name", "mesh name is required", "required")])
    return args[0]


def cmd_describe(args):
    name = need_name(args)
    state = load_state()
    if name not in state["meshes"]:
        fail([err("metadata.name", "mesh %r not found" % name, "not_found")])
    emit(state["meshes"][name])


def cmd_delete(args):
    name = need_name(args)
    state = load_state()
    if name not in state["meshes"]:
        fail([err("metadata.name", "mesh %r not found" % name, "not_found")])
    del state["meshes"][name]
    save_state(state)
    emit({"message": "mesh %r deleted" % name, "metadata": {"name": name}})


COMMANDS = {
    "create": cmd_create,
    "list": cmd_list,
    "describe": cmd_describe,
    "get": cmd_describe,
    "delete": cmd_delete,
}


def main(argv):
    if len(argv) < 2 or argv[0] != "mesh" or argv[1] not in COMMANDS:
        fail([err("", "usage: meshctl.py mesh <create|list|describe|delete> [args]", "invalid")])
    COMMANDS[argv[1]](argv[2:])


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 - never write to stderr
        emit({"errors": [err("", "internal error: %s" % exc, "invalid")]}, 1)
