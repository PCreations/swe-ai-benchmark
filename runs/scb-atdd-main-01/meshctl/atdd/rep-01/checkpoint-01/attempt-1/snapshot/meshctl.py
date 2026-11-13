"""meshctl: manage mesh resources from YAML specs, printing JSON to stdout."""

import json
import os
import re
import sys
import tempfile
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*[a-z0-9]$")
RUNTIME_RE = re.compile(r"^(0|[0-9]+)\.([0-9]+)\.([0-9]+)$")
MEMORY_RE = re.compile(r"^([0-9]+)(Ki|Mi|Gi|Ti)?$")
CPU_RE = re.compile(r"^([0-9]+)(m)?$")
MEMORY_UNITS = {None: 1, "Ki": 1024, "Mi": 1024**2, "Gi": 1024**3, "Ti": 1024**4}
DEFAULT_MEMORY = "1Gi"


# --------------------------------------------------------------------------
# Output helpers
# --------------------------------------------------------------------------


def emit(obj, code=0):
    sys.stdout.write(json.dumps(obj, indent=2) + "\n")
    sys.stdout.flush()
    return code


def err(field, type_, message):
    return {"field": field, "message": message, "type": type_}


def fail(errors):
    return emit({"errors": errors}, 1)


# --------------------------------------------------------------------------
# Storage
# --------------------------------------------------------------------------


def state_dir():
    override = os.environ.get("MESHCTL_HOME")
    if override:
        return Path(override)
    base = os.environ.get("XDG_DATA_HOME")
    if base:
        return Path(base) / "meshctl"
    return Path.home() / ".local" / "share" / "meshctl"


def state_file():
    return state_dir() / "meshes.json"


def load_state():
    path = state_file()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {}


def save_state(state):
    directory = state_dir()
    directory.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(directory), prefix=".meshes-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2, sort_keys=True)
        os.replace(tmp, state_file())
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------


def find_forbidden(node, path, errors):
    if isinstance(node, dict):
        for key, value in node.items():
            child = f"{path}.{key}"
            if key == "autoScaling":
                errors.append(err(child, "forbidden", f"field '{child}' is forbidden"))
            else:
                find_forbidden(value, child, errors)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            find_forbidden(value, f"{path}[{index}]", errors)


def quantity_text(value):
    """Return the string form of a quantity, or None if it is not scalar text."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return value
    return None


def parse_memory(value):
    text = quantity_text(value)
    if text is None:
        return None, None
    match = MEMORY_RE.match(text)
    if not match:
        return text, None
    return text, int(match.group(1)) * MEMORY_UNITS[match.group(2)]


def parse_cpu(value):
    text = quantity_text(value)
    if text is None:
        return None, None
    match = CPU_RE.match(text)
    if not match:
        return text, None
    number = int(match.group(1))
    return text, number if match.group(2) else number * 1000


def validate_resource(kind, raw, parser, accepted, errors):
    """Validate a memory/cpu block. Returns normalized dict or None."""
    base = f"spec.resources.{kind}"
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        errors.append(err(base, "invalid", f"{base} must be an object"))
        return None
    limit_raw = raw.get("limit")
    request_raw = raw.get("request")
    limit_text = limit_val = None
    ok = True
    if limit_raw is None or limit_raw == "":
        errors.append(err(f"{base}.limit", "required", f"{base}.limit is required"))
        ok = False
    else:
        limit_text, limit_val = parser(limit_raw)
        if limit_val is None:
            errors.append(
                err(f"{base}.limit", "invalid", f"{base}.limit must be {accepted}")
            )
            ok = False
    if request_raw is None:
        request_text, request_val = limit_text, limit_val
    else:
        request_text, request_val = parser(request_raw)
        if request_val is None:
            errors.append(
                err(f"{base}.request", "invalid", f"{base}.request must be {accepted}")
            )
            ok = False
    if not ok:
        return None
    if request_val > limit_val:
        errors.append(
            err(
                f"{base}.request",
                "invalid",
                f"{base}.request ({request_text}) must not exceed limit ({limit_text})",
            )
        )
        return None
    return {"limit": limit_text, "request": request_text}


def build_resource(doc):
    """Validate the document and return (resource, errors)."""
    errors = []

    metadata = doc.get("metadata")
    name = None
    if metadata is not None and not isinstance(metadata, dict):
        errors.append(err("metadata", "invalid", "metadata must be an object"))
        metadata = None
    raw_name = metadata.get("name") if metadata else None
    if raw_name is None or raw_name == "":
        errors.append(err("metadata.name", "required", "metadata.name is required"))
    elif not isinstance(raw_name, str) or not NAME_RE.match(raw_name):
        errors.append(
            err(
                "metadata.name",
                "invalid",
                "metadata.name must match ^[a-z0-9][a-z0-9-]*[a-z0-9]$",
            )
        )
    else:
        name = raw_name

    spec_raw = doc.get("spec")
    if spec_raw is None:
        spec_raw = {}
    if not isinstance(spec_raw, dict):
        errors.append(err("spec", "invalid", "spec must be an object"))
        spec_raw = {}

    find_forbidden(spec_raw, "spec", errors)

    spec = {}

    # instances
    instances = spec_raw.get("instances", 1)
    if (
        isinstance(instances, bool)
        or not isinstance(instances, int)
        or instances < 1
    ):
        errors.append(
            err("spec.instances", "invalid", "spec.instances must be a positive integer")
        )
    else:
        spec["instances"] = instances

    # runtime
    if "runtime" in spec_raw and spec_raw["runtime"] is not None:
        runtime = spec_raw["runtime"]
        if not isinstance(runtime, str) or not RUNTIME_RE.match(runtime):
            errors.append(
                err(
                    "spec.runtime",
                    "invalid",
                    "spec.runtime must be a semantic version major.minor.patch",
                )
            )
        else:
            spec["runtime"] = runtime

    # resources
    resources_raw = spec_raw.get("resources")
    if resources_raw is None:
        resources_raw = {}
    if not isinstance(resources_raw, dict):
        errors.append(err("spec.resources", "invalid", "spec.resources must be an object"))
        resources_raw = {}
    resources = {}
    if "memory" in resources_raw:
        memory = validate_resource(
            "memory",
            resources_raw["memory"],
            parse_memory,
            "a non-negative integer optionally suffixed with Ki, Mi, Gi or Ti",
            errors,
        )
        if memory is not None:
            resources["memory"] = memory
    else:
        resources["memory"] = {"limit": DEFAULT_MEMORY, "request": DEFAULT_MEMORY}
    if "cpu" in resources_raw:
        cpu = validate_resource(
            "cpu",
            resources_raw["cpu"],
            parse_cpu,
            "a non-negative integer optionally suffixed with m",
            errors,
        )
        if cpu is not None:
            resources["cpu"] = cpu
    spec["resources"] = resources

    # access
    access_raw = spec_raw.get("access")
    if access_raw is None:
        access_raw = {}
    enabled = True
    if not isinstance(access_raw, dict):
        errors.append(err("spec.access", "invalid", "spec.access must be an object"))
    else:
        auth_raw = access_raw.get("authentication")
        if auth_raw is None:
            auth_raw = {}
        if not isinstance(auth_raw, dict):
            errors.append(
                err(
                    "spec.access.authentication",
                    "invalid",
                    "spec.access.authentication must be an object",
                )
            )
        else:
            value = auth_raw.get("enabled")
            if value is None:
                enabled = True
            elif isinstance(value, bool):
                enabled = value
            else:
                errors.append(
                    err(
                        "spec.access.authentication.enabled",
                        "invalid",
                        "spec.access.authentication.enabled must be a boolean",
                    )
                )
    spec["access"] = {"authentication": {"enabled": enabled}}

    # migration
    migration_raw = spec_raw.get("migration")
    if migration_raw is None:
        migration_raw = {}
    if not isinstance(migration_raw, dict):
        errors.append(err("spec.migration", "invalid", "spec.migration must be an object"))
    else:
        strategy = migration_raw.get("strategy", "FullStop")
        if strategy is None:
            strategy = "FullStop"
        if strategy != "FullStop":
            errors.append(
                err(
                    "spec.migration.strategy",
                    "invalid",
                    'spec.migration.strategy must be "FullStop"',
                )
            )
    spec["migration"] = {"strategy": "FullStop"}

    if errors:
        return None, errors
    return {
        "metadata": {"name": name},
        "spec": spec,
        "status": {"state": "Running"},
    }, []


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------


def parse_error(message):
    return fail([err("", "parse", message)])


def cmd_create(args):
    path = None
    i = 0
    while i < len(args):
        if args[i] in ("-f", "--file") and i + 1 < len(args):
            path = args[i + 1]
            i += 2
        elif args[i].startswith("--file="):
            path = args[i].split("=", 1)[1]
            i += 1
        else:
            i += 1
    if path is None:
        return parse_error("create requires -f <path>")
    if yaml is None:
        return parse_error("PyYAML is not installed")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        return parse_error(f"cannot read file: {exc}")
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        return parse_error(f"cannot parse YAML: {exc}")
    if not isinstance(doc, dict):
        return parse_error("YAML document must be a mapping")

    resource, errors = build_resource(doc)
    if errors:
        return fail(errors)

    state = load_state()
    name = resource["metadata"]["name"]
    if name in state:
        return fail([err("metadata.name", "duplicate", f"mesh '{name}' already exists")])
    state[name] = resource
    save_state(state)
    return emit(resource)


def not_found(name):
    return fail([err("metadata.name", "not_found", f"mesh '{name}' not found")])


def cmd_list(_args):
    state = load_state()
    items = [
        {"name": name, "status": state[name].get("status", {"state": "Running"})}
        for name in sorted(state)
    ]
    return emit(items)


def cmd_describe(args):
    if not args:
        return fail([err("metadata.name", "required", "mesh name is required")])
    name = args[0]
    state = load_state()
    if name not in state:
        return not_found(name)
    return emit(state[name])


def cmd_delete(args):
    if not args:
        return fail([err("metadata.name", "required", "mesh name is required")])
    name = args[0]
    state = load_state()
    if name not in state:
        return not_found(name)
    del state[name]
    save_state(state)
    return emit({"message": f"mesh '{name}' deleted", "metadata": {"name": name}})


COMMANDS = {
    "create": cmd_create,
    "list": cmd_list,
    "describe": cmd_describe,
    "delete": cmd_delete,
}


def main(argv):
    if len(argv) < 2 or argv[0] != "mesh" or argv[1] not in COMMANDS:
        return fail(
            [
                err(
                    "",
                    "invalid",
                    "usage: meshctl.py mesh <create -f PATH|list|describe NAME|delete NAME>",
                )
            ]
        )
    return COMMANDS[argv[1]](argv[2:])


if __name__ == "__main__":
    try:
        code = main(sys.argv[1:])
    except Exception as exc:  # never write to stderr
        code = emit({"errors": [err("", "invalid", f"internal error: {exc}")]}, 1)
    sys.exit(code)
