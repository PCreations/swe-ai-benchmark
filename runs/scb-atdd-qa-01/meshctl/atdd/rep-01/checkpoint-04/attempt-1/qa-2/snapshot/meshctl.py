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


KINDS = ("meshes", "vaults")


def load_store():
    """Return the whole persisted store: {"meshes": {...}, "vaults": {...}}."""
    path = state_path()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    return {kind: data[kind] if isinstance(data.get(kind), dict) else {} for kind in KINDS}


def load_state():
    return load_store()["meshes"]


def save_state(meshes):
    store = load_store()
    store["meshes"] = meshes
    save_store(store)


def save_store(store):
    path = state_path()
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".meshes-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({kind: store.get(kind, {}) for kind in KINDS}, fh,
                      indent=2, sort_keys=True)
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


DEFAULT_STORAGE_SIZE = "1Gi"
MAX_DEFAULT_REPLICATION = 2


def default_replication(instances):
    """Computed default for spec.network.replicationFactor."""
    return max(1, min(instances, MAX_DEFAULT_REPLICATION))


def validate_name(doc, errors):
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
    return name


DIGEST_ALGORITHMS = ("SHA-256", "SHA-384", "SHA-512")
ENCRYPTION_SOURCES = ("None", "Secret", "Service")
CLIENT_MODES = ("None", "Authenticate", "Validate")


def _bool_field(parent, key, default, path, errors):
    value = parent.get(key)
    if value is None:
        return default
    if not isinstance(value, bool):
        errors.append(err(path, "invalid", f"{path} must be a boolean"))
    return value


def _present(value):
    return value is not None


def validate_access(access_in, errors):
    """Validate spec.access; return the normalized section with defaults."""
    access = {}
    base = "spec.access"

    # authentication
    auth_in = section(access_in, "authentication", f"{base}.authentication", errors) or {}
    auth_enabled = _bool_field(auth_in, "enabled", True,
                               f"{base}.authentication.enabled", errors)
    algo = auth_in.get("digestAlgorithm")
    algo_path = f"{base}.authentication.digestAlgorithm"
    cred = access_in.get("credentialRef")
    if auth_enabled is False:
        auth = {"enabled": False}
        if _present(algo):
            errors.append(err(algo_path, "forbidden",
                              "digestAlgorithm is forbidden when authentication is disabled"))
        if _present(cred):
            errors.append(err(f"{base}.credentialRef", "forbidden",
                              "credentialRef is forbidden when authentication is disabled"))
    else:
        if algo is None:
            algo = "SHA-256"
        elif not isinstance(algo, str) or algo not in DIGEST_ALGORITHMS:
            errors.append(err(algo_path, "invalid",
                              f"digestAlgorithm must be one of {', '.join(DIGEST_ALGORITHMS)}"))
        auth = {"enabled": auth_enabled, "digestAlgorithm": algo}
    access["authentication"] = auth
    if _present(cred):
        access["credentialRef"] = cred

    # permissions
    perm_in = section(access_in, "permissions", f"{base}.permissions", errors) or {}
    perm_enabled = _bool_field(perm_in, "enabled", False,
                               f"{base}.permissions.enabled", errors)
    perms = {"enabled": perm_enabled}
    if perm_enabled is True:
        roles_path = f"{base}.permissions.roles"
        roles = perm_in.get("roles")
        if roles is None or (isinstance(roles, list) and not roles):
            errors.append(err(roles_path, "required",
                              "at least one role is required when permissions are enabled"))
        elif not isinstance(roles, list):
            errors.append(err(roles_path, "invalid", "roles must be an array"))
        else:
            seen = set()
            dup = False
            for i, role in enumerate(roles):
                rpath = f"{roles_path}[{i}]"
                if not isinstance(role, dict):
                    errors.append(err(rpath, "invalid", "role must be an object"))
                    continue
                name = role.get("name")
                if name is None or name == "":
                    errors.append(err(f"{rpath}.name", "required", "role name is required"))
                elif not isinstance(name, str):
                    errors.append(err(f"{rpath}.name", "invalid",
                                      "role name must be a string"))
                else:
                    if name in seen:
                        dup = True
                    seen.add(name)
                rperms = role.get("permissions")
                if rperms is None or (isinstance(rperms, list) and not rperms):
                    errors.append(err(f"{rpath}.permissions", "required",
                                      "role permissions are required"))
                elif not isinstance(rperms, list) or not all(
                        isinstance(p, str) and p for p in rperms):
                    errors.append(err(f"{rpath}.permissions", "invalid",
                                      "role permissions must be non-empty strings"))
            if dup:
                errors.append(err(roles_path, "duplicate", "role names must be unique"))
        if roles is not None:
            perms["roles"] = roles
    access["permissions"] = perms

    # encryption
    enc_in = section(access_in, "encryption", f"{base}.encryption", errors) or {}
    epath = f"{base}.encryption"
    source = enc_in.get("source")
    if source is None:
        source = "None"
    source_ok = isinstance(source, str) and source in ENCRYPTION_SOURCES
    if not source_ok:
        errors.append(err(f"{epath}.source", "invalid",
                          f"source must be one of {', '.join(ENCRYPTION_SOURCES)}"))
    enc = {"source": source}
    for key, wanted in (("certRef", "Secret"), ("certServiceRef", "Service")):
        value = enc_in.get(key)
        if source_ok:
            if source == wanted and not _present(value):
                errors.append(err(f"{epath}.{key}", "required",
                                  f"{key} is required when source is {wanted!r}"))
            elif source != wanted and _present(value):
                errors.append(err(f"{epath}.{key}", "forbidden",
                                  f"{key} is forbidden when source is {source!r}"))
        if _present(value):
            enc[key] = value
    mode = enc_in.get("clientMode")
    if mode is None:
        mode = "None"
    if not isinstance(mode, str) or mode not in CLIENT_MODES:
        errors.append(err(f"{epath}.clientMode", "invalid",
                          f"clientMode must be one of {', '.join(CLIENT_MODES)}"))
    elif source_ok and source == "None" and mode != "None":
        errors.append(err(f"{epath}.clientMode", "invalid",
                          f"clientMode {mode!r} requires an encryption source"))
    enc["clientMode"] = mode
    access["encryption"] = enc
    return access


def validate_spec(spec_in, errors, creating):
    """Validate a (create or merged-update) spec; return the normalized spec.

    On create, omitted fields receive defaults. On update the spec passed in
    is already merged with the stored one, so defaults never re-fire there.
    """
    find_forbidden(spec_in, "spec", errors)
    spec = {}

    # instances
    instances = spec_in.get("instances")
    if instances is None:
        instances = 1
    min_instances = 1 if creating else 0
    instances_ok = is_int(instances) and instances >= min_instances
    if not instances_ok:
        if creating:
            msg = "spec.instances must be a positive integer"
        else:
            msg = "spec.instances must be a non-negative integer"
        errors.append(err("spec.instances", "invalid", msg))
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

    access_in = section(spec_in, "access", "spec.access", errors)
    spec["access"] = validate_access(access_in if access_in is not None else {}, errors)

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

    # network
    network_in = section(spec_in, "network", "spec.network", errors)
    network = {}
    if network_in is not None:
        storage_in = section(network_in, "storage", "spec.network.storage", errors)
        storage = {}
        if storage_in is not None:
            size = storage_in.get("size")
            if size is None:
                size = DEFAULT_STORAGE_SIZE
            if parse_quantity(size, MEMORY_RE, MEMORY_UNITS) is None:
                errors.append(err("spec.network.storage.size", "invalid",
                                  f"invalid storage size quantity: {size!r}"))
            else:
                size = str(size)
            storage["size"] = size
            ephemeral = storage_in.get("ephemeral")
            if ephemeral is None:
                ephemeral = False
            if not isinstance(ephemeral, bool):
                errors.append(err("spec.network.storage.ephemeral", "invalid",
                                  "spec.network.storage.ephemeral must be a boolean"))
            storage["ephemeral"] = ephemeral
            class_name = storage_in.get("className")
            if class_name is not None:
                if not isinstance(class_name, str) or class_name == "":
                    errors.append(err("spec.network.storage.className", "invalid",
                                      "spec.network.storage.className must be a non-empty string"))
                storage["className"] = class_name
        network["storage"] = storage

        rf = network_in.get("replicationFactor")
        if rf is None:
            rf = default_replication(instances) if instances_ok else 1
        if not is_int(rf) or rf < 1:
            errors.append(err("spec.network.replicationFactor", "invalid",
                              f"spec.network.replicationFactor must be an integer of at "
                              f"least 1, got {rf!r}"))
        elif instances_ok and instances > 0 and rf > instances:
            errors.append(err("spec.network.replicationFactor", "invalid",
                              f"spec.network.replicationFactor {rf} exceeds "
                              f"spec.instances {instances}"))
        network["replicationFactor"] = rf
    spec["network"] = network
    return spec


def condition(type_, message=""):
    return {"type": type_, "status": "True", "message": message}


def set_condition(status, cond):
    conds = [c for c in status.get("conditions", []) if c["type"] != cond["type"]]
    conds.append(cond)
    status["conditions"] = sorted(conds, key=lambda c: c["type"])


def clear_condition(status, type_):
    status["conditions"] = [c for c in status.get("conditions", []) if c["type"] != type_]


def has_condition(status, type_):
    return any(c["type"] == type_ for c in status.get("conditions", []))


def build_resource(doc):
    errors = []
    name = validate_name(doc, errors)
    spec_in = doc.get("spec")
    if spec_in is None:
        spec_in = {}
    if not isinstance(spec_in, dict):
        errors.append(err("spec", "invalid", "spec must be an object"))
        return None, errors
    spec = validate_spec(spec_in, errors, creating=True)
    if errors:
        return None, errors
    n = spec["instances"]
    status = {
        "state": "Running",
        "stable": True,
        "instances": {"ready": n, "starting": 0, "stopped": 0},
        "conditions": [condition("Healthy"), condition("PrechecksPassed")],
    }
    resource = {"metadata": {"name": name}, "spec": spec, "status": status}
    record_defaults(resource, spec_in)
    return resource, []


def _input_algorithm(spec_in):
    access = spec_in.get("access") if isinstance(spec_in, dict) else None
    auth = access.get("authentication") if isinstance(access, dict) else None
    return auth.get("digestAlgorithm") if isinstance(auth, dict) else None


def record_defaults(resource, spec_in, previous=None):
    """Remember which access values were filled in by defaults (not user-set)."""
    auth = resource["spec"].get("access", {}).get("authentication", {})
    if "digestAlgorithm" not in auth:
        defaulted = False
    elif _input_algorithm(spec_in) is not None:
        defaulted = False
    elif previous is not None:
        defaulted = previous
    else:
        defaulted = True
    resource["defaults"] = {"digestAlgorithm": defaulted}


# ---------------------------------------------------------------- rendering

def render(resource):
    """Return the external view of a stored resource."""
    out = json.loads(json.dumps(resource))
    out.pop("internal", None)
    out.pop("defaults", None)
    network = out["spec"].get("network")
    if isinstance(network, dict) and isinstance(network.get("storage"), dict):
        storage = network["storage"]
        if storage.get("ephemeral") is True:
            network["storage"] = {"ephemeral": True}
        else:
            view = {"ephemeral": False, "size": storage.get("size")}
            if "className" in storage:
                view["className"] = storage["className"]
            network["storage"] = view
    return out


def settle(resource):
    """Complete a pending transient transition; return True if changed."""
    internal = resource.get("internal") or {}
    if not internal.get("pending"):
        return False
    status = resource["status"]
    n = resource["spec"]["instances"]
    if n > 0:
        status["instances"] = {"ready": n, "starting": 0, "stopped": 0}
    clear_condition(status, "Scaling")
    status["stable"] = True
    resource.pop("internal", None)
    return True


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


def file_arg(args, op, kind="mesh"):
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
        raise CliError([err("", "invalid", f"usage: {kind} {op} -f <path>")])
    return path


def cmd_create(args):
    doc = read_yaml(file_arg(args, "create"))
    resource, errors = build_resource(doc)
    if errors:
        raise CliError(errors)
    meshes = load_state()
    name = resource["metadata"]["name"]
    if name in meshes:
        raise CliError([err("metadata.name", "duplicate", f"mesh {name!r} already exists")])
    meshes[name] = resource
    save_state(meshes)
    return render(resource)


def deep_merge(base, patch):
    """Merge patch onto base: dicts field by field, leaves replace, null keeps."""
    if not isinstance(base, dict) or not isinstance(patch, dict):
        return patch
    out = dict(base)
    for key, value in patch.items():
        if value is None:
            continue
        if key in out and isinstance(out[key], dict) and isinstance(value, dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def algorithm_defaulted(stored):
    defaults = stored.get("defaults")
    if isinstance(defaults, dict) and "digestAlgorithm" in defaults:
        return bool(defaults["digestAlgorithm"])
    # Legacy state without tracking: treat the default value as defaulted.
    auth = stored["spec"].get("access", {}).get("authentication", {})
    return auth.get("digestAlgorithm") == "SHA-256"


def drop_defaulted_access(merged, stored, spec_in):
    """Remove a defaulted digestAlgorithm when an update disables authentication.

    Only values that were filled in by defaults are dropped; every value the
    user explicitly set (stored or sent) is kept so the merged state is fully
    revalidated.
    """
    m_access = merged.get("access")
    if not isinstance(m_access, dict):
        return
    m_auth = m_access.get("authentication")
    if not (isinstance(m_auth, dict) and m_auth.get("enabled") is False):
        return
    # When the merged state still carries a credentialRef the update is
    # rejected anyway; the stored state (including the stored digestAlgorithm,
    # even a defaulted one) is then revalidated and reported as is.
    if m_access.get("credentialRef") is not None:
        return
    if _input_algorithm(spec_in) is None and algorithm_defaulted(stored):
        m_access["authentication"] = {k: v for k, v in m_auth.items()
                                      if k != "digestAlgorithm"}


def cmd_update(args):
    doc = read_yaml(file_arg(args, "update"))
    errors = []
    name = validate_name(doc, errors)
    if errors:
        raise CliError(errors)
    meshes = load_state()
    if name not in meshes:
        raise not_found(name)
    stored = meshes[name]
    settle(stored)
    old_spec = stored["spec"]
    status = stored["status"]
    old_n = old_spec["instances"]
    stopped = has_condition(status, "GracefulShutdown")

    spec_in = doc.get("spec")
    if spec_in is None:
        spec_in = {}
    if not isinstance(spec_in, dict):
        raise CliError([err("spec", "invalid", "spec must be an object")])

    merged = deep_merge(old_spec, spec_in)
    old_auth = old_spec.get("access", {}).get("authentication", {})
    was_defaulted = ("digestAlgorithm" not in old_auth) or algorithm_defaulted(stored)
    drop_defaulted_access(merged, stored, spec_in)
    resume_from_null = False
    # Resume from a stopped state with the stored desired count only when
    # spec.instances is explicitly null or the update carries no spec at all.
    # An update that changes other fields keeps the mesh stopped.
    explicit_null = "instances" in spec_in and spec_in["instances"] is None
    no_spec = doc.get("spec") is None
    if stopped and (explicit_null or no_spec):
        merged["instances"] = status.get("desiredInstancesOnResume", old_n) or 1
        resume_from_null = True

    # Immutable: storage size.
    new_storage = ((spec_in.get("network") or {}) if isinstance(spec_in.get("network"), dict)
                   else {})
    new_storage = new_storage.get("storage") if isinstance(new_storage, dict) else None
    if isinstance(new_storage, dict) and new_storage.get("size") is not None:
        new_size = new_storage["size"]
        old_size = old_spec.get("network", {}).get("storage", {}).get("size",
                                                                      DEFAULT_STORAGE_SIZE)
        new_val = parse_quantity(new_size, MEMORY_RE, MEMORY_UNITS)
        if new_val is not None and new_val != parse_quantity(old_size, MEMORY_RE, MEMORY_UNITS):
            errors.append(err("spec.network.storage.size", "immutable",
                              "field 'spec.network.storage.size' is immutable after creation"))
            # Keep the stored value so it is not also reported as something else.
            merged["network"]["storage"]["size"] = old_size

    spec = validate_spec(merged, errors, creating=False)
    if errors:
        raise CliError(errors)

    new_n = spec["instances"]
    if stopped and (new_n > 0 or resume_from_null):
        # Resume.
        clear_condition(status, "GracefulShutdown")
        status.pop("desiredInstancesOnResume", None)
        status["state"] = "Running"
        status["instances"] = {"ready": 0, "starting": new_n, "stopped": 0}
        status["stable"] = False
        stored["internal"] = {"pending": True, "kind": "resume"}
    elif not stopped and old_n > 0 and new_n == 0:
        # Stop.
        set_condition(status, condition("GracefulShutdown"))
        status["desiredInstancesOnResume"] = old_n
        status["state"] = "Stopped"
        status["instances"] = {"ready": 0, "starting": 0, "stopped": old_n}
        status["stable"] = False
        stored["internal"] = {"pending": True}
    elif new_n > old_n:
        set_condition(status, condition(
            "Scaling", f"scaling up from {old_n} to {new_n} instances"))
        status["instances"] = {"ready": old_n, "starting": new_n - old_n, "stopped": 0}
        status["stable"] = False
        stored["internal"] = {"pending": True}
    elif 0 < new_n < old_n:
        set_condition(status, condition(
            "Scaling", f"scaling down from {old_n} to {new_n} instances"))
        status["instances"] = {"ready": new_n, "starting": 0, "stopped": 0}
        status["stable"] = False
        stored["internal"] = {"pending": True}

    stored["spec"] = spec
    record_defaults(stored, spec_in, previous=was_defaulted)
    meshes[name] = stored
    save_state(meshes)
    return render(stored)


def single_name(args, op, kind="mesh"):
    if len(args) != 1:
        raise CliError([err("", "invalid", f"usage: {kind} {op} <name>")])
    return args[0]


def not_found(name, kind="mesh"):
    return CliError([err("metadata.name", "not_found", f"{kind} {name!r} not found")])


def cmd_list(args):
    if args:
        raise CliError([err("", "invalid", "usage: mesh list")])
    meshes = load_state()
    return [
        {"name": name, "status": {"state": meshes[name].get("status", {}).get("state",
                                                                            "Running")}}
        for name in sorted(meshes)
    ]


def cmd_describe(args):
    name = single_name(args, "describe")
    meshes = load_state()
    if name not in meshes:
        raise not_found(name)
    resource = meshes[name]
    if settle(resource):
        save_state(meshes)
    return render(resource)


def cmd_delete(args):
    name = single_name(args, "delete")
    store = load_store()
    meshes = store["meshes"]
    if name not in meshes:
        raise not_found(name)
    dependents = sorted(vname for vname, vault in store["vaults"].items()
                        if vault.get("spec", {}).get("meshRef") == name)
    if dependents:
        listed = ", ".join(repr(d) for d in dependents)
        raise CliError([err("metadata.name", "conflict",
                            f"mesh {name!r} cannot be deleted: referenced by vault(s) "
                            f"{listed}")])
    del meshes[name]
    save_store(store)
    return {"message": f"mesh {name!r} deleted", "metadata": {"name": name}}


COMMANDS = {
    "create": cmd_create,
    "list": cmd_list,
    "describe": cmd_describe,
    "delete": cmd_delete,
    "update": cmd_update,
}


# ---------------------------------------------------------------------- vaults

UPDATE_POLICIES = ("retain", "recreate")
VAULT_FIELDS = ("meshRef", "vaultName", "updatePolicy", "template", "templateRef")


def validate_vault_spec(spec, meshes, errors):
    """Validate a complete (defaulted or merged) vault spec in place."""
    mesh_ref = spec.get("meshRef")
    if mesh_ref is None or mesh_ref == "":
        errors.append(err("spec.meshRef", "required", "spec.meshRef is required"))
    elif not isinstance(mesh_ref, str):
        errors.append(err("spec.meshRef", "invalid", "spec.meshRef must be a string"))
    elif mesh_ref not in meshes:
        errors.append(err("spec.meshRef", "invalid",
                          f"spec.meshRef references mesh {mesh_ref!r}, which does not exist"))

    vault_name = spec.get("vaultName")
    if not isinstance(vault_name, str) or vault_name == "":
        errors.append(err("spec.vaultName", "invalid",
                          "spec.vaultName must be a non-empty string"))

    policy = spec.get("updatePolicy")
    if policy not in UPDATE_POLICIES:
        errors.append(err("spec.updatePolicy", "invalid",
                          'spec.updatePolicy must be "retain" or "recreate", '
                          f"got {policy!r}"))

    for key in ("template", "templateRef"):
        if key in spec and not isinstance(spec[key], str):
            errors.append(err(f"spec.{key}", "invalid", f"spec.{key} must be a string"))
    if "template" in spec and "templateRef" in spec:
        errors.append(err("spec.template", "invalid",
                          "spec.template and spec.templateRef are mutually exclusive; "
                          "set at most one"))


def vault_spec_input(doc):
    spec_in = doc.get("spec")
    if spec_in is None:
        spec_in = {}
    if not isinstance(spec_in, dict):
        raise CliError([err("spec", "invalid", "spec must be an object")])
    return spec_in


def vault_status(vault, meshes):
    """Recompute status from the parent mesh's stability."""
    mesh = meshes.get(vault["spec"].get("meshRef"))
    # A pending mesh transition is transient: it completes before the next
    # observation (as `mesh describe` shows), so it counts as settled here.
    # A stopped mesh is never stable for its vaults; a scaling or stopping
    # transition makes it unstable until it settles. A resume is treated as
    # completing before the next observation.
    stable = False
    if mesh:
        mstatus = mesh.get("status", {})
        if has_condition(mstatus, "GracefulShutdown"):
            stable = False
        elif mstatus.get("stable"):
            stable = True
        else:
            stable = (mesh.get("internal") or {}).get("kind") == "resume"
    if stable:
        cond = {"message": "", "status": "True", "type": "Ready"}
    else:
        cond = {"message": f"parent mesh {vault['spec'].get('meshRef')!r} is not stable",
                "status": "False", "type": "Ready"}
    vault["status"] = {"conditions": [cond], "state": "Ready" if stable else "Pending"}
    return vault


def render_vault(vault):
    return json.loads(json.dumps(vault))


def cmd_vault_create(args):
    doc = read_yaml(file_arg(args, "create", "vault"))
    errors = []
    name = validate_name(doc, errors)
    spec_in = vault_spec_input(doc)
    store = load_store()
    meshes, vaults = store["meshes"], store["vaults"]

    spec = {k: spec_in[k] for k in VAULT_FIELDS if spec_in.get(k) is not None}
    name_ok = not errors
    spec.setdefault("vaultName", name if name_ok else "")
    spec.setdefault("updatePolicy", "retain")
    validate_vault_spec(spec, meshes, errors)
    if not name_ok and not spec_in.get("vaultName"):
        # The defaulted vaultName is only invalid because metadata.name is.
        errors[:] = [e for e in errors if e["field"] != "spec.vaultName"]

    if isinstance(name, str) and name in vaults:
        errors.append(err("metadata.name", "duplicate", f"vault {name!r} already exists"))
    mesh_ref, vault_name = spec.get("meshRef"), spec.get("vaultName")
    for other_name, other in vaults.items():
        o = other.get("spec", {})
        if o.get("meshRef") == mesh_ref and o.get("vaultName") == vault_name:
            errors.append(err("spec.vaultName", "duplicate",
                              f"vault {vault_name!r} already exists in mesh {mesh_ref!r} "
                              f"(defined by vault {other_name!r})"))
            break
    if errors:
        raise CliError(sorted(errors, key=lambda e: (e["field"], e["type"])))

    vault = vault_status({"metadata": {"name": name}, "spec": spec}, meshes)
    vaults[name] = vault
    save_store(store)
    return render_vault(vault)


def cmd_vault_update(args):
    doc = read_yaml(file_arg(args, "update", "vault"))
    errors = []
    name = validate_name(doc, errors)
    if errors:
        raise CliError(errors)
    spec_in = vault_spec_input(doc)
    store = load_store()
    meshes, vaults = store["meshes"], store["vaults"]
    if name not in vaults:
        raise not_found(name, "vault")
    stored = vaults[name]
    old_spec = stored["spec"]

    spec = dict(old_spec)
    for key in VAULT_FIELDS:
        if spec_in.get(key) is not None:
            spec[key] = spec_in[key]
    for key in ("meshRef", "vaultName"):
        if spec[key] != old_spec.get(key):
            errors.append(err(f"spec.{key}", "immutable",
                              f"field 'spec.{key}' is immutable after creation"))
    validate_vault_spec(spec, meshes, errors)
    if errors:
        raise CliError(sorted(errors, key=lambda e: (e["field"], e["type"])))

    stored["spec"] = spec
    vault_status(stored, meshes)
    save_store(store)
    return render_vault(stored)


def cmd_vault_list(args):
    if args:
        raise CliError([err("", "invalid", "usage: vault list")])
    store = load_store()
    out = []
    for name in sorted(store["vaults"]):
        vault = vault_status(store["vaults"][name], store["meshes"])
        out.append({"name": name, "status": {"state": vault["status"]["state"]}})
    return out


def cmd_vault_describe(args):
    name = single_name(args, "describe", "vault")
    store = load_store()
    if name not in store["vaults"]:
        raise not_found(name, "vault")
    return render_vault(vault_status(store["vaults"][name], store["meshes"]))


def cmd_vault_delete(args):
    name = single_name(args, "delete", "vault")
    store = load_store()
    if name not in store["vaults"]:
        raise not_found(name, "vault")
    del store["vaults"][name]
    save_store(store)
    return {"message": f"vault {name!r} deleted", "metadata": {"name": name}}


VAULT_COMMANDS = {
    "create": cmd_vault_create,
    "list": cmd_vault_list,
    "describe": cmd_vault_describe,
    "delete": cmd_vault_delete,
    "update": cmd_vault_update,
}

RESOURCES = {"mesh": COMMANDS, "vault": VAULT_COMMANDS}


def main(argv):
    if len(argv) < 2 or argv[0] not in RESOURCES or argv[1] not in RESOURCES[argv[0]]:
        raise CliError([err("", "invalid",
                            "usage: meshctl.py {mesh|vault} {create -f <path>|list|"
                            "describe <name>|delete <name>|update -f <path>}")])
    return RESOURCES[argv[0]][argv[1]](argv[2:])


def run():
    try:
        emit(main(sys.argv[1:]))
        return 0
    except CliError as exc:
        emit({"errors": sorted(exc.errors, key=lambda e: (e["field"], e["type"]))})
        return 1
    except Exception as exc:  # never leak tracebacks to stderr
        emit({"errors": [err("", "internal", f"unexpected error: {exc}")]})
        return 1


if __name__ == "__main__":
    sys.exit(run())
