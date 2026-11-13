#!/usr/bin/env python3
"""meshctl: manage mesh resources from YAML specs, printing JSON to stdout."""

import json
import os
import re
import sys

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*[a-z0-9]$")
RUNTIME_RE = re.compile(r"^(0|[0-9]+)\.([0-9]+)\.([0-9]+)$")
MEMORY_RE = re.compile(r"^([0-9]+)(Ki|Mi|Gi|Ti)?$")
CPU_RE = re.compile(r"^([0-9]+)(m)?$")
MEMORY_UNITS = {None: 1, "Ki": 1024, "Mi": 1024 ** 2, "Gi": 1024 ** 3, "Ti": 1024 ** 4}
DEFAULT_MEMORY = {"limit": "1Gi", "request": "1Gi"}


# --------------------------------------------------------------------------
# Output helpers
# --------------------------------------------------------------------------

def emit(obj):
    sys.stdout.write(json.dumps(obj, indent=2) + "\n")
    sys.stdout.flush()


def err(field, message, etype):
    return {"field": field, "message": message, "type": etype}


def fail(errors, code=1):
    emit({"errors": errors})
    return code


# --------------------------------------------------------------------------
# Storage
# --------------------------------------------------------------------------

def state_path():
    base = os.environ.get("MESHCTL_STATE_DIR")
    if not base:
        base = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, ".meshctl_state.json")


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
    tmp = path + ".tmp.%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, sort_keys=True)
    os.replace(tmp, path)


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def is_blank(v):
    return v is None or (isinstance(v, str) and v.strip() == "")


def parse_memory(v):
    """Return bytes or None if invalid."""
    if is_int(v):
        return v if v >= 0 else None
    if not isinstance(v, str):
        return None
    m = MEMORY_RE.match(v)
    if not m:
        return None
    return int(m.group(1)) * MEMORY_UNITS[m.group(2)]


def parse_cpu(v):
    """Return millicores or None if invalid."""
    if is_int(v):
        return v * 1000 if v >= 0 else None
    if not isinstance(v, str):
        return None
    m = CPU_RE.match(v)
    if not m:
        return None
    n = int(m.group(1))
    return n if m.group(2) else n * 1000


def find_forbidden(node, path, errors):
    if isinstance(node, dict):
        for key, value in node.items():
            sub = "%s.%s" % (path, key)
            if key == "autoScaling":
                errors.append(err(sub, "field 'autoScaling' is forbidden", "forbidden"))
            find_forbidden(value, sub, errors)
    elif isinstance(node, list):
        for i, item in enumerate(node):
            find_forbidden(item, "%s[%d]" % (path, i), errors)


def validate_quantity(obj, base, parser, kind, errors):
    """Validate a {limit, request} resource object; return normalized dict or None."""
    if not isinstance(obj, dict):
        errors.append(err(base, "%s must be an object with 'limit' and 'request'" % kind, "invalid"))
        return None
    limit = obj.get("limit")
    request = obj.get("request")
    limit_val = None
    ok = True
    if is_blank(limit):
        errors.append(err(base + ".limit", "%s limit is required" % kind, "required"))
        ok = False
    else:
        limit_val = parser(limit)
        if limit_val is None:
            errors.append(err(base + ".limit", "invalid %s quantity: %r" % (kind, limit), "invalid"))
            ok = False
    if request is None:
        request = limit
        request_val = limit_val
    else:
        request_val = parser(request)
        if request_val is None:
            errors.append(err(base + ".request", "invalid %s quantity: %r" % (kind, request), "invalid"))
            ok = False
    if ok and request_val is not None and limit_val is not None and request_val > limit_val:
        errors.append(err(base + ".request",
                          "%s request (%s) must not exceed limit (%s)" % (kind, request, limit),
                          "invalid"))
        ok = False
    if not ok:
        return None
    return {"limit": str(limit), "request": str(request)}


def validate(doc):
    """Return (resource, errors)."""
    errors = []

    metadata = doc.get("metadata")
    name = None
    if not isinstance(metadata, dict):
        if metadata is None:
            errors.append(err("metadata.name", "metadata.name is required", "required"))
        else:
            errors.append(err("metadata.name", "metadata must be a mapping containing 'name'", "required"))
    else:
        raw = metadata.get("name")
        if is_blank(raw):
            errors.append(err("metadata.name", "metadata.name is required", "required"))
        elif not isinstance(raw, str) or not NAME_RE.match(raw):
            errors.append(err("metadata.name",
                              "metadata.name must match ^[a-z0-9][a-z0-9-]*[a-z0-9]$",
                              "invalid"))
        else:
            name = raw

    spec_in = doc.get("spec")
    if spec_in is None:
        spec_in = {}
    spec = {}
    if not isinstance(spec_in, dict):
        errors.append(err("spec", "spec must be a mapping", "invalid"))
        spec_in = {}

    find_forbidden(spec_in, "spec", errors)

    # instances
    instances = spec_in.get("instances", None)
    if instances is None:
        spec["instances"] = 1
    elif not is_int(instances) or instances < 1:
        errors.append(err("spec.instances", "spec.instances must be a positive integer", "invalid"))
    else:
        spec["instances"] = instances

    # runtime
    runtime = spec_in.get("runtime", None)
    if runtime is not None:
        if not isinstance(runtime, str) or not RUNTIME_RE.match(runtime):
            errors.append(err("spec.runtime",
                              "spec.runtime must be a semantic version major.minor.patch",
                              "invalid"))
        else:
            spec["runtime"] = runtime

    # resources
    resources_in = spec_in.get("resources", None)
    if resources_in is None:
        resources_in = {}
    resources = {}
    if not isinstance(resources_in, dict):
        errors.append(err("spec.resources", "spec.resources must be a mapping", "invalid"))
        resources_in = {}

    memory_in = resources_in.get("memory", None)
    if memory_in is None:
        resources["memory"] = dict(DEFAULT_MEMORY)
    else:
        mem = validate_quantity(memory_in, "spec.resources.memory", parse_memory, "memory", errors)
        if mem is not None:
            resources["memory"] = mem

    cpu_in = resources_in.get("cpu", None)
    if cpu_in is not None:
        cpu = validate_quantity(cpu_in, "spec.resources.cpu", parse_cpu, "cpu", errors)
        if cpu is not None:
            resources["cpu"] = cpu
    spec["resources"] = resources

    # access
    access_in = spec_in.get("access", None)
    if access_in is None:
        access_in = {}
    enabled = True
    if not isinstance(access_in, dict):
        errors.append(err("spec.access", "spec.access must be a mapping", "invalid"))
    else:
        auth_in = access_in.get("authentication", None)
        if auth_in is None:
            auth_in = {}
        if not isinstance(auth_in, dict):
            errors.append(err("spec.access.authentication",
                              "spec.access.authentication must be a mapping", "invalid"))
        else:
            val = auth_in.get("enabled", None)
            if val is None:
                enabled = True
            elif not isinstance(val, bool):
                errors.append(err("spec.access.authentication.enabled",
                                  "spec.access.authentication.enabled must be a boolean",
                                  "invalid"))
            else:
                enabled = val
    spec["access"] = {"authentication": {"enabled": enabled}}

    # migration
    migration_in = spec_in.get("migration", None)
    if migration_in is None:
        migration_in = {}
    strategy = "FullStop"
    if not isinstance(migration_in, dict):
        errors.append(err("spec.migration", "spec.migration must be a mapping", "invalid"))
    else:
        val = migration_in.get("strategy", None)
        if val is not None:
            if val != "FullStop":
                errors.append(err("spec.migration.strategy",
                                  "spec.migration.strategy must be 'FullStop'", "invalid"))
            else:
                strategy = val
    spec["migration"] = {"strategy": strategy}

    resource = {
        "metadata": {"name": name},
        "spec": spec,
        "status": {"state": "Running"},
    }
    return resource, errors


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------

def read_yaml(path):
    try:
        import yaml
    except ImportError:  # pragma: no cover
        return None, [err("", "PyYAML is not installed", "parse")]
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        return None, [err("", "cannot read file %s: %s" % (path, exc), "parse")]
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        return None, [err("", "cannot parse YAML: %s" % str(exc).replace("\n", " "), "parse")]
    except Exception as exc:  # defensive
        return None, [err("", "cannot parse YAML: %s" % exc, "parse")]
    if not isinstance(doc, dict):
        return None, [err("", "YAML document must be a mapping", "parse")]
    return doc, None


def cmd_create(args):
    path = None
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-f", "--file", "--filename"):
            if i + 1 < len(args):
                path = args[i + 1]
            i += 2
            continue
        if a.startswith("--file=") or a.startswith("--filename="):
            path = a.split("=", 1)[1]
        elif a.startswith("-f") and len(a) > 2:
            path = a[2:]
        i += 1
    if not path:
        return fail([err("", "missing required -f <path>", "parse")])

    doc, errors = read_yaml(path)
    if errors:
        return fail(errors)

    resource, errors = validate(doc)
    state = load_state()
    name = resource["metadata"]["name"]
    if name is not None and name in state["meshes"]:
        errors.append(err("metadata.name", "mesh '%s' already exists" % name, "duplicate"))
    if errors:
        return fail(errors)

    state["meshes"][name] = resource
    save_state(state)
    emit(resource)
    return 0


def cmd_list(args):
    state = load_state()
    out = []
    for name in sorted(state["meshes"].keys()):
        res = state["meshes"][name]
        out.append({"name": name, "status": res.get("status", {"state": "Running"})})
    emit(out)
    return 0


def get_name_arg(args):
    for a in args:
        if not a.startswith("-"):
            return a
    return None


def cmd_describe(args):
    name = get_name_arg(args)
    if not name:
        return fail([err("metadata.name", "mesh name is required", "required")])
    state = load_state()
    res = state["meshes"].get(name)
    if res is None:
        return fail([err("metadata.name", "mesh '%s' not found" % name, "not_found")])
    emit(res)
    return 0


def cmd_delete(args):
    name = get_name_arg(args)
    if not name:
        return fail([err("metadata.name", "mesh name is required", "required")])
    state = load_state()
    if name not in state["meshes"]:
        return fail([err("metadata.name", "mesh '%s' not found" % name, "not_found")])
    del state["meshes"][name]
    save_state(state)
    emit({"message": "mesh '%s' deleted" % name, "metadata": {"name": name}})
    return 0


COMMANDS = {
    "create": cmd_create,
    "list": cmd_list,
    "describe": cmd_describe,
    "delete": cmd_delete,
}


def main(argv):
    if len(argv) < 2 or argv[0] != "mesh" or argv[1] not in COMMANDS:
        return fail([err("", "usage: meshctl.py mesh <create -f PATH|list|describe NAME|delete NAME>",
                         "invalid")], 2)
    return COMMANDS[argv[1]](argv[2:])


if __name__ == "__main__":
    try:
        code = main(sys.argv[1:])
    except Exception as exc:  # never write to stderr
        emit({"errors": [err("", "internal error: %s" % exc, "invalid")]})
        code = 1
    sys.exit(code)
