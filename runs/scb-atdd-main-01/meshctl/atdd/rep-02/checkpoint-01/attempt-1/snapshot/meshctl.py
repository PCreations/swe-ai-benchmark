"""meshctl: manage mesh resources from YAML specs, printing JSON to stdout."""

import json
import os
import re
import sys

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*[a-z0-9]$")
SEMVER_RE = re.compile(r"^(0|[0-9]+)\.([0-9]+)\.([0-9]+)$")
MEMORY_RE = re.compile(r"^([0-9]+)(Ki|Mi|Gi|Ti)?$")
CPU_RE = re.compile(r"^([0-9]+)(m)?$")
MEMORY_UNITS = {None: 1, "Ki": 1024, "Mi": 1024 ** 2, "Gi": 1024 ** 3, "Ti": 1024 ** 4}
STATE_FILE_ENV = "MESHCTL_STATE"
DEFAULT_STATE_FILE = ".meshctl-state.json"


class CliError(Exception):
    def __init__(self, errors):
        super().__init__("cli error")
        self.errors = errors


def err(field, type_, message):
    return {"field": field, "message": message, "type": type_}


def emit(data):
    sys.stdout.write(json.dumps(data, indent=2) + "\n")
    sys.stdout.flush()


# ---------------------------------------------------------------- storage

def state_path():
    return os.environ.get(STATE_FILE_ENV) or os.path.join(os.getcwd(), DEFAULT_STATE_FILE)


def load_state():
    path = state_path()
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    meshes = data.get("meshes") if isinstance(data, dict) else None
    return meshes if isinstance(meshes, dict) else {}


def save_state(meshes):
    path = state_path()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"meshes": meshes}, fh, indent=2, sort_keys=True)
    os.replace(tmp, path)


# ---------------------------------------------------------------- quantities

def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def parse_memory(value):
    """Return the quantity in bytes, or None if invalid."""
    if _is_int(value):
        return value if value >= 0 else None
    if not isinstance(value, str):
        return None
    m = MEMORY_RE.match(value)
    if not m:
        return None
    return int(m.group(1)) * MEMORY_UNITS[m.group(2)]


def parse_cpu(value):
    """Return the quantity in millicores, or None if invalid."""
    if _is_int(value):
        return value * 1000 if value >= 0 else None
    if not isinstance(value, str):
        return None
    m = CPU_RE.match(value)
    if not m:
        return None
    n = int(m.group(1))
    return n if m.group(2) else n * 1000


# ---------------------------------------------------------------- validation

def find_forbidden(node, path, errors):
    if isinstance(node, dict):
        for key, value in node.items():
            child = f"{path}.{key}"
            if key == "autoScaling":
                errors.append(err(child, "forbidden", "autoScaling is not allowed"))
            find_forbidden(value, child, errors)
    elif isinstance(node, list):
        for i, item in enumerate(node):
            find_forbidden(item, f"{path}[{i}]", errors)


def validate_resource(res, path, kind, parser, errors, default=None):
    """Validate a memory/cpu block. Returns normalized dict or None."""
    if res is None:
        return dict(default) if default else None
    if not isinstance(res, dict):
        errors.append(err(path, "invalid", f"{kind} must be an object with limit and request"))
        return None
    limit = res.get("limit")
    request = res.get("request")
    limit_val = request_val = None
    ok = True
    if limit is None or limit == "":
        errors.append(err(f"{path}.limit", "required", f"{kind} limit is required"))
        ok = False
    else:
        limit_val = parser(limit)
        if limit_val is None:
            errors.append(err(f"{path}.limit", "invalid", f"invalid {kind} quantity: {limit!r}"))
            ok = False
    if request is None:
        request = limit
        request_val = limit_val
    else:
        request_val = parser(request)
        if request_val is None:
            errors.append(err(f"{path}.request", "invalid", f"invalid {kind} quantity: {request!r}"))
            ok = False
    if ok and request_val > limit_val:
        errors.append(err(f"{path}.request", "invalid", f"{kind} request must not exceed limit"))
        ok = False
    if not ok:
        return None
    return {"limit": limit, "request": request}


def validate(doc):
    """Validate a parsed document; returns (resource, errors)."""
    errors = []

    metadata = doc.get("metadata")
    name = metadata.get("name") if isinstance(metadata, dict) else None
    if metadata is not None and not isinstance(metadata, dict):
        errors.append(err("metadata", "invalid", "metadata must be a mapping"))
    if name is None or name == "":
        errors.append(err("metadata.name", "required", "metadata.name is required"))
    elif not isinstance(name, str) or not NAME_RE.match(name):
        errors.append(err(
            "metadata.name", "invalid",
            "metadata.name must match ^[a-z0-9][a-z0-9-]*[a-z0-9]$",
        ))

    spec = doc.get("spec")
    if spec is None:
        spec = {}
    if not isinstance(spec, dict):
        errors.append(err("spec", "invalid", "spec must be a mapping"))
        spec = {}

    find_forbidden(spec, "spec", errors)

    out_spec = {}

    instances = spec.get("instances", 1)
    if not _is_int(instances) or instances < 1:
        errors.append(err("spec.instances", "invalid", "spec.instances must be a positive integer"))
    out_spec["instances"] = instances

    if "runtime" in spec:
        runtime = spec["runtime"]
        if not isinstance(runtime, str) or not SEMVER_RE.match(runtime):
            errors.append(err("spec.runtime", "invalid", "spec.runtime must be major.minor.patch"))
        out_spec["runtime"] = runtime

    resources = spec.get("resources")
    if resources is None:
        resources = {}
    if not isinstance(resources, dict):
        errors.append(err("spec.resources", "invalid", "spec.resources must be a mapping"))
        resources = {}
    out_res = {}
    mem = validate_resource(
        resources.get("memory"), "spec.resources.memory", "memory", parse_memory, errors,
        default={"limit": "1Gi", "request": "1Gi"},
    )
    if mem is not None:
        out_res["memory"] = mem
    if resources.get("cpu") is not None:
        cpu = validate_resource(resources.get("cpu"), "spec.resources.cpu", "cpu", parse_cpu, errors)
        if cpu is not None:
            out_res["cpu"] = cpu
    out_spec["resources"] = out_res

    access = spec.get("access")
    if access is None:
        access = {}
    enabled = True
    if not isinstance(access, dict):
        errors.append(err("spec.access", "invalid", "spec.access must be a mapping"))
    else:
        auth = access.get("authentication")
        if auth is None:
            auth = {}
        if not isinstance(auth, dict):
            errors.append(err("spec.access.authentication", "invalid",
                              "spec.access.authentication must be a mapping"))
        else:
            enabled = auth.get("enabled", True)
            if enabled is None:
                enabled = True
            if not isinstance(enabled, bool):
                errors.append(err("spec.access.authentication.enabled", "invalid",
                                  "spec.access.authentication.enabled must be a boolean"))
    out_spec["access"] = {"authentication": {"enabled": enabled}}

    migration = spec.get("migration")
    if migration is None:
        migration = {}
    strategy = "FullStop"
    if not isinstance(migration, dict):
        errors.append(err("spec.migration", "invalid", "spec.migration must be a mapping"))
    else:
        strategy = migration.get("strategy", "FullStop")
        if strategy is None:
            strategy = "FullStop"
        if strategy != "FullStop":
            errors.append(err("spec.migration.strategy", "invalid",
                              "spec.migration.strategy must be \"FullStop\""))
    out_spec["migration"] = {"strategy": strategy}

    resource = {
        "metadata": {"name": name},
        "spec": out_spec,
        "status": {"state": "Running"},
    }
    return resource, errors


# ---------------------------------------------------------------- commands

def read_yaml(path):
    try:
        import yaml
    except ImportError:
        raise CliError([err("", "parse", "PyYAML is not installed")])
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        raise CliError([err("", "parse", f"cannot read file: {exc}")])
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise CliError([err("", "parse", f"invalid YAML: {exc}")])
    except Exception as exc:  # pragma: no cover - defensive
        raise CliError([err("", "parse", f"invalid YAML: {exc}")])
    if not isinstance(doc, dict):
        raise CliError([err("", "parse", "YAML document must be a mapping")])
    return doc


def cmd_create(args):
    path = None
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-f", "--file") and i + 1 < len(args):
            path = args[i + 1]
            i += 2
            continue
        if a.startswith("--file="):
            path = a.split("=", 1)[1]
        i += 1
    if path is None:
        raise CliError([err("", "parse", "missing required -f <path>")])
    doc = read_yaml(path)
    resource, errors = validate(doc)
    if errors:
        raise CliError(errors)
    meshes = load_state()
    name = resource["metadata"]["name"]
    if name in meshes:
        raise CliError([err("metadata.name", "duplicate", f"mesh {name!r} already exists")])
    meshes[name] = resource
    save_state(meshes)
    return resource


def cmd_list(_args):
    meshes = load_state()
    return [
        {"name": name, "status": meshes[name].get("status", {"state": "Running"})}
        for name in sorted(meshes)
    ]


def _require_name(args):
    if not args:
        raise CliError([err("metadata.name", "required", "mesh name is required")])
    return args[0]


def cmd_describe(args):
    name = _require_name(args)
    meshes = load_state()
    if name not in meshes:
        raise CliError([err("metadata.name", "not_found", f"mesh {name!r} not found")])
    return meshes[name]


def cmd_delete(args):
    name = _require_name(args)
    meshes = load_state()
    if name not in meshes:
        raise CliError([err("metadata.name", "not_found", f"mesh {name!r} not found")])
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
    try:
        if len(argv) < 2 or argv[0] != "mesh" or argv[1] not in COMMANDS:
            raise CliError([err("", "invalid",
                                "usage: meshctl.py mesh <create -f PATH|list|describe NAME|delete NAME>")])
        emit(COMMANDS[argv[1]](argv[2:]))
        return 0
    except CliError as exc:
        emit({"errors": exc.errors})
        return 1
    except Exception as exc:  # never write to stderr
        emit({"errors": [err("", "invalid", f"internal error: {exc}")]})
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
