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
DEFAULT_STORAGE_SIZE = "1Gi"

EXPOSURE_FIELDS = {
    "Gateway": ("hostname", "annotations"),
    "DirectPort": ("port", "directPort"),
    "Balancer": ("port",),
}
EXPOSURE_ALL_FIELDS = ("hostname", "annotations", "port", "directPort")
DEFAULT_EXPOSURE_PORT = 11222
GATEWAY_PORT = 443
MANAGEMENT_PORT = 9990


def default_replication_factor(instances):
    # majority quorum: 1 -> 1, 2 -> 2, 3 -> 2, 4 -> 3, 5 -> 3 ...
    if instances < 1:
        return 1
    return instances // 2 + 1
ALLOWED_STRATEGIES = ("FullStop", "LiveMigration", "RollingPatch")

RUNTIME_CATALOG = {
    "3.0.0": "deprecated",
    "3.1.0": "skipped",
    "3.1.1": "supported",
    "4.0.0": "supported",
}

MIGRATION_STAGES = {
    "FullStop": ["Migrate"],
    "RollingPatch": ["Migrate"],
    "LiveMigration": ["Prepare", "Replicate", "Switchover"],
}


def version_tuple(v):
    m = SEMVER_RE.match(v) if isinstance(v, str) else None
    return tuple(int(x) for x in m.groups()) if m else None


def runtime_warnings(spec):
    runtime = spec.get("runtime")
    if isinstance(runtime, str) and RUNTIME_CATALOG.get(runtime) == "deprecated":
        return [{"field": "spec.runtime", "message": f"runtime version '{runtime}' is deprecated"}]
    return []


class CommandError(Exception):
    def __init__(self, errors):
        super().__init__("command failed")
        self.errors = errors


def error(field, type_, message):
    return {"field": field, "type": type_, "message": message}


# --------------------------------------------------------------------- storage


def state_path():
    return os.environ.get(STATE_ENV) or os.path.join(os.getcwd(), DEFAULT_STATE_FILE)


VAULTS_KEY = "_vaults"  # reserved: cannot collide with valid mesh names


def _read_raw():
    path = state_path()
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    return data if isinstance(data, dict) else {}


def _write_raw(data):
    path = state_path()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
    os.replace(tmp, path)


OPS_KEYS = {"task": "_tasks", "snapshot": "_snapshots", "recovery": "_recoveries"}


def load_db():
    """Return (meshes, vaults) dictionaries keyed by metadata.name."""
    raw = _read_raw()
    vaults = raw.pop(VAULTS_KEY, {})
    for key in OPS_KEYS.values():
        raw.pop(key, None)
    return raw, vaults if isinstance(vaults, dict) else {}


def save_db(meshes, vaults):
    raw = _read_raw()
    data = dict(meshes)
    data[VAULTS_KEY] = vaults
    for key in OPS_KEYS.values():
        if isinstance(raw.get(key), dict):
            data[key] = raw[key]
    _write_raw(data)


def load_ops():
    """Return {kind: {name: record}} for the one-shot kinds."""
    raw = _read_raw()
    out = {}
    for kind, key in OPS_KEYS.items():
        value = raw.get(key)
        out[kind] = value if isinstance(value, dict) else {}
    return out


def save_ops(ops):
    raw = _read_raw()
    for kind, key in OPS_KEYS.items():
        raw[key] = ops[kind]
    _write_raw(raw)


def load_state():
    return load_db()[0]


def save_state(state):
    vaults = load_db()[1]
    save_db(state, vaults)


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


DIGEST_ALGORITHMS = ("SHA-256", "SHA-384", "SHA-512")
DEFAULT_DIGEST = "SHA-256"
ENCRYPTION_SOURCES = ("None", "Secret", "Service")
CLIENT_MODES = ("None", "Authenticate", "Validate")


def _bool_field(obj, key, default, field, errors):
    value = obj.get(key)
    if value is None:
        return default
    if not isinstance(value, bool):
        errors.append(error(field, "invalid", f"{field} must be a boolean"))
    return value


def _present(obj, key):
    return obj.get(key) is not None


def build_access(access_in, errors):
    access = {}

    # authentication
    auth_in = _mapping(access_in.get("authentication"))
    base = "spec.access.authentication"
    enabled = _bool_field(auth_in, "enabled", True, f"{base}.enabled", errors)
    auth = {"enabled": enabled}
    digest_field = f"{base}.digestAlgorithm"
    cred_field = "spec.access.credentialRef"
    if enabled is False:
        if _present(auth_in, "digestAlgorithm"):
            errors.append(error(digest_field, "forbidden",
                                f"{digest_field} is forbidden when authentication is disabled"))
        if _present(access_in, "credentialRef"):
            errors.append(error(cred_field, "forbidden",
                                f"{cred_field} is forbidden when authentication is disabled"))
    else:
        digest = auth_in.get("digestAlgorithm")
        if digest is None:
            digest = DEFAULT_DIGEST
        if not isinstance(digest, str) or digest not in DIGEST_ALGORITHMS:
            errors.append(error(digest_field, "invalid",
                                f"{digest_field} must be one of {', '.join(DIGEST_ALGORITHMS)}, got {digest!r}"))
        auth["digestAlgorithm"] = digest
        if _present(access_in, "credentialRef"):
            access["credentialRef"] = access_in["credentialRef"]
    access["authentication"] = auth

    # permissions
    perm_in = _mapping(access_in.get("permissions"))
    pbase = "spec.access.permissions"
    p_enabled = _bool_field(perm_in, "enabled", False, f"{pbase}.enabled", errors)
    permissions = {"enabled": p_enabled}
    if p_enabled is True:
        roles = perm_in.get("roles")
        rfield = f"{pbase}.roles"
        if not isinstance(roles, list) or not roles:
            if roles is not None and not isinstance(roles, list):
                errors.append(error(rfield, "invalid", f"{rfield} must be an array"))
            else:
                errors.append(error(rfield, "required",
                                    f"{rfield} must contain at least one role when permissions are enabled"))
        else:
            seen = set()
            dup = False
            for i, role in enumerate(roles):
                ifield = f"{rfield}[{i}]"
                if not isinstance(role, dict):
                    errors.append(error(ifield, "invalid", f"{ifield} must be an object"))
                    continue
                rname = role.get("name")
                if rname is None or rname == "":
                    errors.append(error(f"{ifield}.name", "required", f"{ifield}.name is required"))
                elif not isinstance(rname, str):
                    errors.append(error(f"{ifield}.name", "invalid", f"{ifield}.name must be a string"))
                else:
                    if rname in seen:
                        dup = True
                    seen.add(rname)
                perms = role.get("permissions")
                pf = f"{ifield}.permissions"
                if perms is None or perms == []:
                    errors.append(error(pf, "required", f"{pf} must contain at least one permission"))
                elif not isinstance(perms, list) or not all(
                    isinstance(p, str) and p != "" for p in perms
                ):
                    errors.append(error(pf, "invalid", f"{pf} must be an array of non-empty strings"))
            if dup:
                errors.append(error(rfield, "duplicate", f"{rfield} contains duplicate role names"))
            permissions["roles"] = roles
    access["permissions"] = permissions

    # encryption
    enc_in = _mapping(access_in.get("encryption"))
    ebase = "spec.access.encryption"
    source = enc_in.get("source")
    if source is None:
        source = "None"
    mode = enc_in.get("clientMode")
    if mode is None:
        mode = "None"
    encryption = {"source": source, "clientMode": mode}
    source_ok = isinstance(source, str) and source in ENCRYPTION_SOURCES
    if not source_ok:
        errors.append(error(f"{ebase}.source", "invalid",
                            f"{ebase}.source must be one of {', '.join(ENCRYPTION_SOURCES)}, got {source!r}"))
    if not (isinstance(mode, str) and mode in CLIENT_MODES):
        errors.append(error(f"{ebase}.clientMode", "invalid",
                            f"{ebase}.clientMode must be one of {', '.join(CLIENT_MODES)}, got {mode!r}"))
    elif source_ok and source == "None" and mode != "None":
        errors.append(error(f"{ebase}.clientMode", "invalid",
                            f"{ebase}.clientMode {mode!r} requires an encryption source other than 'None'"))
    for key in ("certRef", "certServiceRef"):
        if _present(enc_in, key):
            encryption[key] = enc_in[key]
    if source_ok:
        required = {"None": None, "Secret": "certRef", "Service": "certServiceRef"}[source]
        for key in ("certRef", "certServiceRef"):
            field = f"{ebase}.{key}"
            if key == required:
                if not _present(enc_in, key) or enc_in[key] == "":
                    errors.append(error(field, "required", f"{field} is required when source is {source!r}"))
            elif _present(enc_in, key):
                errors.append(error(field, "forbidden", f"{field} is forbidden when source is {source!r}"))
    access["encryption"] = encryption
    return access


def build_quantities(spec_in, errors):
    """Validate spec.resources (memory defaulted, cpu optional)."""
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
    return resources


def _port_ok(value):
    return not isinstance(value, bool) and isinstance(value, int) and 1 <= value <= 65535


def build_exposure(exposure_in, errors):
    if not isinstance(exposure_in, dict):
        errors.append(error("spec.exposure", "invalid", "spec.exposure must be a mapping"))
        return None
    type_ = exposure_in.get("type")
    if type_ is None or type_ == "":
        errors.append(error("spec.exposure.type", "required", "spec.exposure.type is required"))
        return None
    if not isinstance(type_, str) or type_ not in EXPOSURE_FIELDS:
        errors.append(
            error("spec.exposure.type", "invalid",
                  "spec.exposure.type must be one of 'Gateway', 'DirectPort', 'Balancer'")
        )
        return None
    allowed = EXPOSURE_FIELDS[type_]
    exposure = {"type": type_}
    for key in exposure_in:
        if key == "type":
            continue
        field = f"spec.exposure.{key}"
        if key not in allowed:
            if key in EXPOSURE_ALL_FIELDS:
                errors.append(error(field, "forbidden",
                                    f"field '{field}' is forbidden for exposure type '{type_}'"))
            else:
                errors.append(error(field, "forbidden", f"field '{field}' is forbidden"))
    if "hostname" in allowed and exposure_in.get("hostname") is not None:
        hostname = exposure_in["hostname"]
        if not isinstance(hostname, str) or hostname == "":
            errors.append(error("spec.exposure.hostname", "invalid", "must be a non-empty string"))
        exposure["hostname"] = hostname
    if "annotations" in allowed and exposure_in.get("annotations") is not None:
        annotations = exposure_in["annotations"]
        if not isinstance(annotations, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in annotations.items()
        ):
            errors.append(error("spec.exposure.annotations", "invalid",
                                "must be a mapping of string to string"))
        exposure["annotations"] = annotations
    if "port" in allowed:
        port = exposure_in.get("port")
        if port is None:
            port = DEFAULT_EXPOSURE_PORT
        if not _port_ok(port):
            errors.append(error("spec.exposure.port", "invalid",
                                f"spec.exposure.port must be an integer between 1 and 65535, got {port!r}"))
        exposure["port"] = port
    if "directPort" in allowed and exposure_in.get("directPort") is not None:
        direct = exposure_in["directPort"]
        if not _port_ok(direct):
            errors.append(error("spec.exposure.directPort", "invalid",
                                f"spec.exposure.directPort must be an integer between 1 and 65535, got {direct!r}"))
        exposure["directPort"] = direct
    return exposure


def connection_details(name, spec):
    exposure = spec.get("exposure")
    if not exposure:
        return None
    type_ = exposure.get("type")
    if type_ == "Gateway":
        host, port = exposure.get("hostname") or name, GATEWAY_PORT
    elif type_ == "DirectPort":
        host = name
        port = exposure.get("directPort")
        if port is None:
            port = exposure.get("port", DEFAULT_EXPOSURE_PORT)
    else:
        host, port = f"{name}-external", exposure.get("port", DEFAULT_EXPOSURE_PORT)
    return {"host": host, "port": port, "protocol": "https"}


def management_details(name, spec):
    if not _mapping(spec.get("management")).get("enabled"):
        return None
    return {"host": f"{name}-admin", "port": MANAGEMENT_PORT, "protocol": "https"}


def build_resource(doc, errors, allow_zero=False):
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
    if instances is None:
        instances = 1
    min_instances = 0 if allow_zero else 1
    instances_ok = (
        not isinstance(instances, bool) and isinstance(instances, int) and instances >= min_instances
    )
    if not instances_ok:
        errors.append(
            error(
                "spec.instances",
                "invalid",
                f"spec.instances must be an integer >= {min_instances}, got {instances!r}",
            )
        )
    spec["instances"] = instances

    # runtime
    if "runtime" in spec_in:
        runtime = spec_in["runtime"]
        if not isinstance(runtime, str) or not SEMVER_RE.match(runtime):
            errors.append(
                error("spec.runtime", "invalid", "spec.runtime must be a semantic version major.minor.patch")
            )
        elif runtime not in RUNTIME_CATALOG:
            errors.append(
                error("spec.runtime", "invalid", f"runtime version '{runtime}' is not in the runtime catalog")
            )
        elif RUNTIME_CATALOG[runtime] == "skipped":
            errors.append(
                error("spec.runtime", "invalid", f"runtime version '{runtime}' is skipped and cannot be targeted")
            )
        spec["runtime"] = runtime

    # resources
    spec["resources"] = build_quantities(spec_in, errors)

    # access
    spec["access"] = build_access(_mapping(spec_in.get("access")), errors)

    # migration
    migration_in = _mapping(spec_in.get("migration"))
    strategy = migration_in.get("strategy", DEFAULT_STRATEGY)
    if strategy is None:
        strategy = DEFAULT_STRATEGY
    if not isinstance(strategy, str) or strategy not in ALLOWED_STRATEGIES:
        errors.append(
            error("spec.migration.strategy", "invalid",
                  "spec.migration.strategy must be one of 'FullStop', 'LiveMigration', 'RollingPatch'")
        )
    spec["migration"] = {"strategy": strategy}

    # regions
    regions = spec_in.get("regions")
    if regions is not None:
        spec["regions"] = build_regions(regions, errors)
        if strategy == "LiveMigration":
            errors.append(
                error("spec.migration.strategy", "invalid",
                      "LiveMigration strategy is not supported with multi-region topology")
            )

    # placement
    spec["placement"] = build_placement(spec_in, errors)

    # config bundle
    # Present means it must be a string; an explicit null on create is invalid
    # (update removes a null ref from the merged spec before validation).
    if "configBundleRef" in spec_in:
        ref = spec_in["configBundleRef"]
        if not isinstance(ref, str) or ref == "":
            errors.append(error("spec.configBundleRef", "invalid", "spec.configBundleRef must be a non-empty string"))
        else:
            spec["configBundleRef"] = ref

    # extensions
    if spec_in.get("extensions") is not None:
        spec["extensions"] = build_extensions(spec_in["extensions"], errors)

    # network
    network_in = _mapping(spec_in.get("network"))
    storage_in = _mapping(network_in.get("storage"))
    storage = {}
    size = storage_in.get("size")
    if size is None:
        size = DEFAULT_STORAGE_SIZE
    if parse_memory(size) is None:
        errors.append(
            error("spec.network.storage.size", "invalid", f"invalid storage size: {size!r}")
        )
    elif not isinstance(size, str):
        size = str(size)
    storage["size"] = size
    ephemeral = storage_in.get("ephemeral")
    if ephemeral is None:
        ephemeral = False
    if not isinstance(ephemeral, bool):
        errors.append(error("spec.network.storage.ephemeral", "invalid", "must be a boolean"))
    storage["ephemeral"] = ephemeral
    class_name = storage_in.get("className")
    if class_name is not None:
        if not isinstance(class_name, str) or class_name == "":
            errors.append(
                error("spec.network.storage.className", "invalid", "must be a non-empty string")
            )
        storage["className"] = class_name
    rf = network_in.get("replicationFactor")
    if rf is None:
        rf = default_replication_factor(instances if instances_ok else 1)
    if isinstance(rf, bool) or not isinstance(rf, int):
        errors.append(
            error("spec.network.replicationFactor", "invalid",
                  f"spec.network.replicationFactor must be an integer, got {rf!r}")
        )
    elif rf < 1:
        errors.append(
            error("spec.network.replicationFactor", "invalid",
                  f"spec.network.replicationFactor is {rf}, must be at least 1")
        )
    elif instances_ok and instances > 0 and rf > instances:
        errors.append(
            error("spec.network.replicationFactor", "invalid",
                  f"spec.network.replicationFactor is {rf}, must not exceed spec.instances ({instances})")
        )
    spec["network"] = {"replicationFactor": rf, "storage": storage}

    # management
    if spec_in.get("management") is not None:
        management_in = _mapping(spec_in.get("management"))
        spec["management"] = {
            "enabled": _bool_field(management_in, "enabled", False, "spec.management.enabled", errors)
        }

    # exposure
    if spec_in.get("exposure") is not None:
        exposure = build_exposure(spec_in["exposure"], errors)
        if exposure is not None:
            spec["exposure"] = exposure

    meta_out = {"name": name}
    if metadata.get("tags") is not None:
        tags = metadata["tags"]
        if not isinstance(tags, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in tags.items()
        ):
            errors.append(error("metadata.tags", "invalid", "metadata.tags must be a map of strings to strings"))
        else:
            meta_out["tags"] = dict(tags)

    return {"metadata": meta_out, "spec": spec, "status": {"state": "Running"}}


# ------------------------------------------------------------ regions etc.

EXPOSE_TYPES = ("Internal", "DirectPort", "Balancer", "Gateway")
REGION_PROTOCOLS = ("TLSv1.2", "TLSv1.3")
KEY_STORES = ("transportKeyStore", "relayKeyStore", "trustStore")
KEY_STORE_FIELDS = ("secretRef", "alias", "filename")
REMOTE_OPTIONAL = ("credentialRef", "namespace", "clusterRef")


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _nonempty_str(v):
    return isinstance(v, str) and v != ""


def build_key_store(store_in, field, errors):
    if not isinstance(store_in, dict):
        errors.append(error(field, "invalid", f"{field} must be an object"))
        return store_in
    out = {}
    for key in KEY_STORE_FIELDS:
        value = store_in.get(key)
        if value is None or value == "":
            errors.append(error(f"{field}.{key}", "required", f"{field}.{key} is required"))
        elif not isinstance(value, str):
            errors.append(error(f"{field}.{key}", "invalid", f"{field}.{key} must be a string"))
        else:
            out[key] = value
    return out


def build_region_encryption(enc_in, expose_type, errors):
    base = "spec.regions.local.encryption"
    if enc_in is None:
        if expose_type == "Gateway":
            errors.append(error(f"{base}.transportKeyStore", "required",
                                "transportKeyStore is required when expose type is 'Gateway'"))
        return None
    if not isinstance(enc_in, dict):
        errors.append(error(base, "invalid", f"{base} must be an object"))
        return None
    out = {}
    protocol = enc_in.get("protocol")
    if protocol is None:
        protocol = "TLSv1.3"
    if protocol not in REGION_PROTOCOLS:
        errors.append(error(f"{base}.protocol", "invalid",
                            f"{base}.protocol must be one of 'TLSv1.2', 'TLSv1.3'"))
    out["protocol"] = protocol
    for store in KEY_STORES:
        if enc_in.get(store) is not None:
            out[store] = build_key_store(enc_in[store], f"{base}.{store}", errors)
    if expose_type == "Gateway" and "transportKeyStore" not in out:
        errors.append(error(f"{base}.transportKeyStore", "required",
                            "transportKeyStore is required when expose type is 'Gateway'"))
    return out


def build_discovery(disc_in, errors):
    base = "spec.regions.local.discovery"
    default_hb = {"enabled": True, "interval": 10000, "timeout": 30000}
    if disc_in is None:
        return {"type": "relay", "heartbeat": default_hb}
    if not isinstance(disc_in, dict):
        errors.append(error(base, "invalid", f"{base} must be an object"))
        return {"type": "relay", "heartbeat": default_hb}
    dtype = disc_in.get("type")
    if dtype is None:
        dtype = "relay"
    if dtype != "relay":
        errors.append(error(f"{base}.type", "invalid", f"{base}.type must be 'relay'"))
    hb_in = disc_in.get("heartbeat")
    hb = dict(default_hb)
    if hb_in is not None:
        if not isinstance(hb_in, dict):
            errors.append(error(f"{base}.heartbeat", "invalid", f"{base}.heartbeat must be an object"))
            hb_in = {}
        for key, value in hb_in.items():
            if value is not None and key in hb:
                hb[key] = value
    valid = True
    if not isinstance(hb["enabled"], bool):
        errors.append(error(f"{base}.heartbeat.enabled", "invalid", "must be a boolean"))
    for key in ("interval", "timeout"):
        if not _is_int(hb[key]) or hb[key] <= 0:
            errors.append(error(f"{base}.heartbeat.{key}", "invalid", "must be a positive integer"))
            valid = False
    if valid and hb["interval"] >= hb["timeout"]:
        errors.append(error(f"{base}.heartbeat", "invalid",
                            "heartbeat interval must be strictly less than heartbeat timeout"))
    return {"type": dtype, "heartbeat": hb}


def build_regions(regions_in, errors):
    if not isinstance(regions_in, dict):
        errors.append(error("spec.regions", "invalid", "spec.regions must be an object"))
        return regions_in
    out = {}
    local_in = regions_in.get("local")
    if local_in is None:
        errors.append(error("spec.regions.local", "required", "spec.regions.local is required"))
    elif not isinstance(local_in, dict):
        errors.append(error("spec.regions.local", "invalid", "spec.regions.local must be an object"))
    else:
        local = {}
        name = local_in.get("name")
        if name is None or name == "":
            errors.append(error("spec.regions.local.name", "required", "spec.regions.local.name is required"))
        elif not isinstance(name, str):
            errors.append(error("spec.regions.local.name", "invalid", "spec.regions.local.name must be a string"))
        local["name"] = name
        expose_in = local_in.get("expose")
        expose_type = expose_in.get("type") if isinstance(expose_in, dict) else None
        if expose_type is None or expose_type == "":
            errors.append(error("spec.regions.local.expose.type", "required",
                                "spec.regions.local.expose.type is required"))
        elif expose_type not in EXPOSE_TYPES:
            errors.append(error("spec.regions.local.expose.type", "invalid",
                                "spec.regions.local.expose.type must be one of "
                                "'Internal', 'DirectPort', 'Balancer', 'Gateway'"))
        local["expose"] = {"type": expose_type}
        if "maxRelayNodes" in local_in:
            mrn = local_in["maxRelayNodes"]
            if not _is_int(mrn) or mrn <= 0:
                errors.append(error("spec.regions.local.maxRelayNodes", "invalid",
                                    "spec.regions.local.maxRelayNodes must be an integer greater than 0"))
            local["maxRelayNodes"] = mrn
        enc = build_region_encryption(local_in.get("encryption"), expose_type, errors)
        if enc is not None:
            local["encryption"] = enc
        local["discovery"] = build_discovery(local_in.get("discovery"), errors)
        out["local"] = local
    remotes_in = regions_in.get("remotes")
    if remotes_in is not None:
        if not isinstance(remotes_in, list):
            errors.append(error("spec.regions.remotes", "invalid", "spec.regions.remotes must be an array"))
        else:
            remotes = []
            seen = set()
            for i, entry in enumerate(remotes_in):
                field = f"spec.regions.remotes[{i}]"
                if not isinstance(entry, dict):
                    errors.append(error(field, "invalid", f"{field} must be an object"))
                    continue
                remote = {}
                for key in ("name", "url"):
                    value = entry.get(key)
                    if value is None or value == "":
                        errors.append(error(f"{field}.{key}", "required", f"{field}.{key} is required"))
                    elif not isinstance(value, str):
                        errors.append(error(f"{field}.{key}", "invalid", f"{field}.{key} must be a string"))
                    else:
                        remote[key] = value
                name = remote.get("name")
                if name is not None:
                    if name in seen:
                        errors.append(error(f"{field}.name", "duplicate", f"duplicate remote name '{name}'"))
                    seen.add(name)
                for key in REMOTE_OPTIONAL:
                    value = entry.get(key)
                    if value is not None:
                        if not isinstance(value, str):
                            errors.append(error(f"{field}.{key}", "invalid", f"{field}.{key} must be a string"))
                        remote[key] = value
                remotes.append(remote)
            out["remotes"] = remotes
    return out


def build_placement(spec_in, errors):
    placement_in = spec_in.get("placement")
    affinity = {"type": "preferred", "scope": "node"}
    if placement_in is not None:
        if not isinstance(placement_in, dict):
            errors.append(error("spec.placement", "invalid", "spec.placement must be an object"))
        else:
            aff_in = placement_in.get("affinity")
            if aff_in is not None:
                if not isinstance(aff_in, dict):
                    errors.append(error("spec.placement.affinity", "invalid",
                                        "spec.placement.affinity must be an object"))
                else:
                    t = aff_in.get("type")
                    if t is not None:
                        if t not in ("preferred", "required"):
                            errors.append(error("spec.placement.affinity.type", "invalid",
                                                "spec.placement.affinity.type must be 'preferred' or 'required'"))
                        affinity["type"] = t
                    s = aff_in.get("scope")
                    if s is not None:
                        if s not in ("node", "zone"):
                            errors.append(error("spec.placement.affinity.scope", "invalid",
                                                "spec.placement.affinity.scope must be 'node' or 'zone'"))
                        affinity["scope"] = s
    return {"affinity": affinity}


def build_extensions(ext_in, errors):
    if not isinstance(ext_in, list):
        errors.append(error("spec.extensions", "invalid", "spec.extensions must be an array"))
        return ext_in
    out = []
    for i, entry in enumerate(ext_in):
        field = f"spec.extensions[{i}]"
        if not isinstance(entry, dict):
            errors.append(error(field, "invalid", "exactly one of 'url' or 'artifact' must be set"))
            continue
        has_url = entry.get("url") is not None
        has_art = entry.get("artifact") is not None
        if has_url == has_art:
            errors.append(error(field, "invalid", "exactly one of 'url' or 'artifact' must be set"))
        ext = {}
        for key in ("url", "artifact", "integrity"):
            value = entry.get(key)
            if value is not None:
                if not isinstance(value, str):
                    errors.append(error(f"{field}.{key}", "invalid", f"{field}.{key} must be a string"))
                ext[key] = value
        out.append(ext)
    return out


def region_warnings(spec):
    local = _mapping(_mapping(spec.get("regions")).get("local"))
    enc = local.get("encryption")
    if isinstance(enc, dict) and "trustStore" not in enc:
        return [{"field": "spec.regions.local.encryption.trustStore",
                 "message": "trustStore is not set; remote region certificates will not be verified"}]
    return []


TELEMETRY_LABEL_TAGS = (
    ("targetLabels", "mesh.io/targetLabels"),
    ("probeTargetLabels", "mesh.io/probeTargetLabels"),
    ("instanceLabels", "mesh.io/instanceLabels"),
)


def telemetry_probe(metadata):
    tags = metadata.get("tags") or {}
    if tags.get("mesh.io/telemetry") == "false":
        return {"enabled": False}
    probe = {"enabled": True}
    labels = {}
    for key, tag in TELEMETRY_LABEL_TAGS:
        if tag in tags:
            labels[key] = [p.strip() for p in tags[tag].split(",") if p.strip()]
    if labels:
        probe["labels"] = labels
    return probe


def sync_region_conditions(status, spec):
    if spec.get("regions") is not None:
        for t in ("DiscoveryRelayReady", "RegionViewFormed"):
            if not has_condition(status, t):
                set_condition(status, condition(t, "False", ""))
    else:
        clear_condition(status, "DiscoveryRelayReady")
        clear_condition(status, "RegionViewFormed")


# ---------------------------------------------------------------------- input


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


# ------------------------------------------------------------------- status

INTERNAL = "_internal"


def condition(type_, status="True", message=""):
    return {"type": type_, "status": status, "message": message}


def set_condition(status, cond):
    conds = [c for c in status["conditions"] if c["type"] != cond["type"]]
    conds.append(cond)
    status["conditions"] = sorted(conds, key=lambda c: c["type"])


def clear_condition(status, type_):
    status["conditions"] = [c for c in status["conditions"] if c["type"] != type_]


def has_condition(status, type_):
    return any(c["type"] == type_ for c in status["conditions"])


def initial_status(instances):
    return {
        "state": "Running" if instances > 0 else "Stopped",
        "stable": True,
        "instances": {"ready": instances, "starting": 0, "stopped": 0},
        "conditions": [condition("Healthy"), condition("PrechecksPassed")],
    }


def settle(record):
    """Resolve transient states (scaling/starting). Returns True if changed."""
    if not record.get(INTERNAL, {}).get("pending"):
        return False
    status = record["status"]
    count = record["spec"]["instances"]
    if count > 0:
        status["instances"]["ready"] = count
        status["instances"]["starting"] = 0
    clear_condition(status, "Scaling")
    status["stable"] = not migration_active(status)
    record[INTERNAL]["pending"] = False
    record[INTERNAL]["transition"] = None
    return True


def migration_active(status):
    return any(c["type"] == "Migration" and c["status"] == "True" for c in status.get("conditions", []))


def compute_stable(status):
    conds = {c["type"]: c["status"] for c in status.get("conditions", [])}
    return (
        conds.get("Healthy") == "True"
        and conds.get("PrechecksPassed") == "True"
        and conds.get("GracefulShutdown", "False") == "False"
        and conds.get("Scaling", "False") == "False"
        and conds.get("Migration", "False") == "False"
    )


def spec_warnings(spec):
    return runtime_warnings(spec) + region_warnings(spec)


def with_warnings(out, warnings):
    if warnings:
        out["warnings"] = sorted(warnings, key=lambda w: (w["field"], w["message"]))
    return out


def render(record):
    out = {k: v for k, v in record.items() if k != INTERNAL}
    out = json.loads(json.dumps(out))
    name = out["metadata"]["name"]
    out["status"].pop("connectionDetails", None)
    out["status"].pop("managementConnectionDetails", None)
    details = connection_details(name, out["spec"])
    if details is not None:
        out["status"]["connectionDetails"] = details
    out["status"]["telemetryProbe"] = telemetry_probe(out["metadata"])
    mgmt = management_details(name, out["spec"])
    if mgmt is not None:
        out["status"]["managementConnectionDetails"] = mgmt
    storage = out["spec"]["network"]["storage"]
    if storage.get("ephemeral"):
        out["spec"]["network"]["storage"] = {"ephemeral": True}
    return out


def deep_merge(base, patch):
    result = dict(base)
    for key, value in patch.items():
        if value is None:
            continue
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


# -------------------------------------------------------------------- commands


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
    resource["status"] = initial_status(resource["spec"]["instances"])
    sync_region_conditions(resource["status"], resource["spec"])
    rf_in = _mapping(_mapping(_mapping(doc.get("spec")).get("network"))).get("replicationFactor")
    resource[INTERNAL] = {"pending": False, "rfDefaulted": rf_in is None}
    state[name] = resource
    save_state(state)
    return with_warnings(render(resource), spec_warnings(resource["spec"]))


def cmd_update(path):
    doc = load_yaml(path)
    name = _mapping(doc.get("metadata")).get("name")
    state = load_state()
    if not isinstance(name, str) or name not in state:
        raise CommandError([error("metadata.name", "not_found", f"mesh '{name}' not found")])
    stored = state[name]
    settle(stored)
    old_spec = stored["spec"]
    old_status = stored["status"]
    upd_spec = doc.get("spec")
    upd_spec = dict(upd_spec) if isinstance(upd_spec, dict) else {}
    errors = []

    # immutable storage size
    upd_storage = _mapping(_mapping(upd_spec.get("network")).get("storage"))
    new_size = upd_storage.get("size")
    old_size = old_spec["network"]["storage"]["size"]
    if new_size is not None:
        parsed = parse_memory(new_size)
        if parsed is not None and parsed != parse_memory(old_size):
            field = "spec.network.storage.size"
            errors.append(error(field, "immutable", f"field '{field}' is immutable after creation"))
            upd_spec = deep_merge(upd_spec, {"network": {"storage": {"size": old_size}}})

    stopped = has_condition(old_status, "GracefulShutdown")
    # An explicit `instances: null`, or an update carrying no spec fields at all,
    # resumes a stopped mesh using status.desiredInstancesOnResume. An update
    # that only changes other fields keeps the stored instance count (merge
    # rules), so the mesh stays stopped.
    inst_missing = (
        "instances" in upd_spec and upd_spec["instances"] is None
    ) or not upd_spec
    # The merged state (stored spec, including its defaults, plus the patch)
    # is revalidated as a whole.
    merged = deep_merge(old_spec, upd_spec)
    # exposure is merged like the rest of the spec, so fields of a previous mode
    # carry over and are revalidated against the new mode (forbidden fields are
    # reported). Only the create-time default port is not carried over on a
    # mode change, since it was never set by the user.
    upd_exp = upd_spec.get("exposure")
    old_exp = old_spec.get("exposure")
    if isinstance(upd_exp, dict) and isinstance(old_exp, dict):
        base_exp = dict(old_exp)
        new_type = upd_exp.get("type")
        if (
            new_type is not None
            and new_type != old_exp.get("type")
            and base_exp.get("port") == DEFAULT_EXPOSURE_PORT
            and upd_exp.get("port") is None
        ):
            base_exp.pop("port", None)
        merged["exposure"] = deep_merge(base_exp, upd_exp)
        if "type" in upd_exp and upd_exp["type"] in (None, ""):
            merged["exposure"]["type"] = upd_exp["type"]

    # management endpoint cannot be toggled after creation
    old_mgmt = _mapping(old_spec.get("management")).get("enabled", False)
    new_mgmt = _mapping(upd_spec.get("management")).get("enabled")
    if isinstance(new_mgmt, bool) and new_mgmt != old_mgmt:
        field = "spec.management.enabled"
        errors.append(error(field, "immutable", f"field '{field}' is immutable after creation"))
        merged["management"] = {"enabled": old_mgmt}
    if stopped and inst_missing:
        merged["instances"] = old_status.get("desiredInstancesOnResume", 1)

    # A defaulted replication factor is kept as-is (create-time defaults are not
    # re-run); it is only lowered when it would exceed a reduced instance count.
    rf_explicit = _mapping(upd_spec.get("network")).get("replicationFactor") is not None
    rf_defaulted = stored.get(INTERNAL, {}).get("rfDefaulted", False) and not rf_explicit
    new_inst = merged.get("instances")
    old_rf = old_spec["network"].get("replicationFactor")
    if (
        rf_defaulted
        and isinstance(new_inst, int)
        and not isinstance(new_inst, bool)
        and 0 < new_inst < old_rf
    ):
        merged["network"] = dict(merged["network"], replicationFactor=new_inst)

    # Region encryption: an explicit null clears it, and changing the local
    # expose type without re-declaring encryption drops the stored section, so
    # key stores of a previous mode do not silently carry over (a Gateway
    # transport key store must then be provided again).
    upd_local = _mapping(_mapping(upd_spec.get("regions")).get("local"))
    old_local = _mapping(_mapping(old_spec.get("regions")).get("local"))
    merged_local = _mapping(_mapping(merged.get("regions")).get("local"))
    if upd_local and isinstance(merged.get("regions"), dict):
        new_type = _mapping(upd_local.get("expose")).get("type")
        old_type = _mapping(old_local.get("expose")).get("type")
        clear = ("encryption" in upd_local and upd_local["encryption"] is None) or (
            "encryption" not in upd_local and new_type is not None and new_type != old_type
        )
        upd_enc = upd_local.get("encryption")
        if clear and "encryption" in merged_local:
            merged_local = dict(merged_local)
            merged_local.pop("encryption")
            merged["regions"] = dict(merged["regions"], local=merged_local)
        elif isinstance(upd_enc, dict):
            if new_type is not None and new_type != old_type:
                # Expose type changed: the re-declared encryption section
                # replaces the stored one (no carry-over of previous key stores).
                enc = {k: v for k, v in upd_enc.items() if v is not None}
            else:
                enc = _mapping(merged_local.get("encryption"))
                enc = {k: v for k, v in enc.items()
                       if not (k in upd_enc and upd_enc[k] is None)}
            merged_local = dict(merged_local, encryption=enc)
            merged["regions"] = dict(merged["regions"], local=merged_local)

    if "configBundleRef" in upd_spec and upd_spec["configBundleRef"] is None:
        merged.pop("configBundleRef", None)
    upd_meta = _mapping(doc.get("metadata"))
    meta = {"name": name}
    if "tags" in upd_meta:
        if upd_meta["tags"] is not None:
            meta["tags"] = upd_meta["tags"]
    elif "tags" in stored["metadata"]:
        meta["tags"] = stored["metadata"]["tags"]
    resource = build_resource({"metadata": meta, "spec": merged}, errors, allow_zero=True)
    migration_action = check_version_change(old_spec, old_status, resource["spec"], errors)
    if errors:
        raise CommandError(errors)

    new_spec = resource["spec"]
    old_ref = old_spec.get("configBundleRef")
    new_ref = new_spec.get("configBundleRef")
    config_refresh = None
    if old_ref != new_ref:
        config_refresh = {"currentRef": new_ref, "pending": True, "previousRef": old_ref}
    old_count = old_spec["instances"]
    new_count = new_spec["instances"]
    status = json.loads(json.dumps(old_status))
    pending = False
    transition = None
    if stopped and new_count > 0:
        # resume
        clear_condition(status, "GracefulShutdown")
        status.pop("desiredInstancesOnResume", None)
        status["instances"] = {"ready": 0, "starting": new_count, "stopped": 0}
        status["state"] = "Running"
        status["stable"] = False
        pending = True
        transition = "resume"
    elif new_count == 0 and old_count > 0:
        # stop
        set_condition(status, condition("GracefulShutdown"))
        status["desiredInstancesOnResume"] = old_count
        status["instances"] = {"ready": 0, "starting": 0, "stopped": old_count}
        status["state"] = "Stopped"
        status["stable"] = False
        pending = True
    elif new_count > old_count:
        set_condition(
            status,
            condition("Scaling", "True", f"scaling up from {old_count} to {new_count} instances"),
        )
        status["instances"] = {"ready": old_count, "starting": new_count - old_count, "stopped": 0}
        status["state"] = "Running"
        status["stable"] = False
        pending = True
    elif 0 < new_count < old_count:
        set_condition(
            status,
            condition("Scaling", "True", f"scaling down from {old_count} to {new_count} instances"),
        )
        status["instances"] = {"ready": new_count, "starting": 0, "stopped": 0}
        status["state"] = "Running"
        status["stable"] = False
        pending = True

    if migration_action == "start":
        old_rt, new_rt = old_spec["runtime"], new_spec["runtime"]
        set_condition(status, condition("Migration", "True", ""))
        status["migration"] = {
            "sourceRuntime": old_rt,
            "stage": MIGRATION_STAGES[new_spec["migration"]["strategy"]][0],
            "targetRuntime": new_rt,
        }
    elif migration_action == "rollback":
        clear_condition(status, "Migration")
        status.pop("migration", None)
    if migration_active(status):
        status["stable"] = False
    elif migration_action == "rollback" and not pending:
        status["stable"] = compute_stable(status)

    sync_region_conditions(status, new_spec)
    resource["status"] = status
    resource[INTERNAL] = {
        "pending": pending,
        "rfDefaulted": rf_defaulted,
        "transition": transition,
    }
    state[name] = resource
    save_state(state)
    out = render(resource)
    if config_refresh is not None:
        out["status"]["configRefresh"] = config_refresh
    return with_warnings(out, spec_warnings(new_spec))


def check_version_change(old_spec, old_status, new_spec, errors):
    """Validate runtime/strategy transitions. Returns 'start', 'rollback' or None."""
    old_rt = old_spec.get("runtime")
    new_rt = new_spec.get("runtime")
    old_strategy = old_spec["migration"]["strategy"]
    new_strategy = new_spec["migration"]["strategy"]
    if migration_active(old_status):
        action = None
        if new_strategy != old_strategy and new_strategy in ALLOWED_STRATEGIES:
            errors.append(error("spec.migration.strategy", "invalid",
                                "cannot change migration strategy while a migration is in progress"))
        if new_rt != old_rt:
            source = old_status.get("migration", {}).get("sourceRuntime")
            if old_strategy == "LiveMigration" and new_rt == source:
                action = "rollback"
            else:
                errors.append(error("spec.runtime", "invalid",
                                    "cannot change runtime version while a migration is in progress"))
        return action
    if old_rt is None or new_rt is None or old_rt == new_rt:
        return None
    if RUNTIME_CATALOG.get(new_rt) not in ("supported", "deprecated"):
        return None
    old_v, new_v = version_tuple(old_rt), version_tuple(new_rt)
    if old_v is None or new_v is None:
        return None
    count = len(errors)
    if new_v < old_v:
        errors.append(error("spec.runtime", "invalid",
                            f"version downgrade from '{old_rt}' to '{new_rt}' is not allowed"))
    if new_strategy == "RollingPatch":
        if new_v[:2] != old_v[:2]:
            errors.append(error("spec.runtime", "invalid",
                                f"RollingPatch strategy requires source '{old_rt}' and target "
                                f"'{new_rt}' to share the same major and minor version"))
        if new_v[0] < 4:
            errors.append(error("spec.runtime", "invalid",
                                f"RollingPatch strategy requires target major version >= 4, got '{new_rt}'"))
    return "start" if len(errors) == count else None


def cmd_migrate(name):
    state = load_state()
    record = _get(state, name)
    settle(record)
    status = record["status"]
    migration = status.get("migration")
    if not migration_active(status) or not migration:
        raise CommandError([error("status.migration", "invalid", f"no active migration for mesh '{name}'")])
    stages = MIGRATION_STAGES.get(record["spec"]["migration"]["strategy"], ["Migrate"])
    stage = migration.get("stage")
    idx = stages.index(stage) if stage in stages else len(stages) - 1
    if idx + 1 < len(stages):
        migration["stage"] = stages[idx + 1]
    else:
        clear_condition(status, "Migration")
        status.pop("migration", None)
        status["stable"] = compute_stable(status)
    save_state(state)
    return render(record)


def cmd_shell(name):
    state = load_state()
    record = _get(state, name)
    details = connection_details(name, record["spec"])
    if details is None:
        raise CommandError(
            [error("spec.exposure", "invalid", f"mesh '{name}' has no exposure configured")]
        )
    return details


def cmd_list():
    state = load_state()
    return [{"name": n, "status": render(state[n])["status"]} for n in sorted(state)]


def _get(state, name):
    if name not in state:
        raise CommandError([error("metadata.name", "not_found", f"mesh '{name}' not found")])
    return state[name]


def cmd_describe(name):
    state = load_state()
    record = _get(state, name)
    if settle(record):
        save_state(state)
    return render(record)


def cmd_delete(name):
    meshes, vaults = load_db()
    _get(meshes, name)
    dependents = sorted(v for v, rec in vaults.items() if rec["spec"].get("meshRef") == name)
    if dependents:
        names = ", ".join(f"'{d}'" for d in dependents)
        raise CommandError(
            [error("metadata.name", "conflict",
                   f"mesh '{name}' cannot be deleted: referenced by vault(s) {names}")]
        )
    del meshes[name]
    save_db(meshes, vaults)
    return {"message": f"mesh '{name}' deleted", "metadata": {"name": name}}


# ---------------------------------------------------------------------- vault

VAULT_POLICIES = ("retain", "recreate")
DEFAULT_VAULT_POLICY = "retain"


def validate_vault(doc, meshes, errors):
    """Build a vault record (without status) from a document, appending errors."""
    metadata = _mapping(doc.get("metadata"))
    spec_in = _mapping(doc.get("spec"))

    name = metadata.get("name")
    if name is None or name == "":
        errors.append(error("metadata.name", "required", "metadata.name is required"))
    elif not isinstance(name, str) or not NAME_RE.match(name):
        errors.append(
            error("metadata.name", "invalid", "metadata.name must match ^[a-z0-9][a-z0-9-]*[a-z0-9]$")
        )

    spec = {}
    mesh_ref = spec_in.get("meshRef")
    if mesh_ref is None or mesh_ref == "":
        errors.append(error("spec.meshRef", "required", "spec.meshRef is required"))
    elif not isinstance(mesh_ref, str):
        errors.append(error("spec.meshRef", "invalid", "spec.meshRef must be a string"))
    elif mesh_ref not in meshes:
        errors.append(
            error("spec.meshRef", "invalid", f"spec.meshRef refers to mesh '{mesh_ref}' which does not exist")
        )
    spec["meshRef"] = mesh_ref

    vault_name = spec_in.get("vaultName")
    if vault_name is None:
        vault_name = name
    elif not isinstance(vault_name, str) or vault_name == "":
        errors.append(error("spec.vaultName", "invalid", "spec.vaultName must be a non-empty string"))
    spec["vaultName"] = vault_name

    policy = spec_in.get("updatePolicy")
    if policy is None:
        policy = DEFAULT_VAULT_POLICY
    if not isinstance(policy, str) or policy not in VAULT_POLICIES:
        errors.append(
            error("spec.updatePolicy", "invalid",
                  f"spec.updatePolicy must be 'retain' or 'recreate', got {policy!r}")
        )
    spec["updatePolicy"] = policy

    template = spec_in.get("template")
    template_ref = spec_in.get("templateRef")
    if template is not None:
        if not isinstance(template, str):
            errors.append(error("spec.template", "invalid", "spec.template must be a string"))
        spec["template"] = template
    if template_ref is not None:
        if not isinstance(template_ref, str):
            errors.append(error("spec.templateRef", "invalid", "spec.templateRef must be a string"))
        spec["templateRef"] = template_ref
    if template is not None and template_ref is not None:
        errors.append(
            error("spec.template", "invalid",
                  "at most one of spec.template and spec.templateRef may be set")
        )

    return {"metadata": {"name": name}, "spec": spec}


def check_vault_pair(record, vaults, errors, exclude=None):
    spec = record["spec"]
    for other_name, other in vaults.items():
        if other_name == exclude:
            continue
        o = other["spec"]
        if o.get("meshRef") == spec["meshRef"] and o.get("vaultName") == spec["vaultName"]:
            errors.append(
                error("spec.vaultName", "duplicate",
                      f"vault '{spec['vaultName']}' already exists in mesh '{spec['meshRef']}' "
                      f"(defined by vault '{other_name}')")
            )
            return


def parent_ready(parent):
    """A parent mesh is ready for its vaults when it is stable, or when its only
    pending transition is a resume from a graceful shutdown (the mesh is back to
    Running and has no Scaling condition)."""
    if not parent:
        return False
    if parent.get("status", {}).get("stable"):
        return True
    internal = parent.get(INTERNAL, {})
    return bool(internal.get("pending")) and internal.get("transition") == "resume"


def vault_status(meshes, mesh_ref):
    parent = meshes.get(mesh_ref)
    stable = parent_ready(parent)
    ready = "True" if stable else "False"
    message = "" if stable else (
        f"parent mesh '{mesh_ref}' is not stable" if parent else f"parent mesh '{mesh_ref}' not found"
    )
    return {
        "state": "Ready" if stable else "Pending",
        "conditions": [condition("Ready", ready, message)],
    }


def _vault_get(vaults, name):
    if not isinstance(name, str) or name not in vaults:
        raise CommandError([error("metadata.name", "not_found", f"vault '{name}' not found")])
    return vaults[name]


def cmd_vault_create(path):
    doc = load_yaml(path)
    meshes, vaults = load_db()
    errors = []
    record = validate_vault(doc, meshes, errors)
    name = record["metadata"]["name"]
    if isinstance(name, str) and name in vaults:
        errors.append(error("metadata.name", "duplicate", f"vault '{name}' already exists"))
    if not any(e["field"] in ("spec.meshRef", "spec.vaultName") for e in errors):
        check_vault_pair(record, vaults, errors, exclude=name)
    if errors:
        raise CommandError(sorted(errors, key=lambda e: (e["field"], e["type"])))
    record["status"] = vault_status(meshes, record["spec"]["meshRef"])
    vaults[name] = record
    save_db(meshes, vaults)
    return record


def cmd_vault_update(path):
    doc = load_yaml(path)
    meshes, vaults = load_db()
    name = _mapping(doc.get("metadata")).get("name")
    stored = _vault_get(vaults, name)
    upd_spec = _mapping(doc.get("spec"))
    errors = []
    for field in ("meshRef", "vaultName"):
        new = upd_spec.get(field)
        if new is not None and new != stored["spec"].get(field):
            path_ = f"spec.{field}"
            errors.append(error(path_, "immutable", f"field '{path_}' is immutable after creation"))
    merged = deep_merge(stored["spec"], upd_spec)
    record = validate_vault({"metadata": {"name": name}, "spec": merged}, meshes, errors)
    if not any(e["field"] in ("spec.meshRef", "spec.vaultName") for e in errors):
        check_vault_pair(record, vaults, errors, exclude=name)
    if errors:
        raise CommandError(sorted(errors, key=lambda e: (e["field"], e["type"])))
    record["status"] = vault_status(meshes, record["spec"]["meshRef"])
    vaults[name] = record
    save_db(meshes, vaults)
    return record


def render_vault(meshes, record):
    """Vault status always reflects the parent mesh's current stability."""
    out = json.loads(json.dumps(record))
    out["status"] = vault_status(meshes, out["spec"].get("meshRef"))
    return out


def cmd_vault_list():
    meshes, vaults = load_db()
    return [
        {"name": n, "status": render_vault(meshes, vaults[n])["status"]} for n in sorted(vaults)
    ]


def cmd_vault_describe(name):
    meshes, vaults = load_db()
    return render_vault(meshes, _vault_get(vaults, name))


def cmd_vault_delete(name):
    meshes, vaults = load_db()
    _vault_get(vaults, name)
    del vaults[name]
    save_db(meshes, vaults)
    return {"message": f"vault '{name}' deleted", "metadata": {"name": name}}


# ------------------------------------------------------------ one-shot ops

SCOPE_KEYS = ("stores", "blueprints", "tallies", "definitions", "procedures")
EXCLUSIVE_MSG = "exactly one of 'spec.inline' or 'spec.bundleRef' must be set"
TERMINAL_STATES = ("Succeeded", "Failed", "Unknown")


def _validate_name(metadata, errors):
    name = metadata.get("name")
    if name is None or name == "":
        errors.append(error("metadata.name", "required", "metadata.name is required"))
    elif not isinstance(name, str) or not NAME_RE.match(name):
        errors.append(
            error("metadata.name", "invalid", "metadata.name must match ^[a-z0-9][a-z0-9-]*[a-z0-9]$")
        )
    return name


def _validate_mesh_ref(spec_in, meshes, errors):
    ref = spec_in.get("meshRef")
    if ref is None or ref == "":
        errors.append(error("spec.meshRef", "invalid", "spec.meshRef is required"))
    elif not isinstance(ref, str):
        errors.append(error("spec.meshRef", "invalid", "spec.meshRef must be a string"))
    elif ref not in meshes:
        errors.append(
            error("spec.meshRef", "invalid", f"spec.meshRef refers to mesh '{ref}' which does not exist")
        )
    return ref


def _validate_scope(spec_in, spec, errors):
    if "scope" not in spec_in or spec_in["scope"] is None:
        return
    scope_in = spec_in["scope"]
    if not isinstance(scope_in, dict):
        errors.append(error("spec.scope", "invalid", "spec.scope must be a mapping"))
        spec["scope"] = scope_in
        return
    for key, value in scope_in.items():
        field = f"spec.scope.{key}"
        if key not in SCOPE_KEYS:
            errors.append(
                error(field, "invalid", f"unknown scope key '{key}', allowed: {', '.join(SCOPE_KEYS)}")
            )
        elif not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
            errors.append(error(field, "invalid", f"{field} must be a list of non-empty strings"))
    spec["scope"] = scope_in


def _validate_storage(spec_in, spec, errors):
    if "storage" not in spec_in or spec_in["storage"] is None:
        return
    storage_in = spec_in["storage"]
    if not isinstance(storage_in, dict):
        errors.append(error("spec.storage", "invalid", "spec.storage must be a mapping"))
        spec["storage"] = storage_in
        return
    storage = {}
    for key, value in storage_in.items():
        field = f"spec.storage.{key}"
        if key == "size":
            if parse_memory(value) is None:
                errors.append(error(field, "invalid", f"invalid storage size: {value!r}"))
            elif not isinstance(value, str):
                value = str(value)
        elif key == "className":
            if not isinstance(value, str) or value == "":
                errors.append(error(field, "invalid", f"{field} must be a non-empty string"))
        else:
            errors.append(error(field, "invalid", f"unknown field '{field}'"))
        storage[key] = value
    spec["storage"] = storage


def build_task_spec(spec_in, meshes, errors):
    spec = {"meshRef": _validate_mesh_ref(spec_in, meshes, errors)}
    inline = spec_in.get("inline")
    bundle = spec_in.get("bundleRef")
    set_count = 0
    for key, value in (("inline", inline), ("bundleRef", bundle)):
        if value is None:
            continue
        if not isinstance(value, str):
            errors.append(error(f"spec.{key}", "invalid", f"spec.{key} must be a string"))
        if value != "":
            set_count += 1
        spec[key] = value
    if set_count != 1 or inline == "" or bundle == "":
        errors.append(error("spec", "invalid", EXCLUSIVE_MSG))
    return spec


def build_snapshot_spec(spec_in, meshes, errors):
    spec = {"meshRef": _validate_mesh_ref(spec_in, meshes, errors)}
    _validate_storage(spec_in, spec, errors)
    _validate_scope(spec_in, spec, errors)
    spec["resources"] = build_quantities(spec_in, errors)
    return spec


def build_recovery_spec(spec_in, meshes, errors, snapshots):
    mesh_ref = _validate_mesh_ref(spec_in, meshes, errors)
    spec = {"meshRef": mesh_ref}
    snap = spec_in.get("snapshotRef")
    if snap is None or snap == "":
        errors.append(error("spec.snapshotRef", "invalid", "spec.snapshotRef is required"))
    elif not isinstance(snap, str):
        errors.append(error("spec.snapshotRef", "invalid", "spec.snapshotRef must be a string"))
    elif snap not in snapshots:
        errors.append(
            error("spec.snapshotRef", "invalid",
                  f"spec.snapshotRef refers to snapshot '{snap}' which does not exist")
        )
    else:
        owner = snapshots[snap]["spec"].get("meshRef")
        if isinstance(mesh_ref, str) and mesh_ref and owner != mesh_ref:
            errors.append(
                error("spec.snapshotRef", "invalid",
                      f"snapshot '{snap}' belongs to mesh '{owner}', not '{mesh_ref}'")
            )
    spec["snapshotRef"] = snap
    _validate_scope(spec_in, spec, errors)
    spec["resources"] = build_quantities(spec_in, errors)
    return spec


def _build_op_spec(kind, spec_in, meshes, ops, errors):
    if kind == "task":
        return build_task_spec(spec_in, meshes, errors)
    if kind == "snapshot":
        return build_snapshot_spec(spec_in, meshes, errors)
    return build_recovery_spec(spec_in, meshes, errors, ops["snapshot"])


def _sorted_errors(errors):
    return sorted(errors, key=lambda e: (e["field"], e["type"], e["message"]))


def _op_get(ops, kind, name):
    if not isinstance(name, str) or name not in ops[kind]:
        raise CommandError([error("metadata.name", "not_found", f"{kind} '{name}' not found")])
    return ops[kind][name]


def op_create(kind, path):
    doc = load_yaml(path)
    meshes, _ = load_db()
    ops = load_ops()
    errors = []
    name = _validate_name(_mapping(doc.get("metadata")), errors)
    spec = _build_op_spec(kind, _mapping(doc.get("spec")), meshes, ops, errors)
    if isinstance(name, str) and name in ops[kind]:
        errors.append(error("metadata.name", "duplicate", f"{kind} '{name}' already exists"))
    if errors:
        raise CommandError(_sorted_errors(errors))
    record = {"metadata": {"name": name}, "spec": spec, "status": {"state": "Initializing"}}
    ops[kind][name] = record
    save_ops(ops)
    return record


def _diff_paths(old, new, path):
    """Return dotted paths where two spec trees differ."""
    if isinstance(old, dict) and isinstance(new, dict):
        out = []
        for key in sorted(set(old) | set(new), key=str):
            out.extend(_diff_paths(old.get(key), new.get(key), f"{path}.{key}"))
        return out
    return [] if old == new else [path]


def op_update(kind, path):
    doc = load_yaml(path)
    ops = load_ops()
    name = _mapping(doc.get("metadata")).get("name")
    stored = _op_get(ops, kind, name)
    spec_in = _mapping(doc.get("spec"))
    # Normalize the submitted spec the same way as on create (defaults applied),
    # ignoring reference/validation errors: only spec changes matter here.
    meshes, _ = load_db()
    new_spec = _build_op_spec(kind, spec_in, meshes, ops, [])
    diffs = _diff_paths(stored["spec"], new_spec, "spec")
    if diffs:
        raise CommandError(
            [error(p, "immutable", f"field '{p}' is immutable after creation") for p in diffs]
        )
    return stored


def op_list(kind):
    ops = load_ops()
    return [{"name": n, "status": ops[kind][n]["status"]} for n in sorted(ops[kind])]


def op_describe(kind, name):
    return _op_get(load_ops(), kind, name)


def op_delete(kind, name):
    ops = load_ops()
    _op_get(ops, kind, name)
    if kind == "snapshot":
        dependents = sorted(
            r for r, rec in ops["recovery"].items() if rec["spec"].get("snapshotRef") == name
        )
        if dependents:
            names = ", ".join(f"'{d}'" for d in dependents)
            raise CommandError(
                [error("metadata.name", "conflict",
                       f"snapshot '{name}' cannot be deleted: referenced by recovery(s) {names}")]
            )
    del ops[kind][name]
    save_ops(ops)
    return {"message": f"{kind} '{name}' deleted", "metadata": {"name": name}}


def _run_task(record):
    inline = record["spec"].get("inline")
    if isinstance(inline, str):
        for index, line in enumerate(inline.splitlines()):
            if line.startswith("FAIL:"):
                reason = line[len("FAIL:"):].strip()
                return {"state": "Failed", "detail": f"command {index} failed: {reason}"}
    return {"state": "Succeeded"}


def _mesh_stable(meshes, ref):
    parent = meshes.get(ref)
    if parent is None:
        return False, f"mesh '{ref}' not found"
    if not parent.get("status", {}).get("stable"):
        return False, f"mesh '{ref}' is not stable"
    return True, ""


def op_run(kind, name):
    ops = load_ops()
    record = _op_get(ops, kind, name)
    current = record["status"].get("state")
    if current != "Initializing":
        raise CommandError(
            [error("status.state", "invalid",
                   f"resource is in state '{current}', expected 'Initializing'")]
        )
    record["status"] = {"state": "Running"}
    if kind == "task":
        status = _run_task(record)
    else:
        meshes, _ = load_db()
        ref = record["spec"].get("meshRef")
        stable, why = _mesh_stable(meshes, ref)
        if not stable:
            status = {"state": "Unknown", "detail": f"cannot determine outcome: {why}"}
        elif kind == "snapshot":
            status = {"state": "Succeeded", "storageRef": f"snapshots/{ref}/{name}"}
        else:
            snap = ops["snapshot"].get(record["spec"].get("snapshotRef"))
            if snap is None:
                status = {"state": "Failed",
                          "detail": f"snapshot '{record['spec'].get('snapshotRef')}' not found"}
            else:
                status = {"state": "Succeeded"}
    record["status"] = status
    save_ops(ops)
    return record


def _ops_commands(kind):
    return (
        lambda path: op_create(kind, path),
        lambda path: op_update(kind, path),
        lambda: op_list(kind),
        lambda name: op_describe(kind, name),
        lambda name: op_delete(kind, name),
        lambda name: op_run(kind, name),
    )


def usage_error(msg):
    return CommandError([error("", "invalid", msg)])


COMMANDS = {
    "mesh": (cmd_create, cmd_update, cmd_list, cmd_describe, cmd_delete, None),
    "vault": (cmd_vault_create, cmd_vault_update, cmd_vault_list, cmd_vault_describe,
              cmd_vault_delete, None),
}
for _kind in OPS_KEYS:
    COMMANDS[_kind] = _ops_commands(_kind)

KINDS_USAGE = "|".join(COMMANDS)


def dispatch(argv):
    if len(argv) < 2 or argv[0] not in COMMANDS:
        raise usage_error(
            f"usage: meshctl.py <{KINDS_USAGE}> <create|list|describe|delete|update|run> [args]"
        )
    kind, op, args = argv[0], argv[1], argv[2:]
    create, update, list_, describe, delete, run = COMMANDS[kind]
    if op in ("create", "update"):
        if len(args) != 2 or args[0] not in ("-f", "--file"):
            raise usage_error(f"usage: meshctl.py {kind} {op} -f <path>")
        return create(args[1]) if op == "create" else update(args[1])
    if op == "list":
        return list_()
    if kind == "mesh" and op == "migrate":
        if len(args) != 1:
            raise usage_error("usage: meshctl.py mesh migrate <name>")
        return cmd_migrate(args[0])
    if kind == "mesh" and op == "shell":
        if len(args) != 1:
            raise usage_error("usage: meshctl.py mesh shell <name>")
        return cmd_shell(args[0])
    if op in ("describe", "delete") or (op == "run" and run is not None):
        if len(args) != 1:
            raise usage_error(f"usage: meshctl.py {kind} {op} <name>")
        return {"describe": describe, "delete": delete, "run": run}[op](args[0])
    raise usage_error(f"unknown operation: {op}")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    code = 0
    try:
        result = dispatch(argv)
    except CommandError as exc:
        result = {"errors": sorted(exc.errors, key=lambda e: (e["field"], e["type"]))}
        code = 1
    except Exception as exc:  # never leak tracebacks to stderr
        result = {"errors": [error("", "internal", str(exc) or exc.__class__.__name__)]}
        code = 1
    sys.stdout.write(json.dumps(result, indent=2) + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
