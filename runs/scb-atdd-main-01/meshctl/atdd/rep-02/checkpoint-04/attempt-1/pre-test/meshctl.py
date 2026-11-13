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


def load_all():
    """Return the full state: {"meshes": {...}, "vaults": {...}}."""
    path = state_path()
    data = {}
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            data = {}
    if not isinstance(data, dict):
        data = {}
    out = {}
    for key in ("meshes", "vaults"):
        value = data.get(key)
        out[key] = value if isinstance(value, dict) else {}
    return out


def save_all(state):
    path = state_path()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"meshes": state.get("meshes", {}), "vaults": state.get("vaults", {})},
                  fh, indent=2, sort_keys=True)
    os.replace(tmp, path)


def load_state():
    return load_all()["meshes"]


def load_vaults():
    return load_all()["vaults"]


def save_state(meshes):
    state = load_all()
    state["meshes"] = meshes
    save_all(state)


def save_vaults(vaults):
    state = load_all()
    state["vaults"] = vaults
    save_all(state)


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


def default_replication(instances):
    """Majority quorum of the instance count (always within 1..instances)."""
    if _is_int(instances) and instances >= 1:
        return instances // 2 + 1
    return 1


def validate_network(spec, instances, errors):
    network = spec.get("network")
    if network is None:
        network = {}
    if not isinstance(network, dict):
        errors.append(err("spec.network", "invalid", "spec.network must be a mapping"))
        network = {}

    storage = network.get("storage")
    if storage is None:
        storage = {}
    if not isinstance(storage, dict):
        errors.append(err("spec.network.storage", "invalid", "spec.network.storage must be a mapping"))
        storage = {}
    size = storage.get("size")
    if size is None:
        size = "1Gi"
    if parse_memory(size) is None:
        errors.append(err("spec.network.storage.size", "invalid",
                          f"invalid storage size quantity: {size!r}"))
    ephemeral = storage.get("ephemeral")
    if ephemeral is None:
        ephemeral = False
    if not isinstance(ephemeral, bool):
        errors.append(err("spec.network.storage.ephemeral", "invalid",
                          "spec.network.storage.ephemeral must be a boolean"))
    out_storage = {"ephemeral": ephemeral, "size": size}
    class_name = storage.get("className")
    if class_name is not None:
        if not isinstance(class_name, str) or class_name == "":
            errors.append(err("spec.network.storage.className", "invalid",
                              "spec.network.storage.className must be a non-empty string"))
        out_storage["className"] = class_name

    rf = network.get("replicationFactor")
    if rf is None:
        rf = default_replication(instances)
    if not _is_int(rf):
        errors.append(err("spec.network.replicationFactor", "invalid",
                          f"spec.network.replicationFactor must be an integer, got {rf!r}"))
    elif rf < 1:
        errors.append(err("spec.network.replicationFactor", "invalid",
                          f"spec.network.replicationFactor is {rf}, must be at least 1"))
    elif _is_int(instances) and instances > 0 and rf > instances:
        errors.append(err("spec.network.replicationFactor", "invalid",
                          f"spec.network.replicationFactor is {rf}, must not exceed "
                          f"spec.instances ({instances})"))
    return {"replicationFactor": rf, "storage": out_storage}


def validate(doc, allow_zero_instances=False):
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
    if instances is None:
        instances = 1
    min_instances = 0 if allow_zero_instances else 1
    if not _is_int(instances) or instances < min_instances:
        errors.append(err("spec.instances", "invalid",
                          "spec.instances must be a positive integer" if min_instances
                          else "spec.instances must be a non-negative integer"))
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

    out_spec["network"] = validate_network(spec, instances, errors)

    resource = {
        "metadata": {"name": name},
        "spec": out_spec,
        "status": initial_status(instances if _is_int(instances) else 0),
    }
    return resource, errors


# ---------------------------------------------------------------- status

def cond(type_, status="True", message=""):
    return {"type": type_, "status": status, "message": message}


def set_condition(conditions, c):
    out = [x for x in conditions if x.get("type") != c["type"]]
    out.append(c)
    return sorted(out, key=lambda x: x["type"])


def clear_condition(conditions, type_):
    return sorted((x for x in conditions if x.get("type") != type_), key=lambda x: x["type"])


def has_condition(conditions, type_):
    return any(x.get("type") == type_ for x in conditions)


def initial_status(instances):
    return {
        "conditions": [cond("Healthy"), cond("PrechecksPassed")],
        "instances": {"ready": instances, "starting": 0, "stopped": 0},
        "stable": True,
        "state": "Running" if instances > 0 else "Stopped",
    }


def render(mesh):
    """Public view of a stored mesh (hides storage size when ephemeral)."""
    out = json.loads(json.dumps(mesh))
    storage = out.get("spec", {}).get("network", {}).get("storage")
    if isinstance(storage, dict) and storage.get("ephemeral") is True:
        out["spec"]["network"]["storage"] = {"ephemeral": True}
    return out


def deep_merge(base, over):
    """Merge `over` into a copy of `base`; None values keep the stored value."""
    result = dict(base) if isinstance(base, dict) else {}
    for key, value in over.items():
        if value is None:
            continue
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def normalize_stored(mesh):
    """Bring a stored mesh up to the current schema (for older state files)."""
    spec = mesh.setdefault("spec", {})
    if "network" not in spec:
        spec["network"] = validate_network({}, spec.get("instances"), [])
    status = mesh.get("status")
    if not isinstance(status, dict):
        status = {}
    count = spec.get("instances") if _is_int(spec.get("instances")) else 0
    for key, value in initial_status(count).items():
        status.setdefault(key, value)
    mesh["status"] = status
    return mesh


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


def _file_arg(args):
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
    return path


def cmd_create(args):
    doc = read_yaml(_file_arg(args))
    resource, errors = validate(doc)
    if errors:
        raise CliError(errors)
    meshes = load_state()
    name = resource["metadata"]["name"]
    if name in meshes:
        raise CliError([err("metadata.name", "duplicate", f"mesh {name!r} already exists")])
    meshes[name] = resource
    save_state(meshes)
    return render(resource)


def cmd_update(args):
    doc = read_yaml(_file_arg(args))
    metadata = doc.get("metadata")
    name = metadata.get("name") if isinstance(metadata, dict) else None
    if name is None or name == "":
        raise CliError([err("metadata.name", "required", "metadata.name is required")])
    meshes = load_state()
    if not isinstance(name, str) or name not in meshes:
        raise CliError([err("metadata.name", "not_found", f"mesh {name!r} not found")])
    stored = normalize_stored(meshes[name])
    old_spec = stored["spec"]
    old_status = stored["status"]
    old_count = old_spec.get("instances", 0)
    conditions = list(old_status.get("conditions", []))
    stopped = old_count == 0 and has_condition(conditions, "GracefulShutdown")

    upd_spec = doc.get("spec")
    if upd_spec is None:
        upd_spec = {}
    if not isinstance(upd_spec, dict):
        raise CliError([err("spec", "invalid", "spec must be a mapping")])
    upd_spec = json.loads(json.dumps(upd_spec, default=str))

    errors = []
    # immutable fields: keep the stored value for further validation
    upd_net = upd_spec.get("network")
    if isinstance(upd_net, dict) and isinstance(upd_net.get("storage"), dict):
        new_size = upd_net["storage"].get("size")
        old_size = old_spec["network"]["storage"].get("size")
        if new_size is not None and str(new_size) != str(old_size):
            field = "spec.network.storage.size"
            errors.append(err(field, "immutable", f"field '{field}' is immutable after creation"))
            upd_net["storage"]["size"] = old_size

    # resume target when instances is omitted or null on a stopped mesh
    if stopped and upd_spec.get("instances") is None:
        upd_spec["instances"] = old_status.get("desiredInstancesOnResume", 1)

    merged_spec = deep_merge(old_spec, upd_spec)
    resource, verrors = validate({"metadata": {"name": name}, "spec": merged_spec},
                                 allow_zero_instances=True)
    errors.extend(verrors)
    if errors:
        raise CliError(errors)

    new_count = resource["spec"]["instances"]
    status = json.loads(json.dumps(old_status))
    settled = None

    if stopped and new_count > 0:
        # resume
        status.pop("desiredInstancesOnResume", None)
        status.update({
            "conditions": clear_condition(conditions, "GracefulShutdown"),
            "instances": {"ready": 0, "starting": new_count, "stopped": 0},
            "stable": False,
            "state": "Running",
        })
        settled = {"ready": new_count, "starting": 0, "stopped": 0}
    elif old_count > 0 and new_count == 0:
        # stop
        conditions = clear_condition(conditions, "Scaling")
        status.update({
            "conditions": set_condition(conditions, cond("GracefulShutdown")),
            "desiredInstancesOnResume": old_count,
            "instances": {"ready": 0, "starting": 0, "stopped": old_count},
            "stable": True,
            "state": "Stopped",
        })
    elif new_count > old_count:
        status.update({
            "conditions": set_condition(conditions, cond(
                "Scaling", "True", f"scaling up from {old_count} to {new_count} instances")),
            "instances": {"ready": old_count, "starting": new_count - old_count, "stopped": 0},
            "stable": False,
            "state": "Running",
        })
        settled = {"ready": new_count, "starting": 0, "stopped": 0}
    elif new_count < old_count:
        status.update({
            "conditions": set_condition(conditions, cond(
                "Scaling", "True", f"scaling down from {old_count} to {new_count} instances")),
            "instances": {"ready": new_count, "starting": 0, "stopped": 0},
            "stable": False,
            "state": "Running",
        })
        settled = {"ready": new_count, "starting": 0, "stopped": 0}

    response = {"metadata": {"name": name}, "spec": resource["spec"], "status": status}

    # Transient states (Scaling, starting instances) settle before the next read.
    stored_status = json.loads(json.dumps(status))
    if settled is not None:
        stored_status["conditions"] = clear_condition(stored_status["conditions"], "Scaling")
        stored_status["instances"] = settled
        stored_status["stable"] = True
    meshes[name] = {"metadata": {"name": name}, "spec": resource["spec"], "status": stored_status}
    save_state(meshes)
    return render(response)


def cmd_list(_args):
    meshes = load_state()
    return [
        {"name": name, "status": normalize_stored(meshes[name])["status"]}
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
    return render(normalize_stored(meshes[name]))


def cmd_delete(args):
    name = _require_name(args)
    meshes = load_state()
    if name not in meshes:
        raise CliError([err("metadata.name", "not_found", f"mesh {name!r} not found")])
    vaults = load_vaults()
    dependents = sorted(
        vname for vname, v in vaults.items()
        if isinstance(v, dict) and v.get("spec", {}).get("meshRef") == name
    )
    if dependents:
        raise CliError([err(
            "metadata.name", "conflict",
            f"mesh {name!r} cannot be deleted: referenced by vaults: " + ", ".join(dependents),
        )])
    del meshes[name]
    save_state(meshes)
    return {"message": f"mesh {name!r} deleted", "metadata": {"name": name}}


# ---------------------------------------------------------------- vaults

VAULT_POLICIES = ("retain", "recreate")
VAULT_FIELDS = ("meshRef", "vaultName", "updatePolicy", "template", "templateRef")


def _vault_name(doc, errors):
    metadata = doc.get("metadata")
    if metadata is not None and not isinstance(metadata, dict):
        errors.append(err("metadata", "invalid", "metadata must be a mapping"))
    name = metadata.get("name") if isinstance(metadata, dict) else None
    if name is None or name == "":
        errors.append(err("metadata.name", "required", "metadata.name is required"))
        return None
    if not isinstance(name, str) or not NAME_RE.match(name):
        errors.append(err("metadata.name", "invalid",
                          "metadata.name must match ^[a-z0-9][a-z0-9-]*[a-z0-9]$"))
        return None
    return name


def _vault_spec_input(doc, errors):
    spec = doc.get("spec")
    if spec is None:
        return {}
    if not isinstance(spec, dict):
        errors.append(err("spec", "invalid", "spec must be a mapping"))
        return {}
    return spec


def vault_status(meshes, mesh_ref):
    parent = meshes.get(mesh_ref) if isinstance(mesh_ref, str) else None
    if isinstance(parent, dict) and normalize_stored(parent)["status"].get("stable") is True:
        return {"conditions": [cond("Ready")], "state": "Ready"}
    message = (f"parent mesh {mesh_ref!r} is not stable" if parent is not None
               else f"parent mesh {mesh_ref!r} not found")
    return {"conditions": [cond("Ready", "False", message)], "state": "Pending"}


def validate_vault_spec(spec, meshes, errors):
    """Validate a complete (merged/defaulted) vault spec."""
    mesh_ref = spec.get("meshRef")
    if mesh_ref is None or mesh_ref == "":
        errors.append(err("spec.meshRef", "required", "spec.meshRef is required"))
    elif not isinstance(mesh_ref, str):
        errors.append(err("spec.meshRef", "invalid", "spec.meshRef must be a string"))
    elif mesh_ref not in meshes:
        errors.append(err("spec.meshRef", "invalid",
                          f"spec.meshRef references mesh {mesh_ref!r} which does not exist"))

    vault_name = spec.get("vaultName")
    if not isinstance(vault_name, str) or vault_name == "":
        errors.append(err("spec.vaultName", "invalid", "spec.vaultName must be a non-empty string"))

    policy = spec.get("updatePolicy")
    if policy not in VAULT_POLICIES:
        errors.append(err("spec.updatePolicy", "invalid",
                          f"spec.updatePolicy must be one of \"retain\", \"recreate\", got {policy!r}"))

    for key in ("template", "templateRef"):
        if key in spec and not isinstance(spec[key], str):
            errors.append(err(f"spec.{key}", "invalid", f"spec.{key} must be a string"))
    if "template" in spec and "templateRef" in spec:
        errors.append(err("spec.template", "invalid",
                          "at most one of spec.template and spec.templateRef may be set"))


def _check_pair(vaults, name, spec, errors):
    for other_name, other in vaults.items():
        if other_name == name or not isinstance(other, dict):
            continue
        o = other.get("spec", {})
        if o.get("meshRef") == spec.get("meshRef") and o.get("vaultName") == spec.get("vaultName"):
            errors.append(err(
                "spec.vaultName", "duplicate",
                f"vault {spec.get('vaultName')!r} already exists in mesh {spec.get('meshRef')!r} "
                f"(vault {other_name!r})",
            ))
            return


def cmd_vault_create(args):
    doc = read_yaml(_file_arg(args))
    errors = []
    name = _vault_name(doc, errors)
    raw = _vault_spec_input(doc, errors)
    state = load_all()
    meshes, vaults = state["meshes"], state["vaults"]

    spec = {}
    for key in VAULT_FIELDS:
        if raw.get(key) is not None:
            spec[key] = raw[key]
    spec.setdefault("updatePolicy", "retain")
    if "vaultName" in spec or name is not None:
        spec.setdefault("vaultName", name)
        validate_vault_spec(spec, meshes, errors)
    else:
        # metadata.name error already reported; don't also flag the derived vaultName
        validate_vault_spec(dict(spec, vaultName="-"), meshes, errors)

    if name is not None and name in vaults:
        errors.append(err("metadata.name", "duplicate", f"vault {name!r} already exists"))
    if not errors:
        _check_pair(vaults, name, spec, errors)
    if errors:
        raise CliError(errors)

    resource = {"metadata": {"name": name}, "spec": spec,
                "status": vault_status(meshes, spec["meshRef"])}
    vaults[name] = resource
    save_all(state)
    return resource


def cmd_vault_update(args):
    doc = read_yaml(_file_arg(args))
    errors = []
    name = _vault_name(doc, errors)
    if name is None:
        raise CliError(errors)
    state = load_all()
    meshes, vaults = state["meshes"], state["vaults"]
    if name not in vaults:
        raise CliError([err("metadata.name", "not_found", f"vault {name!r} not found")])
    stored = vaults[name]
    old_spec = stored.get("spec", {})
    raw = _vault_spec_input(doc, errors)

    spec = dict(old_spec)
    for key in VAULT_FIELDS:
        value = raw.get(key)
        if value is None:
            continue
        if key in ("meshRef", "vaultName") and value != old_spec.get(key):
            errors.append(err(f"spec.{key}", "immutable",
                              f"field 'spec.{key}' is immutable after creation"))
            continue
        spec[key] = value
    validate_vault_spec(spec, meshes, errors)
    if not errors:
        _check_pair(vaults, name, spec, errors)
    if errors:
        raise CliError(errors)

    resource = {"metadata": {"name": name}, "spec": spec,
                "status": vault_status(meshes, spec["meshRef"])}
    vaults[name] = resource
    save_all(state)
    return resource


def cmd_vault_list(_args):
    vaults = load_vaults()
    return [{"name": n, "status": vaults[n].get("status", {})} for n in sorted(vaults)]


def _require_vault_name(args):
    if not args:
        raise CliError([err("metadata.name", "required", "vault name is required")])
    return args[0]


def cmd_vault_describe(args):
    name = _require_vault_name(args)
    vaults = load_vaults()
    if name not in vaults:
        raise CliError([err("metadata.name", "not_found", f"vault {name!r} not found")])
    return vaults[name]


def cmd_vault_delete(args):
    name = _require_vault_name(args)
    state = load_all()
    if name not in state["vaults"]:
        raise CliError([err("metadata.name", "not_found", f"vault {name!r} not found")])
    del state["vaults"][name]
    save_all(state)
    return {"message": f"vault {name!r} deleted", "metadata": {"name": name}}


COMMANDS = {
    "create": cmd_create,
    "update": cmd_update,
    "list": cmd_list,
    "describe": cmd_describe,
    "delete": cmd_delete,
}

VAULT_COMMANDS = {
    "create": cmd_vault_create,
    "update": cmd_vault_update,
    "list": cmd_vault_list,
    "describe": cmd_vault_describe,
    "delete": cmd_vault_delete,
}

KINDS = {"mesh": COMMANDS, "vault": VAULT_COMMANDS}


def main(argv):
    try:
        kind = argv[0] if argv else None
        if kind not in KINDS or len(argv) < 2 or argv[1] not in KINDS[kind]:
            label = kind if kind in KINDS else "<mesh|vault>"
            raise CliError([err("", "invalid",
                                f"usage: meshctl.py {label} <create -f PATH|update -f PATH|list|describe NAME|delete NAME>")])
        emit(KINDS[kind][argv[1]](argv[2:]))
        return 0
    except CliError as exc:
        emit({"errors": exc.errors})
        return 1
    except Exception as exc:  # never write to stderr
        emit({"errors": [err("", "invalid", f"internal error: {exc}")]})
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
