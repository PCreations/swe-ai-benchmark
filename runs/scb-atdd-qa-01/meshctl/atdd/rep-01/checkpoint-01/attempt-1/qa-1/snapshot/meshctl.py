"""meshctl: manage mesh resources from YAML specs, printing JSON to stdout."""
import json
import os
import re
import sys
import tempfile

NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]*[a-z0-9]")
SEMVER_RE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
MEMORY_RE = re.compile(r"([0-9]+)(Ki|Mi|Gi|Ti)?")
CPU_RE = re.compile(r"([0-9]+)(m)?")
MEMORY_UNITS = {None: 1, "Ki": 1024, "Mi": 1024 ** 2, "Gi": 1024 ** 3, "Ti": 1024 ** 4}
CPU_UNITS = {None: 1000, "m": 1}

STATE_ENV = "MESHCTL_STATE_FILE"
DEFAULT_STATE = os.path.join(".meshctl", "meshes.json")


class CliError(Exception):
    def __init__(self, errors):
        super().__init__("cli error")
        self.errors = errors


def err(field, type_, message):
    return {"field": field, "message": message, "type": type_}


def emit(obj):
    sys.stdout.write(json.dumps(obj, indent=2) + "\n")
    sys.stdout.flush()


# --------------------------------------------------------------------- storage

def state_path():
    return os.environ.get(STATE_ENV) or os.path.join(os.getcwd(), DEFAULT_STATE)


def load_state():
    path = state_path()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or not isinstance(data.get("meshes"), dict):
        return {}
    return data["meshes"]


def save_state(meshes):
    path = state_path()
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".meshes-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"meshes": meshes}, fh, indent=2, sort_keys=True)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ------------------------------------------------------------------ validation

def is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def parse_quantity(value, regex, units):
    """Return the quantity in base units, or None if the format is invalid."""
    if is_int(value):
        text = str(value)
    elif isinstance(value, str):
        text = value
    else:
        return None
    m = regex.fullmatch(text)
    if not m:
        return None
    return int(m.group(1)) * units[m.group(2)]


def find_forbidden(node, path, errors):
    if isinstance(node, dict):
        for key, value in node.items():
            child = f"{path}.{key}"
            if key == "autoScaling":
                errors.append(err(child, "forbidden", "field autoScaling is forbidden"))
            find_forbidden(value, child, errors)
    elif isinstance(node, list):
        for i, item in enumerate(node):
            find_forbidden(item, f"{path}[{i}]", errors)


def validate_resource(spec_res, kind, regex, units, errors):
    """Validate spec.resources.<kind>; return normalized dict or None."""
    base = f"spec.resources.{kind}"
    if not isinstance(spec_res, dict):
        errors.append(err(base, "invalid", f"{kind} must be an object"))
        return None
    limit = spec_res.get("limit")
    request = spec_res.get("request")
    limit_val = request_val = None
    ok = True
    if limit is None or limit == "":
        errors.append(err(f"{base}.limit", "required", f"{kind} limit is required"))
        ok = False
    else:
        limit_val = parse_quantity(limit, regex, units)
        if limit_val is None:
            errors.append(err(f"{base}.limit", "invalid",
                              f"invalid {kind} quantity: {limit!r}"))
            ok = False
    if request is None:
        request = limit
        request_val = limit_val
    else:
        request_val = parse_quantity(request, regex, units)
        if request_val is None:
            errors.append(err(f"{base}.request", "invalid",
                              f"invalid {kind} quantity: {request!r}"))
            ok = False
    if ok and request_val > limit_val:
        errors.append(err(f"{base}.request", "invalid",
                          f"{kind} request {request!r} exceeds limit {limit!r}"))
        ok = False
    if not ok:
        return None
    if kind == "cpu":
        # CPU quantities are reported normalized to millicores.
        return {"limit": f"{limit_val}m", "request": f"{request_val}m"}
    # Quantities are strings in the resource model; normalize bare YAML ints.
    return {"limit": str(limit), "request": str(request)}


def section(parent, key, path, errors):
    """Fetch an optional mapping sub-section; None/absent -> {}."""
    value = parent.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        errors.append(err(path, "invalid", f"{path} must be an object"))
        return None
    return value


def build_resource(doc):
    errors = []

    # metadata.name
    metadata = doc.get("metadata")
    name = None
    if isinstance(metadata, dict):
        name = metadata.get("name")
    elif metadata is not None:
        errors.append(err("metadata", "invalid", "metadata must be an object"))
    if name is None or name == "":
        errors.append(err("metadata.name", "required", "metadata.name is required"))
    elif not isinstance(name, str) or not NAME_RE.fullmatch(name):
        errors.append(err("metadata.name", "invalid",
                          "metadata.name must match ^[a-z0-9][a-z0-9-]*[a-z0-9]$"))

    spec_in = doc.get("spec")
    if spec_in is None:
        spec_in = {}
    if not isinstance(spec_in, dict):
        errors.append(err("spec", "invalid", "spec must be an object"))
        return None, errors

    find_forbidden(spec_in, "spec", errors)
    spec = {}

    # instances
    instances = spec_in.get("instances", 1)
    if instances is None:
        instances = 1
    if not is_int(instances) or instances < 1:
        errors.append(err("spec.instances", "invalid",
                          "spec.instances must be a positive integer"))
    spec["instances"] = instances

    # runtime
    if "runtime" in spec_in and spec_in["runtime"] is not None:
        runtime = spec_in["runtime"]
        if not isinstance(runtime, str) or not SEMVER_RE.fullmatch(runtime):
            errors.append(err("spec.runtime", "invalid",
                              "spec.runtime must be a major.minor.patch version"))
        spec["runtime"] = runtime

    # resources
    resources_in = section(spec_in, "resources", "spec.resources", errors)
    resources = {}
    if resources_in is not None:
        memory_in = resources_in.get("memory")
        if memory_in is None:
            resources["memory"] = {"limit": "1Gi", "request": "1Gi"}
        else:
            memory = validate_resource(memory_in, "memory", MEMORY_RE, MEMORY_UNITS, errors)
            if memory is not None:
                resources["memory"] = memory
        cpu_in = resources_in.get("cpu")
        if cpu_in is not None:
            cpu = validate_resource(cpu_in, "cpu", CPU_RE, CPU_UNITS, errors)
            if cpu is not None:
                resources["cpu"] = cpu
    spec["resources"] = resources

    # access.authentication.enabled
    access_in = section(spec_in, "access", "spec.access", errors)
    enabled = True
    if access_in is not None:
        auth_in = section(access_in, "authentication", "spec.access.authentication", errors)
        if auth_in is not None:
            value = auth_in.get("enabled")
            if value is not None:
                if not isinstance(value, bool):
                    errors.append(err("spec.access.authentication.enabled", "invalid",
                                      "spec.access.authentication.enabled must be a boolean"))
                enabled = value
    spec["access"] = {"authentication": {"enabled": enabled}}

    # migration.strategy
    migration_in = section(spec_in, "migration", "spec.migration", errors)
    strategy = "FullStop"
    if migration_in is not None:
        value = migration_in.get("strategy")
        if value is not None:
            if value != "FullStop":
                errors.append(err("spec.migration.strategy", "invalid",
                                  'spec.migration.strategy must be "FullStop"'))
            strategy = value
    spec["migration"] = {"strategy": strategy}

    if errors:
        return None, errors
    return {
        "metadata": {"name": name},
        "spec": spec,
        "status": {"state": "Running"},
    }, []


# -------------------------------------------------------------------- commands

def read_yaml(path):
    import yaml

    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        raise CliError([err("", "parse", f"cannot read file {path}: {exc}")])
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise CliError([err("", "parse", f"invalid YAML: {exc}")])
    if doc is None:
        doc = {}
    if not isinstance(doc, dict):
        raise CliError([err("", "parse", "YAML document must be a mapping")])
    return doc


def cmd_create(args):
    path = None
    i = 0
    while i < len(args):
        if args[i] in ("-f", "--filename") and i + 1 < len(args):
            path = args[i + 1]
            i += 2
        elif args[i].startswith("--filename="):
            path = args[i].split("=", 1)[1]
            i += 1
        else:
            raise CliError([err("", "invalid", f"unexpected argument: {args[i]}")])
    if path is None:
        raise CliError([err("", "invalid", "usage: mesh create -f <path>")])
    doc = read_yaml(path)
    resource, errors = build_resource(doc)
    if errors:
        raise CliError(errors)
    meshes = load_state()
    name = resource["metadata"]["name"]
    if name in meshes:
        raise CliError([err("metadata.name", "duplicate", f"mesh {name!r} already exists")])
    meshes[name] = resource
    save_state(meshes)
    return resource


def single_name(args, op):
    if len(args) != 1:
        raise CliError([err("", "invalid", f"usage: mesh {op} <name>")])
    return args[0]


def not_found(name):
    return CliError([err("metadata.name", "not_found", f"mesh {name!r} not found")])


def cmd_list(args):
    if args:
        raise CliError([err("", "invalid", "usage: mesh list")])
    meshes = load_state()
    return [
        {"name": name, "status": meshes[name].get("status", {"state": "Running"})}
        for name in sorted(meshes)
    ]


def cmd_describe(args):
    name = single_name(args, "describe")
    meshes = load_state()
    if name not in meshes:
        raise not_found(name)
    return meshes[name]


def cmd_delete(args):
    name = single_name(args, "delete")
    meshes = load_state()
    if name not in meshes:
        raise not_found(name)
    del meshes[name]
    save_state(meshes)
    return {"message": f"mesh {name!r} deleted", "metadata": {"name": name}}


COMMANDS = {
    "create": cmd_create,
    "list": cmd_list,
    "describe": cmd_describe,
    "delete": cmd_delete,
}


def main(argv):
    if len(argv) < 2 or argv[0] != "mesh" or argv[1] not in COMMANDS:
        raise CliError([err("", "invalid",
                            "usage: meshctl.py mesh {create -f <path>|list|describe <name>|delete <name>}")])
    return COMMANDS[argv[1]](argv[2:])


def run():
    try:
        emit(main(sys.argv[1:]))
        return 0
    except CliError as exc:
        emit({"errors": exc.errors})
        return 1
    except Exception as exc:  # never leak tracebacks to stderr
        emit({"errors": [err("", "internal", f"unexpected error: {exc}")]})
        return 1


if __name__ == "__main__":
    sys.exit(run())
