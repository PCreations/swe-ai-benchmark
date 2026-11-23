"""meshctl: manage mesh resources from YAML specs, printing JSON to stdout."""
import json
import os
import re
import sys
import tempfile

NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]*[a-z0-9]")
SEMVER_RE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")

# Runtime catalog: version -> status.
RUNTIME_CATALOG = {
    "3.0.0": "deprecated",
    "3.1.0": "skipped",
    "3.1.1": "supported",
    "4.0.0": "supported",
    "4.0.1": "supported",
    "4.1.0": "supported",
}
STRATEGIES = ("FullStop", "LiveMigration", "RollingPatch")
MIGRATION_STAGES = {
    "FullStop": ["Migrate"],
    "RollingPatch": ["Migrate"],
    "LiveMigration": ["Prepare", "Migrate", "Finalize"],
}


def version_tuple(version):
    return tuple(int(p) for p in version.split("."))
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


KINDS = ("meshes", "vaults", "tasks", "snapshots", "recoveries")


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


def validate_resources(spec_in, errors):
    """Validate spec.resources (memory defaulted, cpu optional)."""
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
    return resources


def validate_spec(spec_in, errors, creating, warnings=None):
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
        else:
            status = RUNTIME_CATALOG.get(runtime)
            if status is None:
                errors.append(err("spec.runtime", "invalid",
                                  f"runtime version {runtime!r} is not in the runtime catalog"))
            elif status == "skipped":
                errors.append(err("spec.runtime", "invalid",
                                  f"runtime version '{runtime}' is skipped and cannot be "
                                  f"targeted"))
            elif status == "deprecated" and warnings is not None:
                warnings.append({"field": "spec.runtime",
                                 "message": f"runtime version '{runtime}' is deprecated"})
        spec["runtime"] = runtime


    # resources
    spec["resources"] = validate_resources(spec_in, errors)

    access_in = section(spec_in, "access", "spec.access", errors)
    spec["access"] = validate_access(access_in if access_in is not None else {}, errors)

    # migration.strategy
    migration_in = section(spec_in, "migration", "spec.migration", errors)
    strategy = "FullStop"
    if migration_in is not None:
        value = migration_in.get("strategy")
        if value is not None:
            if value not in STRATEGIES:
                errors.append(err("spec.migration.strategy", "invalid",
                                  "spec.migration.strategy must be one of "
                                  + ", ".join(f'"{s}"' for s in STRATEGIES)))
            strategy = value
    spec["migration"] = {"strategy": strategy}
    if strategy == "LiveMigration" and spec_in.get("regions") not in (None, [], {}, ""):
        errors.append(err("spec.migration.strategy", "invalid",
                          "LiveMigration strategy is not supported with multi-region "
                          "topology"))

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

    exposure = validate_exposure(spec_in.get("exposure"), errors)
    if exposure is not None:
        spec["exposure"] = exposure

    # management (rendered only when configured; enabled defaults to false)
    if spec_in.get("management") is not None:
        management_in = section(spec_in, "management", "spec.management", errors)
        if management_in is not None:
            enabled = _bool_field(management_in, "enabled", False,
                                  "spec.management.enabled", errors)
            spec["management"] = {"enabled": enabled}
    validate_cp8(spec_in, spec, errors, warnings, creating)
    return spec


# ------------------------------------------------- checkpoint 8: topology etc.

EXPOSE_TYPES = ("Internal", "DirectPort", "Balancer", "Gateway")
REGION_PROTOCOLS = ("TLSv1.2", "TLSv1.3")
KEY_STORES = ("transportKeyStore", "relayKeyStore", "trustStore")
KEY_STORE_FIELDS = ("secretRef", "alias", "filename")
REMOTE_OPTIONAL = ("credentialRef", "namespace", "clusterRef")
DEFAULT_HEARTBEAT = {"enabled": True, "interval": 10000, "timeout": 30000}
AFFINITY_TYPES = ("preferred", "required")
AFFINITY_SCOPES = ("node", "zone")
EXTENSION_MSG = "exactly one of 'url' or 'artifact' must be set"


def _nonempty_str(value):
    return isinstance(value, str) and value != ""


def _validate_key_store(store_in, path, errors):
    if not isinstance(store_in, dict):
        errors.append(err(path, "invalid", f"{path} must be an object"))
        return None
    out = {}
    for key in KEY_STORE_FIELDS:
        value = store_in.get(key)
        if value is None or value == "":
            errors.append(err(f"{path}.{key}", "required", f"{path}.{key} is required"))
        elif not isinstance(value, str):
            errors.append(err(f"{path}.{key}", "invalid", f"{path}.{key} must be a string"))
        else:
            out[key] = value
    return out


def _validate_region_encryption(local_in, expose_type, errors, warnings):
    base = "spec.regions.local.encryption"
    enc_in = local_in.get("encryption")
    if enc_in is None:
        if expose_type == "Gateway":
            errors.append(err(f"{base}.transportKeyStore", "required",
                              f"{base}.transportKeyStore is required when expose type "
                              f"is Gateway"))
        return None
    if not isinstance(enc_in, dict):
        errors.append(err(base, "invalid", f"{base} must be an object"))
        return None
    enc = {}
    protocol = enc_in.get("protocol")
    if protocol is None:
        protocol = "TLSv1.3"
    elif protocol not in REGION_PROTOCOLS:
        errors.append(err(f"{base}.protocol", "invalid",
                          f"{base}.protocol must be one of "
                          + ", ".join(f'"{p}"' for p in REGION_PROTOCOLS)))
    enc["protocol"] = protocol
    for store in KEY_STORES:
        store_in = enc_in.get(store)
        if store_in is None:
            continue
        validated = _validate_key_store(store_in, f"{base}.{store}", errors)
        if validated is not None:
            enc[store] = validated
    if expose_type == "Gateway" and enc_in.get("transportKeyStore") is None:
        errors.append(err(f"{base}.transportKeyStore", "required",
                          f"{base}.transportKeyStore is required when expose type is Gateway"))
    if enc_in.get("trustStore") is None and warnings is not None:
        warnings.append({"field": f"{base}.trustStore",
                         "message": "no trustStore configured for inter-region encryption; "
                                    "remote region certificates will not be verified"})
    return enc


def _validate_discovery(local_in, errors):
    base = "spec.regions.local.discovery"
    disc_in = local_in.get("discovery")
    if disc_in is None:
        disc_in = {}
    if not isinstance(disc_in, dict):
        errors.append(err(base, "invalid", f"{base} must be an object"))
        return json.loads(json.dumps({"type": "relay", "heartbeat": DEFAULT_HEARTBEAT}))
    dtype = disc_in.get("type")
    if dtype is None:
        dtype = "relay"
    elif dtype != "relay":
        errors.append(err(f"{base}.type", "invalid", f'{base}.type must be "relay"'))
    hb_in = disc_in.get("heartbeat")
    if hb_in is None:
        hb_in = {}
    heartbeat = dict(DEFAULT_HEARTBEAT)
    if not isinstance(hb_in, dict):
        errors.append(err(f"{base}.heartbeat", "invalid", f"{base}.heartbeat must be an object"))
    else:
        enabled = hb_in.get("enabled")
        if enabled is not None:
            if not isinstance(enabled, bool):
                errors.append(err(f"{base}.heartbeat.enabled", "invalid",
                                  f"{base}.heartbeat.enabled must be a boolean"))
            heartbeat["enabled"] = enabled
        numbers_ok = True
        for key in ("interval", "timeout"):
            value = hb_in.get(key)
            if value is None:
                continue
            if not is_int(value) or value <= 0:
                errors.append(err(f"{base}.heartbeat.{key}", "invalid",
                                  f"{base}.heartbeat.{key} must be a positive integer"))
                numbers_ok = False
            heartbeat[key] = value
        if numbers_ok and heartbeat["interval"] >= heartbeat["timeout"]:
            errors.append(err(f"{base}.heartbeat", "invalid",
                              f"{base}.heartbeat.interval must be less than "
                              f"{base}.heartbeat.timeout"))
    return {"type": dtype, "heartbeat": heartbeat}


def _validate_remotes(remotes_in, errors):
    base = "spec.regions.remotes"
    if not isinstance(remotes_in, list):
        errors.append(err(base, "invalid", f"{base} must be an array"))
        return None
    remotes, seen = [], set()
    for i, entry in enumerate(remotes_in):
        path = f"{base}[{i}]"
        if not isinstance(entry, dict):
            errors.append(err(path, "invalid", f"{path} must be an object"))
            continue
        out = {}
        for key in ("name", "url"):
            value = entry.get(key)
            if value is None or value == "":
                errors.append(err(f"{path}.{key}", "required", f"{path}.{key} is required"))
            elif not isinstance(value, str):
                errors.append(err(f"{path}.{key}", "invalid", f"{path}.{key} must be a string"))
            else:
                out[key] = value
        name = out.get("name")
        if name is not None:
            if name in seen:
                errors.append(err(f"{path}.name", "duplicate",
                                  f"duplicate remote region name {name!r}"))
            seen.add(name)
        for key in REMOTE_OPTIONAL:
            value = entry.get(key)
            if value is None:
                continue
            if not isinstance(value, str):
                errors.append(err(f"{path}.{key}", "invalid", f"{path}.{key} must be a string"))
            out[key] = value
        remotes.append(out)
    return remotes


def validate_regions(spec_in, errors, warnings):
    regions_in = spec_in.get("regions")
    if regions_in is None:
        return None
    if not isinstance(regions_in, dict):
        errors.append(err("spec.regions", "invalid", "spec.regions must be an object"))
        return None
    local_in = regions_in.get("local")
    regions = {}
    if local_in is None:
        errors.append(err("spec.regions.local", "required", "spec.regions.local is required"))
    elif not isinstance(local_in, dict):
        errors.append(err("spec.regions.local", "invalid", "spec.regions.local must be an object"))
    else:
        local = {}
        name = local_in.get("name")
        if name is None or name == "":
            errors.append(err("spec.regions.local.name", "required",
                              "spec.regions.local.name is required"))
        elif not isinstance(name, str):
            errors.append(err("spec.regions.local.name", "invalid",
                              "spec.regions.local.name must be a non-empty string"))
        local["name"] = name
        expose_in = local_in.get("expose")
        expose_type = None
        if expose_in is not None and not isinstance(expose_in, dict):
            errors.append(err("spec.regions.local.expose", "invalid",
                              "spec.regions.local.expose must be an object"))
        else:
            expose_type = (expose_in or {}).get("type")
            if expose_type is None or expose_type == "":
                errors.append(err("spec.regions.local.expose.type", "required",
                                  "spec.regions.local.expose.type is required"))
            elif expose_type not in EXPOSE_TYPES:
                errors.append(err("spec.regions.local.expose.type", "invalid",
                                  "spec.regions.local.expose.type must be one of "
                                  + ", ".join(f'"{t}"' for t in EXPOSE_TYPES)))
            local["expose"] = {"type": expose_type}
        if "maxRelayNodes" in local_in:
            value = local_in["maxRelayNodes"]
            if not is_int(value) or value <= 0:
                errors.append(err("spec.regions.local.maxRelayNodes", "invalid",
                                  "spec.regions.local.maxRelayNodes must be a positive "
                                  "integer"))
            local["maxRelayNodes"] = value
        enc = _validate_region_encryption(local_in, expose_type, errors, warnings)
        if enc is not None:
            local["encryption"] = enc
        local["discovery"] = _validate_discovery(local_in, errors)
        regions["local"] = local
    if regions_in.get("remotes") is not None:
        remotes = _validate_remotes(regions_in["remotes"], errors)
        if remotes is not None:
            regions["remotes"] = remotes
    return regions


def validate_placement(spec_in, errors):
    placement_in = section(spec_in, "placement", "spec.placement", errors)
    affinity = {"type": "preferred", "scope": "node"}
    if placement_in is not None:
        affinity_in = section(placement_in, "affinity", "spec.placement.affinity", errors)
        if affinity_in is not None:
            atype = affinity_in.get("type")
            if atype is not None:
                if atype not in AFFINITY_TYPES:
                    errors.append(err("spec.placement.affinity.type", "invalid",
                                      "spec.placement.affinity.type must be one of "
                                      + ", ".join(f'"{t}"' for t in AFFINITY_TYPES)))
                affinity["type"] = atype
            scope = affinity_in.get("scope")
            if scope is not None:
                if scope not in AFFINITY_SCOPES:
                    errors.append(err("spec.placement.affinity.scope", "invalid",
                                      "spec.placement.affinity.scope must be one of "
                                      + ", ".join(f'"{s}"' for s in AFFINITY_SCOPES)))
                affinity["scope"] = scope
    return {"affinity": affinity}


def validate_extensions(spec_in, errors):
    ext_in = spec_in.get("extensions")
    if ext_in is None:
        return None
    if not isinstance(ext_in, list):
        errors.append(err("spec.extensions", "invalid", "spec.extensions must be an array"))
        return None
    out = []
    for i, entry in enumerate(ext_in):
        path = f"spec.extensions[{i}]"
        if not isinstance(entry, dict):
            errors.append(err(path, "invalid", EXTENSION_MSG))
            continue
        has_url = entry.get("url") is not None
        has_artifact = entry.get("artifact") is not None
        if has_url == has_artifact:
            errors.append(err(path, "invalid", EXTENSION_MSG))
        item = {}
        for key in ("url", "artifact", "integrity"):
            value = entry.get(key)
            if value is None:
                continue
            if not isinstance(value, str):
                errors.append(err(f"{path}.{key}", "invalid", f"{path}.{key} must be a string"))
            item[key] = value
        out.append(item)
    return out


def validate_cp8(spec_in, spec, errors, warnings, creating=False):
    regions = validate_regions(spec_in, errors, warnings)
    if regions is not None:
        spec["regions"] = regions
    spec["placement"] = validate_placement(spec_in, errors)
    ref = spec_in.get("configBundleRef")
    if creating and "configBundleRef" in spec_in and ref is None:
        errors.append(err("spec.configBundleRef", "invalid",
                          "spec.configBundleRef must be a string"))
    elif ref is not None:
        if not isinstance(ref, str):
            errors.append(err("spec.configBundleRef", "invalid",
                              "spec.configBundleRef must be a string"))
        spec["configBundleRef"] = ref
    extensions = validate_extensions(spec_in, errors)
    if extensions is not None:
        spec["extensions"] = extensions


def validate_tags(doc, errors):
    metadata = doc.get("metadata")
    if not isinstance(metadata, dict) or metadata.get("tags") is None:
        return None
    tags = metadata["tags"]
    if not isinstance(tags, dict):
        errors.append(err("metadata.tags", "invalid", "metadata.tags must be a map of strings"))
        return None
    for key, value in tags.items():
        if not isinstance(key, str) or not isinstance(value, str):
            errors.append(err(f"metadata.tags.{key}", "invalid",
                              "metadata.tags values must be strings"))
    return dict(tags)


TELEMETRY_LABEL_TAGS = (
    ("targetLabels", "mesh.io/targetLabels"),
    ("probeTargetLabels", "mesh.io/probeTargetLabels"),
    ("instanceLabels", "mesh.io/instanceLabels"),
)


def telemetry_probe(tags):
    tags = tags if isinstance(tags, dict) else {}
    if tags.get("mesh.io/telemetry") == "false":
        return {"enabled": False}
    probe = {"enabled": True}
    labels = {}
    for category, key in TELEMETRY_LABEL_TAGS:
        value = tags.get(key)
        if isinstance(value, str):
            labels[category] = [p.strip() for p in value.split(",") if p.strip()]
    if labels:
        probe["labels"] = labels
    return probe


REGION_CONDITIONS = ("DiscoveryRelayReady", "RegionViewFormed")


def sync_region_conditions(status, spec):
    if spec.get("regions") is not None:
        for type_ in REGION_CONDITIONS:
            if not has_condition(status, type_):
                set_condition(status, {"type": type_, "status": "False", "message": ""})
    else:
        for type_ in REGION_CONDITIONS:
            clear_condition(status, type_)
    status["conditions"] = sorted(status.get("conditions", []), key=lambda c: c["type"])


EXPOSURE_FIELDS = {
    "Gateway": ("hostname", "annotations"),
    "DirectPort": ("port", "directPort"),
    "Balancer": ("port",),
}
DEFAULT_EXPOSURE_PORT = 11222
GATEWAY_PORT = 443
MANAGEMENT_PORT = 9990


def _valid_port(value):
    return is_int(value) and 1 <= value <= 65535


def validate_exposure(exposure_in, errors):
    """Validate spec.exposure; return the normalized section or None."""
    base = "spec.exposure"
    if exposure_in is None:
        return None
    if not isinstance(exposure_in, dict):
        errors.append(err(base, "invalid", f"{base} must be an object"))
        return None
    type_ = exposure_in.get("type")
    if type_ is None or type_ == "":
        errors.append(err(f"{base}.type", "required", f"{base}.type is required"))
        return None
    if not isinstance(type_, str) or type_ not in EXPOSURE_FIELDS:
        errors.append(err(f"{base}.type", "invalid",
                          f"{base}.type must be one of "
                          + ", ".join(f'"{t}"' for t in EXPOSURE_FIELDS)))
        return None
    allowed = EXPOSURE_FIELDS[type_]
    out = {"type": type_}
    for key in sorted(exposure_in):
        value = exposure_in[key]
        if key == "type" or value is None:
            continue
        path = f"{base}.{key}"
        if key not in allowed:
            errors.append(err(path, "forbidden",
                              f"field '{path}' is not allowed for exposure type '{type_}'"))
            continue
        if key == "hostname":
            if not isinstance(value, str) or value == "":
                errors.append(err(path, "invalid", f"{path} must be a non-empty string"))
        elif key == "annotations":
            if not isinstance(value, dict) or not all(
                    isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
                errors.append(err(path, "invalid",
                                  f"{path} must be a mapping of strings to strings"))
        elif not _valid_port(value):
            errors.append(err(path, "invalid",
                              f"{path} must be an integer between 1 and 65535"))
        out[key] = value
    if "port" in allowed and "port" not in out:
        out["port"] = DEFAULT_EXPOSURE_PORT
    return out


def connection_details(name, spec):
    exposure = spec.get("exposure")
    if not isinstance(exposure, dict):
        return None
    type_ = exposure.get("type")
    if type_ == "Gateway":
        host = exposure.get("hostname") or f"{name}-gateway"
        port = GATEWAY_PORT
    elif type_ == "DirectPort":
        host = name
        port = exposure.get("directPort", DEFAULT_EXPOSURE_PORT)
    elif type_ == "Balancer":
        host = f"{name}-external"
        port = exposure.get("port", DEFAULT_EXPOSURE_PORT)
    else:
        return None
    return {"host": host, "port": port, "protocol": "https"}


def management_details(name, spec):
    if not (spec.get("management") or {}).get("enabled"):
        return None
    return {"host": f"{name}-admin", "port": MANAGEMENT_PORT, "protocol": "https"}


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


def build_resource(doc, warnings=None):
    errors = []
    name = validate_name(doc, errors)
    spec_in = doc.get("spec")
    if spec_in is None:
        spec_in = {}
    if not isinstance(spec_in, dict):
        errors.append(err("spec", "invalid", "spec must be an object"))
        return None, errors
    tags = validate_tags(doc, errors)
    spec = validate_spec(spec_in, errors, creating=True, warnings=warnings)
    if errors:
        return None, errors
    n = spec["instances"]
    status = {
        "state": "Running",
        "stable": True,
        "instances": {"ready": n, "starting": 0, "stopped": 0},
        "conditions": [condition("Healthy"), condition("PrechecksPassed")],
    }
    metadata = {"name": name}
    if tags is not None:
        metadata["tags"] = tags
    sync_region_conditions(status, spec)
    resource = {"metadata": metadata, "spec": spec, "status": status}
    record_defaults(resource, spec_in)
    return resource, []


def _input_algorithm(spec_in):
    access = spec_in.get("access") if isinstance(spec_in, dict) else None
    auth = access.get("authentication") if isinstance(access, dict) else None
    return auth.get("digestAlgorithm") if isinstance(auth, dict) else None


def record_defaults(resource, spec_in, previous=None, port_previous=None):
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
    resource["defaults"] = {"digestAlgorithm": defaulted,
                            "exposurePort": _port_defaulted_after(resource, spec_in, port_previous)}


def _input_exposure_port(spec_in):
    exp = spec_in.get("exposure") if isinstance(spec_in, dict) else None
    return exp.get("port") if isinstance(exp, dict) else None


def _port_defaulted_after(resource, spec_in, previous):
    exp = resource["spec"].get("exposure")
    if not isinstance(exp, dict) or "port" not in exp:
        return False
    if _input_exposure_port(spec_in) is not None:
        return False
    if previous is not None:
        return previous
    return True


def exposure_port_defaulted(stored):
    """Whether the stored spec.exposure.port was filled in by default."""
    exp = stored["spec"].get("exposure")
    if not isinstance(exp, dict) or "port" not in exp:
        return None
    defaults = stored.get("defaults")
    if isinstance(defaults, dict) and "exposurePort" in defaults:
        return bool(defaults["exposurePort"])
    # Legacy state without tracking: treat the default value as defaulted.
    return exp.get("port") == DEFAULT_EXPOSURE_PORT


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
    name = out["metadata"]["name"]
    status = out.setdefault("status", {})
    status.pop("connectionDetails", None)
    status.pop("managementConnectionDetails", None)
    details = connection_details(name, out["spec"])
    if details is not None:
        status["connectionDetails"] = details
    admin = management_details(name, out["spec"])
    if admin is not None:
        status["managementConnectionDetails"] = admin
    out["spec"].setdefault("placement", {"affinity": {"type": "preferred", "scope": "node"}})
    status["telemetryProbe"] = telemetry_probe(out["metadata"].get("tags"))
    return out


def compute_stable(status):
    conds = {c["type"]: c.get("status") for c in status.get("conditions", [])}
    return (conds.get("Healthy") == "True"
            and conds.get("PrechecksPassed") == "True"
            and conds.get("GracefulShutdown", "False") == "False"
            and conds.get("Scaling", "False") == "False"
            and conds.get("Migration", "False") == "False")


def with_warnings(out, warnings):
    if warnings:
        out["warnings"] = sorted(warnings, key=lambda w: (w["field"], w["message"]))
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
    resource.pop("internal", None)
    status["stable"] = compute_stable(status)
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
    warnings = []
    resource, errors = build_resource(doc, warnings)
    if errors:
        raise CliError(errors)
    meshes = load_state()
    name = resource["metadata"]["name"]
    if name in meshes:
        raise CliError([err("metadata.name", "duplicate", f"mesh {name!r} already exists")])
    meshes[name] = resource
    save_state(meshes)
    return with_warnings(render(resource), warnings)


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


def drop_nulled_region_encryption(merged, spec_in):
    """An explicit null for the region encryption section, or for one of its
    key stores, removes the stored value (like configBundleRef)."""
    regions_in = spec_in.get("regions")
    local_in = regions_in.get("local") if isinstance(regions_in, dict) else None
    if not isinstance(local_in, dict) or "encryption" not in local_in:
        return
    m_local = (merged.get("regions") or {}).get("local")
    if not isinstance(m_local, dict):
        return
    enc_in = local_in["encryption"]
    if enc_in is None:
        m_local.pop("encryption", None)
        return
    m_enc = m_local.get("encryption")
    if isinstance(enc_in, dict) and isinstance(m_enc, dict):
        for store in KEY_STORES:
            if store in enc_in and enc_in[store] is None:
                m_enc.pop(store, None)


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

    tags = validate_tags(doc, errors)
    if errors:
        raise CliError(errors)
    merged = deep_merge(old_spec, spec_in)
    if "configBundleRef" in spec_in and spec_in["configBundleRef"] is None:
        merged.pop("configBundleRef", None)
    drop_nulled_region_encryption(merged, spec_in)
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

    # Immutable: management endpoint flag.
    old_mgmt = bool((old_spec.get("management") or {}).get("enabled", False))
    mgmt_in = spec_in.get("management")
    new_mgmt = mgmt_in.get("enabled") if isinstance(mgmt_in, dict) else None
    if isinstance(new_mgmt, bool) and new_mgmt != old_mgmt:
        errors.append(err("spec.management.enabled", "immutable",
                          "field 'spec.management.enabled' is immutable after creation"))
        merged["management"] = {"enabled": old_mgmt}

    # The exposure section is merged like any other section and the merged
    # state is revalidated (so fields not allowed for a new exposure type are
    # reported as forbidden). Only a port that was filled in by default is
    # dropped, so it is re-defaulted (or omitted) for the merged type.
    port_was_defaulted = exposure_port_defaulted(stored)
    m_exp = merged.get("exposure")
    if isinstance(m_exp, dict) and port_was_defaulted \
            and _input_exposure_port(spec_in) is None:
        merged["exposure"] = {k: v for k, v in m_exp.items() if k != "port"}

    migration_action = check_migration(old_spec, merged, status, errors)

    warnings = []
    spec = validate_spec(merged, errors, creating=False, warnings=warnings)
    if errors:
        raise CliError(errors)

    if migration_action == "start":
        start_migration(status, old_spec["runtime"], spec["runtime"],
                        spec["migration"]["strategy"])
    elif migration_action == "rollback":
        end_migration(status)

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

    old_ref = old_spec.get("configBundleRef")
    new_ref = spec.get("configBundleRef")
    stored["spec"] = spec
    if tags is not None:
        stored["metadata"]["tags"] = tags
    sync_region_conditions(status, spec)
    record_defaults(stored, spec_in, previous=was_defaulted,
                    port_previous=port_was_defaulted)
    pending = (stored.get("internal") or {}).get("pending")
    status["stable"] = compute_stable(status) and not pending
    meshes[name] = stored
    save_state(meshes)
    out = render(stored)
    if old_ref != new_ref:
        out["status"]["configRefresh"] = {"currentRef": new_ref, "pending": True,
                                          "previousRef": old_ref}
    return with_warnings(out, warnings)


def _strategy_of(spec):
    migration = spec.get("migration")
    if isinstance(migration, dict) and migration.get("strategy") is not None:
        return migration["strategy"]
    return "FullStop"


def _catalog_target(version):
    return (isinstance(version, str) and SEMVER_RE.fullmatch(version) is not None
            and RUNTIME_CATALOG.get(version) in ("supported", "deprecated"))


def check_migration(old_spec, merged, status, errors):
    """Apply version-change and active-migration rules; return the action."""
    old_runtime = old_spec.get("runtime")
    new_runtime = merged.get("runtime")
    old_strategy = _strategy_of(old_spec)
    new_strategy = _strategy_of(merged)
    active = status.get("migration")

    if isinstance(active, dict):
        action = None
        if new_strategy != old_strategy:
            errors.append(err("spec.migration.strategy", "invalid",
                              "cannot change migration strategy while a migration is in "
                              "progress"))
        if new_runtime != old_runtime:
            if old_strategy == "LiveMigration" and new_runtime == active.get("sourceRuntime"):
                action = "rollback"
            else:
                errors.append(err("spec.runtime", "invalid",
                                  "cannot change runtime version while a migration is in "
                                  "progress"))
        return action

    if old_runtime is None or new_runtime == old_runtime:
        return None
    if not (_catalog_target(old_runtime) or RUNTIME_CATALOG.get(old_runtime)):
        return None
    if not _catalog_target(new_runtime):
        return None  # reported by catalog validation

    before = len(errors)
    src, dst = version_tuple(old_runtime), version_tuple(new_runtime)
    if dst < src:
        errors.append(err("spec.runtime", "invalid",
                          f"version downgrade from '{old_runtime}' to '{new_runtime}' is "
                          f"not allowed"))
    if new_strategy == "RollingPatch":
        if src[:2] != dst[:2]:
            errors.append(err("spec.runtime", "invalid",
                              f"RollingPatch strategy requires the same major and minor "
                              f"version, got '{old_runtime}' and '{new_runtime}'"))
        if dst[0] < 4:
            errors.append(err("spec.runtime", "invalid",
                              f"RollingPatch strategy requires a target major version of at "
                              f"least 4, got '{new_runtime}'"))
    # LiveMigration with regions is rejected by validate_spec.
    return "start" if len(errors) == before else None


def start_migration(status, source, target, strategy):
    set_condition(status, condition("Migration"))
    status["migration"] = {
        "sourceRuntime": source,
        "stage": MIGRATION_STAGES[strategy][0],
        "targetRuntime": target,
    }
    status["stable"] = compute_stable(status)


def end_migration(status):
    clear_condition(status, "Migration")
    status.pop("migration", None)
    status["stable"] = compute_stable(status)


def cmd_migrate(args):
    name = single_name(args, "migrate")
    meshes = load_state()
    if name not in meshes:
        raise not_found(name)
    resource = meshes[name]
    settle(resource)
    status = resource["status"]
    migration = status.get("migration")
    if not isinstance(migration, dict):
        raise CliError([err("status.migration", "invalid",
                            f"no active migration for mesh '{name}'")])
    stages = MIGRATION_STAGES.get(_strategy_of(resource["spec"]), ["Migrate"])
    stage = migration.get("stage")
    idx = stages.index(stage) if stage in stages else len(stages) - 1
    if idx >= len(stages) - 1:
        end_migration(status)
    else:
        migration["stage"] = stages[idx + 1]
        status["stable"] = compute_stable(status)
    meshes[name] = resource
    save_state(meshes)
    return render(resource)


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


def cmd_shell(args):
    name = single_name(args, "shell")
    meshes = load_state()
    if name not in meshes:
        raise not_found(name)
    resource = meshes[name]
    if settle(resource):
        save_state(meshes)
    details = connection_details(name, resource["spec"])
    if details is None:
        raise CliError([err("spec.exposure", "invalid",
                            f"mesh '{name}' has no exposure configured")])
    return details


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
    "migrate": cmd_migrate,
    "shell": cmd_shell,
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

# ------------------------------------------------------------------ operations
# One-shot operations: task, snapshot, recovery.

OP_STORE = {"task": "tasks", "snapshot": "snapshots", "recovery": "recoveries"}
SCOPE_KEYS = ("stores", "blueprints", "tallies", "definitions", "procedures")


def check_mesh_ref(spec_in, meshes, errors):
    ref = spec_in.get("meshRef")
    if ref is None or ref == "":
        errors.append(err("spec.meshRef", "invalid", "spec.meshRef is required"))
        return None
    if not isinstance(ref, str):
        errors.append(err("spec.meshRef", "invalid", "spec.meshRef must be a string"))
        return None
    if ref not in meshes:
        errors.append(err("spec.meshRef", "invalid",
                          f"spec.meshRef references mesh {ref!r}, which does not exist"))
        return None
    return ref


def validate_scope(spec_in, errors):
    scope = spec_in.get("scope")
    if scope is None:
        return None
    if not isinstance(scope, dict):
        errors.append(err("spec.scope", "invalid", "spec.scope must be an object"))
        return scope
    for key, value in scope.items():
        path = f"spec.scope.{key}"
        if key not in SCOPE_KEYS:
            errors.append(err(path, "invalid",
                              f"unknown scope key {key!r}; allowed: {', '.join(SCOPE_KEYS)}"))
        elif value is not None and not (
                isinstance(value, list) and all(isinstance(v, str) and v for v in value)):
            errors.append(err(path, "invalid", f"{path} must be a list of names"))
    return scope


def build_task_spec(spec_in, store, errors):
    spec = {}
    ref = check_mesh_ref(spec_in, store["meshes"], errors)
    spec["meshRef"] = ref if ref is not None else spec_in.get("meshRef")
    set_keys = [k for k in ("inline", "bundleRef") if k in spec_in and spec_in[k] is not None]
    valid = [k for k in set_keys if isinstance(spec_in[k], str) and spec_in[k].strip()]
    if len(set_keys) != 1 or len(valid) != 1:
        errors.append(err("spec", "invalid",
                          "exactly one of 'spec.inline' or 'spec.bundleRef' must be set"))
    for key in set_keys:
        spec[key] = spec_in[key]
    return spec


def build_snapshot_spec(spec_in, store, errors):
    spec = {}
    ref = check_mesh_ref(spec_in, store["meshes"], errors)
    spec["meshRef"] = ref if ref is not None else spec_in.get("meshRef")
    storage_in = section(spec_in, "storage", "spec.storage", errors)
    if spec_in.get("storage") is not None and storage_in is not None:
        storage = {}
        size = storage_in.get("size")
        if size is not None:
            if parse_quantity(size, MEMORY_RE, MEMORY_UNITS) is None:
                errors.append(err("spec.storage.size", "invalid",
                                  f"invalid storage size quantity: {size!r}"))
            else:
                size = str(size)
            storage["size"] = size
        class_name = storage_in.get("className")
        if class_name is not None:
            if not isinstance(class_name, str) or class_name == "":
                errors.append(err("spec.storage.className", "invalid",
                                  "spec.storage.className must be a non-empty string"))
            storage["className"] = class_name
        spec["storage"] = storage
    scope = validate_scope(spec_in, errors)
    if scope is not None:
        spec["scope"] = scope
    spec["resources"] = validate_resources(spec_in, errors)
    return spec


def build_recovery_spec(spec_in, store, errors):
    spec = {}
    ref = check_mesh_ref(spec_in, store["meshes"], errors)
    spec["meshRef"] = ref if ref is not None else spec_in.get("meshRef")
    snap_ref = spec_in.get("snapshotRef")
    if snap_ref is None or snap_ref == "":
        errors.append(err("spec.snapshotRef", "invalid", "spec.snapshotRef is required"))
    elif not isinstance(snap_ref, str):
        errors.append(err("spec.snapshotRef", "invalid", "spec.snapshotRef must be a string"))
    elif snap_ref not in store["snapshots"]:
        errors.append(err("spec.snapshotRef", "invalid",
                          f"spec.snapshotRef references snapshot {snap_ref!r}, "
                          "which does not exist"))
    else:
        snap_mesh = store["snapshots"][snap_ref]["spec"].get("meshRef")
        if ref is not None and snap_mesh != ref:
            errors.append(err("spec.snapshotRef", "invalid",
                              f"snapshot {snap_ref!r} belongs to mesh {snap_mesh!r}, "
                              f"not {ref!r}"))
    spec["snapshotRef"] = snap_ref
    scope = validate_scope(spec_in, errors)
    if scope is not None:
        spec["scope"] = scope
    spec["resources"] = validate_resources(spec_in, errors)
    return spec


OP_BUILDERS = {"task": build_task_spec, "snapshot": build_snapshot_spec,
               "recovery": build_recovery_spec}


def op_create(kind, args):
    doc = read_yaml(file_arg(args, "create", kind))
    errors = []
    name = validate_name(doc, errors)
    spec_in = vault_spec_input(doc)
    store = load_store()
    items = store[OP_STORE[kind]]
    spec = OP_BUILDERS[kind](spec_in, store, errors)
    if isinstance(name, str) and name in items:
        errors.append(err("metadata.name", "duplicate", f"{kind} {name!r} already exists"))
    if errors:
        raise CliError(errors)
    resource = {"metadata": {"name": name}, "spec": spec,
                "status": {"state": "Initializing"}}
    items[name] = resource
    save_store(store)
    return resource


def normalize_for_compare(spec):
    """Normalize resource quantities so equivalent spellings compare equal."""
    out = json.loads(json.dumps(spec))
    res = out.get("resources")
    if isinstance(res, dict):
        for key, regex, units in (("memory", MEMORY_RE, MEMORY_UNITS),
                                  ("cpu", CPU_RE, CPU_UNITS)):
            if isinstance(res.get(key), dict):
                norm = validate_resource(res[key], key, regex, units, [])
                if norm is not None:
                    res[key] = norm
    storage = out.get("storage")
    if isinstance(storage, dict) and is_int(storage.get("size")):
        storage["size"] = str(storage["size"])
    return out


def diff_paths(old, new, path):
    if isinstance(old, dict) and isinstance(new, dict):
        paths = []
        for key in sorted(set(old) | set(new)):
            paths += diff_paths(old.get(key), new.get(key), f"{path}.{key}")
        return paths
    return [] if old == new else [path]


def op_update(kind, args):
    doc = read_yaml(file_arg(args, "update", kind))
    errors = []
    name = validate_name(doc, errors)
    if errors:
        raise CliError(errors)
    spec_in = vault_spec_input(doc)
    store = load_store()
    items = store[OP_STORE[kind]]
    if name not in items:
        raise not_found(name, kind)
    stored = items[name]
    merged = normalize_for_compare(deep_merge(stored["spec"], spec_in))
    paths = diff_paths(stored["spec"], merged, "spec")
    if paths:
        raise CliError([err(p, "immutable",
                            f"field {p!r} is immutable after creation") for p in paths])
    return stored


def op_list(kind, args):
    if args:
        raise CliError([err("", "invalid", f"usage: {kind} list")])
    items = load_store()[OP_STORE[kind]]
    return [{"name": n, "status": {"state": items[n].get("status", {}).get("state")}}
            for n in sorted(items)]


def op_describe(kind, args):
    name = single_name(args, "describe", kind)
    items = load_store()[OP_STORE[kind]]
    if name not in items:
        raise not_found(name, kind)
    return items[name]


def op_delete(kind, args):
    name = single_name(args, "delete", kind)
    store = load_store()
    items = store[OP_STORE[kind]]
    if name not in items:
        raise not_found(name, kind)
    if kind == "snapshot":
        dependents = sorted(r for r, rec in store["recoveries"].items()
                            if rec.get("spec", {}).get("snapshotRef") == name)
        if dependents:
            listed = ", ".join(repr(d) for d in dependents)
            raise CliError([err("metadata.name", "conflict",
                                f"snapshot {name!r} cannot be deleted: referenced by "
                                f"recovery(s) {listed}")])
    del items[name]
    save_store(store)
    return {"message": f"{kind} {name!r} deleted", "metadata": {"name": name}}


def execute_task(resource):
    inline = resource["spec"].get("inline")
    if inline is None:
        return "Succeeded", None
    for index, line in enumerate(inline.splitlines()):
        if line.startswith("FAIL:"):
            reason = line[len("FAIL:"):].strip()
            return "Failed", f"command {index} failed: {reason}"
    return "Succeeded", None


def execute_data_op(kind, resource, store):
    ref = resource["spec"].get("meshRef")
    mesh = store["meshes"].get(ref)
    if mesh is None:
        return "Failed", f"mesh {ref!r} does not exist"
    if mesh.get("status", {}).get("stable") is False:
        return "Unknown", f"mesh {ref!r} is not stable; {kind} outcome cannot be determined"
    if kind == "recovery" and resource["spec"].get("snapshotRef") not in store["snapshots"]:
        return "Failed", f"snapshot {resource['spec'].get('snapshotRef')!r} does not exist"
    return "Succeeded", None


def op_run(kind, args):
    name = single_name(args, "run", kind)
    store = load_store()
    items = store[OP_STORE[kind]]
    if name not in items:
        raise not_found(name, kind)
    resource = items[name]
    current = resource.get("status", {}).get("state")
    if current != "Initializing":
        raise CliError([err("status.state", "invalid",
                            f"resource is in state '{current}', expected 'Initializing'")])
    resource["status"] = {"state": "Running"}
    if kind == "task":
        state, detail = execute_task(resource)
    else:
        state, detail = execute_data_op(kind, resource, store)
    status = {"state": state}
    if detail is not None and state in ("Failed", "Unknown"):
        status["detail"] = detail
    if kind == "snapshot" and state == "Succeeded":
        status["storageRef"] = f"snapshots/{resource['spec']['meshRef']}/{name}"
    resource["status"] = status
    save_store(store)
    return resource


def _op_commands(kind):
    return {
        "create": lambda a: op_create(kind, a),
        "list": lambda a: op_list(kind, a),
        "describe": lambda a: op_describe(kind, a),
        "delete": lambda a: op_delete(kind, a),
        "update": lambda a: op_update(kind, a),
        "run": lambda a: op_run(kind, a),
    }


OPERATION_COMMANDS = {kind: _op_commands(kind) for kind in OP_STORE}


RESOURCES = {"mesh": COMMANDS, "vault": VAULT_COMMANDS, **OPERATION_COMMANDS}


def main(argv):
    if len(argv) < 2 or argv[0] not in RESOURCES or argv[1] not in RESOURCES[argv[0]]:
        raise CliError([err("", "invalid",
                            "usage: meshctl.py {mesh|vault|task|snapshot|recovery} {create -f <path>|list|"
                            "describe <name>|delete <name>|update -f <path>|run <name>|migrate <name>|shell <name>}")])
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
