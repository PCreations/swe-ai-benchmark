"""meshctl: manage mesh resources from YAML specs, printing JSON to stdout."""

import json
import os
import re
import sys

STATE_ENV = "MESHCTL_STATE_FILE"
DEFAULT_STATE_FILE = ".meshctl-state.json"

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*[a-z0-9]$")
SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
MEMORY_RE = re.compile(r"^(\d+)(Ki|Mi|Gi|Ti)?$")
CPU_RE = re.compile(r"^(\d+)(m)?$")
MEMORY_UNITS = {None: 1, "Ki": 1024, "Mi": 1024**2, "Gi": 1024**3, "Ti": 1024**4}

DEFAULT_MEMORY = "1Gi"
DEFAULT_STRATEGY = "FullStop"
ALLOWED_STRATEGIES = {"FullStop"}


class CommandError(Exception):
    def __init__(self, errors):
        super().__init__("command failed")
        self.errors = errors


def error(field, type_, message):
    return {"field": field, "type": type_, "message": message}


# --------------------------------------------------------------------- storage


def state_path():
    return os.environ.get(STATE_ENV) or os.path.join(os.getcwd(), DEFAULT_STATE_FILE)


def load_state():
    path = state_path()
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    return data if isinstance(data, dict) else {}


def save_state(state):
    path = state_path()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, sort_keys=True)
    os.replace(tmp, path)


# ------------------------------------------------------------------ quantities


def _as_quantity_str(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value) if value >= 0 else None
    if isinstance(value, str):
        return value
    return None


def parse_memory(value):
    s = _as_quantity_str(value)
    if s is None:
        return None
    m = MEMORY_RE.match(s)
    if not m:
        return None
    return int(m.group(1)) * MEMORY_UNITS[m.group(2)]


def parse_cpu(value):
    """Return CPU quantity in millicores."""
    s = _as_quantity_str(value)
    if s is None:
        return None
    m = CPU_RE.match(s)
    if not m:
        return None
    n = int(m.group(1))
    return n if m.group(2) else n * 1000


# ------------------------------------------------------------------ validation


def find_forbidden(node, path, errors):
    if isinstance(node, dict):
        for key, value in node.items():
            child = f"{path}.{key}"
            if key == "autoScaling":
                errors.append(error(child, "forbidden", f"field '{child}' is forbidden"))
            find_forbidden(value, child, errors)
    elif isinstance(node, list):
        for i, item in enumerate(node):
            find_forbidden(item, f"{path}[{i}]", errors)


def _mapping(value):
    return value if isinstance(value, dict) else {}


def build_resource(doc, errors):
    metadata = _mapping(doc.get("metadata"))
    spec_in = _mapping(doc.get("spec"))

    # metadata.name
    name = metadata.get("name")
    if name is None or name == "":
        errors.append(error("metadata.name", "required", "metadata.name is required"))
    elif not isinstance(name, str) or not NAME_RE.match(name):
        errors.append(
            error(
                "metadata.name",
                "invalid",
                "metadata.name must match ^[a-z0-9][a-z0-9-]*[a-z0-9]$",
            )
        )

    find_forbidden(spec_in, "spec", errors)

    spec = {}

    # instances
    instances = spec_in.get("instances", 1)
    if isinstance(instances, bool) or not isinstance(instances, int) or instances < 1:
        errors.append(error("spec.instances", "invalid", "spec.instances must be a positive integer"))
    spec["instances"] = instances

    # runtime
    if "runtime" in spec_in:
        runtime = spec_in["runtime"]
        if not isinstance(runtime, str) or not SEMVER_RE.match(runtime):
            errors.append(
                error("spec.runtime", "invalid", "spec.runtime must be a semantic version major.minor.patch")
            )
        spec["runtime"] = runtime

    # resources
    resources_in = _mapping(spec_in.get("resources"))
    resources = {}
    for kind, parser, default in (
        ("memory", parse_memory, {"limit": DEFAULT_MEMORY}),
        ("cpu", parse_cpu, None),
    ):
        if kind in resources_in and resources_in[kind] is not None:
            obj = resources_in[kind]
        elif default is not None:
            obj = default
        else:
            continue
        obj = _mapping(obj)
        base = f"spec.resources.{kind}"
        limit = obj.get("limit")
        if limit is None or limit == "":
            errors.append(error(f"{base}.limit", "required", f"{base}.limit is required"))
            continue
        request = obj.get("request", limit)
        if request is None:
            request = limit
        limit_v = parser(limit)
        request_v = parser(request)
        if limit_v is None:
            errors.append(error(f"{base}.limit", "invalid", f"invalid {kind} quantity: {limit!r}"))
        if request_v is None:
            errors.append(error(f"{base}.request", "invalid", f"invalid {kind} quantity: {request!r}"))
        if limit_v is not None and request_v is not None and request_v > limit_v:
            errors.append(error(f"{base}.request", "invalid", f"{base}.request must not exceed limit"))
        if kind == "cpu":
            # CPU quantities are normalized to millicores in output.
            if limit_v is not None:
                limit = f"{limit_v}m"
            if request_v is not None:
                request = f"{request_v}m"
        resources[kind] = {"limit": limit, "request": request}
    spec["resources"] = resources

    # access
    auth_in = _mapping(_mapping(spec_in.get("access")).get("authentication"))
    enabled = auth_in.get("enabled", True)
    if enabled is None:
        enabled = True
    if not isinstance(enabled, bool):
        errors.append(
            error("spec.access.authentication.enabled", "invalid", "must be a boolean")
        )
    spec["access"] = {"authentication": {"enabled": enabled}}

    # migration
    migration_in = _mapping(spec_in.get("migration"))
    strategy = migration_in.get("strategy", DEFAULT_STRATEGY)
    if strategy is None:
        strategy = DEFAULT_STRATEGY
    if not isinstance(strategy, str) or strategy not in ALLOWED_STRATEGIES:
        errors.append(
            error("spec.migration.strategy", "invalid", "spec.migration.strategy must be 'FullStop'")
        )
    spec["migration"] = {"strategy": strategy}

    return {"metadata": {"name": name}, "spec": spec, "status": {"state": "Running"}}


# -------------------------------------------------------------------- commands


def load_yaml(path):
    import yaml

    try:
        with open(path, "r", encoding="utf-8") as fh:
            doc = yaml.safe_load(fh)
    except (OSError, UnicodeDecodeError) as exc:
        raise CommandError([error("", "parse", f"cannot read file: {exc}")])
    except yaml.YAMLError as exc:
        raise CommandError([error("", "parse", f"cannot parse YAML: {exc}")])
    if not isinstance(doc, dict):
        raise CommandError([error("", "parse", "document must be a mapping")])
    return doc


def cmd_create(path):
    doc = load_yaml(path)
    errors = []
    resource = build_resource(doc, errors)
    if errors:
        raise CommandError(errors)
    name = resource["metadata"]["name"]
    state = load_state()
    if name in state:
        raise CommandError([error("metadata.name", "duplicate", f"mesh '{name}' already exists")])
    state[name] = resource
    save_state(state)
    return resource


def cmd_list():
    state = load_state()
    return [{"name": n, "status": state[n]["status"]} for n in sorted(state)]


def _get(state, name):
    if name not in state:
        raise CommandError([error("metadata.name", "not_found", f"mesh '{name}' not found")])
    return state[name]


def cmd_describe(name):
    return _get(load_state(), name)


def cmd_delete(name):
    state = load_state()
    _get(state, name)
    del state[name]
    save_state(state)
    return {"message": f"mesh '{name}' deleted", "metadata": {"name": name}}


def usage_error(msg):
    return CommandError([error("", "invalid", msg)])


def dispatch(argv):
    if len(argv) < 2 or argv[0] != "mesh":
        raise usage_error("usage: meshctl.py mesh <create|list|describe|delete> [args]")
    op, args = argv[1], argv[2:]
    if op == "create":
        if len(args) != 2 or args[0] not in ("-f", "--file"):
            raise usage_error("usage: meshctl.py mesh create -f <path>")
        return cmd_create(args[1])
    if op == "list":
        return cmd_list()
    if op in ("describe", "delete"):
        if len(args) != 1:
            raise usage_error(f"usage: meshctl.py mesh {op} <name>")
        return cmd_describe(args[0]) if op == "describe" else cmd_delete(args[0])
    raise usage_error(f"unknown operation: {op}")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    code = 0
    try:
        result = dispatch(argv)
    except CommandError as exc:
        result = {"errors": exc.errors}
        code = 1
    except Exception as exc:  # never leak tracebacks to stderr
        result = {"errors": [error("", "internal", str(exc) or exc.__class__.__name__)]}
        code = 1
    sys.stdout.write(json.dumps(result, indent=2) + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
