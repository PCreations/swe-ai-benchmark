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
RUNTIME_CATALOG = {
    "3.0.0": "deprecated",
    "3.1.0": "skipped",
    "3.1.1": "supported",
    "4.0.0": "supported",
}
MIGRATION_STRATEGIES = ("FullStop", "LiveMigration", "RollingPatch")
MIGRATION_STAGES = {
    "FullStop": ("Migrate",),
    "RollingPatch": ("Migrate",),
    "LiveMigration": ("Prepare", "Replicate", "Cutover"),
}
EXPOSURE_FIELDS = {
    "Gateway": ("hostname", "annotations"),
    "DirectPort": ("port", "directPort"),
    "Balancer": ("port",),
}
EXPOSURE_ALL_FIELDS = ("type", "hostname", "annotations", "port", "directPort")
DEFAULT_EXPOSURE_PORT = 11222
GATEWAY_PORT = 443
MANAGEMENT_PORT = 9990
STATE_KEYS = ("meshes", "vaults", "tasks", "snapshots", "recoveries")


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
    for key in STATE_KEYS:
        value = data.get(key)
        out[key] = value if isinstance(value, dict) else {}
    return out


def save_all(state):
    path = state_path()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({key: state.get(key, {}) for key in STATE_KEYS},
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


DIGEST_ALGORITHMS = ("SHA-256", "SHA-384", "SHA-512")
ENCRYPTION_SOURCES = ("None", "Secret", "Service")
CLIENT_MODES = ("None", "Authenticate", "Validate")


def _mapping(value, path, errors):
    if value is None:
        return {}
    if not isinstance(value, dict):
        errors.append(err(path, "invalid", f"{path} must be a mapping"))
        return {}
    return value


def _bool_field(node, key, path, default, errors):
    value = node.get(key)
    if value is None:
        return default
    if not isinstance(value, bool):
        errors.append(err(path, "invalid", f"{path} must be a boolean"))
    return value


def _nonempty_str(value):
    return isinstance(value, str) and value != ""


def validate_access(access, errors):
    access = _mapping(access, "spec.access", errors)
    out = {}

    # authentication
    p = "spec.access.authentication"
    auth = _mapping(access.get("authentication"), p, errors)
    enabled = _bool_field(auth, "enabled", f"{p}.enabled", True, errors)
    digest = auth.get("digestAlgorithm")
    cred = access.get("credentialRef")
    if enabled is False:
        if digest is not None:
            errors.append(err(f"{p}.digestAlgorithm", "forbidden",
                              "digestAlgorithm is not allowed when authentication is disabled"))
        if cred is not None:
            errors.append(err("spec.access.credentialRef", "forbidden",
                              "credentialRef is not allowed when authentication is disabled"))
        out["authentication"] = {"enabled": False}
    else:
        if digest is None:
            digest = "SHA-256"
        elif digest not in DIGEST_ALGORITHMS:
            errors.append(err(f"{p}.digestAlgorithm", "invalid",
                              f"digestAlgorithm must be one of {', '.join(DIGEST_ALGORITHMS)}"))
        out["authentication"] = {"enabled": enabled, "digestAlgorithm": digest}
        if cred is not None:
            if not isinstance(cred, str):
                errors.append(err("spec.access.credentialRef", "invalid",
                                  "spec.access.credentialRef must be a string"))
            out["credentialRef"] = cred

    # encryption
    p = "spec.access.encryption"
    enc = _mapping(access.get("encryption"), p, errors)
    source = enc.get("source")
    if source is None:
        source = "None"
    mode = enc.get("clientMode")
    if mode is None:
        mode = "None"
    cert_ref = enc.get("certRef")
    svc_ref = enc.get("certServiceRef")
    out_enc = {"source": source, "clientMode": mode}
    if source not in ENCRYPTION_SOURCES:
        errors.append(err(f"{p}.source", "invalid",
                          f"source must be one of {', '.join(ENCRYPTION_SOURCES)}"))
    else:
        rules = {"None": (False, False), "Secret": (True, False), "Service": (False, True)}
        for key, value, needed in (("certRef", cert_ref, rules[source][0]),
                                   ("certServiceRef", svc_ref, rules[source][1])):
            if needed:
                if not _nonempty_str(value):
                    errors.append(err(f"{p}.{key}", "required",
                                      f"{key} is required when source is {source!r}"))
            elif value is not None:
                errors.append(err(f"{p}.{key}", "forbidden",
                                  f"{key} is not allowed when source is {source!r}"))
    if cert_ref is not None:
        out_enc["certRef"] = cert_ref
    if svc_ref is not None:
        out_enc["certServiceRef"] = svc_ref
    if mode not in CLIENT_MODES:
        errors.append(err(f"{p}.clientMode", "invalid",
                          f"clientMode must be one of {', '.join(CLIENT_MODES)}"))
    elif source == "None" and mode != "None":
        errors.append(err(f"{p}.clientMode", "invalid",
                          "clientMode requires an encryption source other than 'None'"))
    out["encryption"] = out_enc

    # permissions
    p = "spec.access.permissions"
    perms = _mapping(access.get("permissions"), p, errors)
    perm_enabled = _bool_field(perms, "enabled", f"{p}.enabled", False, errors)
    out_perms = {"enabled": perm_enabled}
    if perm_enabled is True:
        roles = perms.get("roles")
        if roles is None or roles == []:
            errors.append(err(f"{p}.roles", "required",
                              "roles are required when permissions are enabled"))
        elif not isinstance(roles, list):
            errors.append(err(f"{p}.roles", "invalid", "roles must be a list"))
        else:
            seen = set()
            duplicate = False
            for i, role in enumerate(roles):
                rp = f"{p}.roles[{i}]"
                if not isinstance(role, dict):
                    errors.append(err(rp, "invalid", "role must be a mapping"))
                    continue
                rname = role.get("name")
                if rname is None or rname == "":
                    errors.append(err(f"{rp}.name", "required", "role name is required"))
                elif not isinstance(rname, str):
                    errors.append(err(f"{rp}.name", "invalid", "role name must be a string"))
                else:
                    if rname in seen:
                        duplicate = True
                    seen.add(rname)
                rperms = role.get("permissions")
                if rperms is None or rperms == []:
                    errors.append(err(f"{rp}.permissions", "required",
                                      "role permissions are required"))
                elif not isinstance(rperms, list) or not all(_nonempty_str(x) for x in rperms):
                    errors.append(err(f"{rp}.permissions", "invalid",
                                      "role permissions must be a list of non-empty strings"))
            if duplicate:
                errors.append(err(f"{p}.roles", "duplicate", "role names must be unique"))
            out_perms["roles"] = roles
    out["permissions"] = out_perms
    return out


def _port_ok(value):
    return _is_int(value) and 1 <= value <= 65535


def validate_exposure(exposure, errors):
    """Validate spec.exposure; returns the normalized mapping or None."""
    if exposure is None:
        return None
    p = "spec.exposure"
    if not isinstance(exposure, dict):
        errors.append(err(p, "invalid", f"{p} must be a mapping"))
        return None
    out = {}
    etype = exposure.get("type")
    if etype is None or etype == "":
        errors.append(err(f"{p}.type", "required", f"{p}.type is required"))
        return None
    if not isinstance(etype, str) or etype not in EXPOSURE_FIELDS:
        errors.append(err(f"{p}.type", "invalid",
                          f"{p}.type must be one of " + ", ".join(EXPOSURE_FIELDS)))
        return None
    out["type"] = etype
    allowed = EXPOSURE_FIELDS[etype]
    for key in sorted(exposure, key=str):
        if key == "type":
            continue
        if key not in allowed:
            if exposure[key] is None:
                continue
            if key in EXPOSURE_ALL_FIELDS:
                msg = f"{p}.{key} is not allowed for exposure type '{etype}'"
            else:
                msg = f"{p}.{key} is not a supported field"
            errors.append(err(f"{p}.{key}", "forbidden", msg))
    if "hostname" in allowed and exposure.get("hostname") is not None:
        host = exposure["hostname"]
        if not _nonempty_str(host):
            errors.append(err(f"{p}.hostname", "invalid", f"{p}.hostname must be a non-empty string"))
        out["hostname"] = host
    if "annotations" in allowed and exposure.get("annotations") is not None:
        ann = exposure["annotations"]
        if not isinstance(ann, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in ann.items()):
            errors.append(err(f"{p}.annotations", "invalid",
                              f"{p}.annotations must be a mapping of strings to strings"))
        out["annotations"] = ann
    if "port" in allowed:
        port = exposure.get("port")
        if port is None:
            port = DEFAULT_EXPOSURE_PORT
        elif not _port_ok(port):
            errors.append(err(f"{p}.port", "invalid", f"{p}.port must be an integer between 1 and 65535"))
        out["port"] = port
    if "directPort" in allowed and exposure.get("directPort") is not None:
        dport = exposure["directPort"]
        if not _port_ok(dport):
            errors.append(err(f"{p}.directPort", "invalid",
                              f"{p}.directPort must be an integer between 1 and 65535"))
        out["directPort"] = dport
    return out


def validate_management(management, errors):
    node = _mapping(management, "spec.management", errors)
    enabled = _bool_field(node, "enabled", "spec.management.enabled", False, errors)
    return {"enabled": enabled}


def connection_details(name, spec):
    exposure = spec.get("exposure") if isinstance(spec, dict) else None
    if not isinstance(exposure, dict):
        return None
    etype = exposure.get("type")
    if etype == "Gateway":
        host = exposure.get("hostname") or f"{name}.gateway.local"
        port = GATEWAY_PORT
    elif etype == "DirectPort":
        host = name
        port = exposure.get("directPort")
        if port is None:
            port = exposure.get("port", DEFAULT_EXPOSURE_PORT)
    elif etype == "Balancer":
        host = f"{name}-external"
        port = exposure.get("port", DEFAULT_EXPOSURE_PORT)
    else:
        return None
    return {"host": host, "port": port, "protocol": "https"}


def management_details(name, spec):
    mgmt = spec.get("management") if isinstance(spec, dict) else None
    if isinstance(mgmt, dict) and mgmt.get("enabled") is True:
        return {"host": f"{name}-admin", "port": MANAGEMENT_PORT, "protocol": "https"}
    return None


def apply_connection_status(name, spec, status):
    for key, value in (("connectionDetails", connection_details(name, spec)),
                       ("managementConnectionDetails", management_details(name, spec))):
        if value is None:
            status.pop(key, None)
        else:
            status[key] = value
    return status


REGION_EXPOSE_TYPES = ("Internal", "DirectPort", "Balancer", "Gateway")
REGION_PROTOCOLS = ("TLSv1.2", "TLSv1.3")
KEY_STORES = ("transportKeyStore", "relayKeyStore", "trustStore")
KEY_STORE_FIELDS = ("secretRef", "alias", "filename")
REMOTE_OPTIONAL = ("credentialRef", "namespace", "clusterRef")
DEFAULT_HEARTBEAT = {"enabled": True, "interval": 10000, "timeout": 30000}
AFFINITY_TYPES = ("preferred", "required")
AFFINITY_SCOPES = ("node", "zone")
TELEMETRY_LABEL_TAGS = (
    ("targetLabels", "mesh.io/targetLabels"),
    ("probeTargetLabels", "mesh.io/probeTargetLabels"),
    ("instanceLabels", "mesh.io/instanceLabels"),
)


def _validate_key_store(store, path, errors):
    if not isinstance(store, dict):
        errors.append(err(path, "invalid", f"{path} must be a mapping"))
        return store
    out = {}
    for key in KEY_STORE_FIELDS:
        value = store.get(key)
        if value is None or value == "":
            errors.append(err(f"{path}.{key}", "required", f"{path}.{key} is required"))
        elif not isinstance(value, str):
            errors.append(err(f"{path}.{key}", "invalid", f"{path}.{key} must be a string"))
        else:
            out[key] = value
    return out


def _validate_region_encryption(enc, expose_type, errors, warnings):
    p = "spec.regions.local.encryption"
    if enc is None:
        if expose_type == "Gateway":
            errors.append(err(f"{p}.transportKeyStore", "required",
                              "transportKeyStore is required when expose type is 'Gateway'"))
        return None
    if not isinstance(enc, dict):
        errors.append(err(p, "invalid", f"{p} must be a mapping"))
        return None
    protocol = enc.get("protocol")
    if protocol is None:
        protocol = "TLSv1.3"
    elif protocol not in REGION_PROTOCOLS:
        errors.append(err(f"{p}.protocol", "invalid",
                          f"{p}.protocol must be one of {', '.join(REGION_PROTOCOLS)}"))
    out = {"protocol": protocol}
    for store in KEY_STORES:
        if enc.get(store) is not None:
            out[store] = _validate_key_store(enc[store], f"{p}.{store}", errors)
    if expose_type == "Gateway" and "transportKeyStore" not in out:
        errors.append(err(f"{p}.transportKeyStore", "required",
                          "transportKeyStore is required when expose type is 'Gateway'"))
    if "trustStore" not in out:
        warnings.append({"field": f"{p}.trustStore",
                         "message": "no trustStore configured for inter-region encryption"})
    return out


def _validate_discovery(disc, errors):
    p = "spec.regions.local.discovery"
    if disc is None:
        return {"type": "relay", "heartbeat": dict(DEFAULT_HEARTBEAT)}
    if not isinstance(disc, dict):
        errors.append(err(p, "invalid", f"{p} must be a mapping"))
        return None
    dtype = disc.get("type")
    if dtype is None:
        dtype = "relay"
    elif dtype != "relay":
        errors.append(err(f"{p}.type", "invalid", f"{p}.type must be 'relay'"))
    hb = disc.get("heartbeat")
    heartbeat = dict(DEFAULT_HEARTBEAT)
    if hb is not None and not isinstance(hb, dict):
        errors.append(err(f"{p}.heartbeat", "invalid", f"{p}.heartbeat must be a mapping"))
    elif hb is not None:
        ok = True
        for key, value in hb.items():
            if value is None:
                continue
            if key == "enabled":
                if not isinstance(value, bool):
                    errors.append(err(f"{p}.heartbeat.enabled", "invalid",
                                      f"{p}.heartbeat.enabled must be a boolean"))
            elif key in ("interval", "timeout"):
                if not _is_int(value) or value <= 0:
                    errors.append(err(f"{p}.heartbeat.{key}", "invalid",
                                      f"{p}.heartbeat.{key} must be a positive integer"))
                    ok = False
            else:
                errors.append(err(f"{p}.heartbeat.{key}", "invalid",
                                  f"unknown field '{p}.heartbeat.{key}'"))
            heartbeat[key] = value
        if ok and heartbeat["interval"] >= heartbeat["timeout"]:
            errors.append(err(f"{p}.heartbeat", "invalid",
                              "heartbeat interval must be less than heartbeat timeout"))
    return {"type": dtype, "heartbeat": heartbeat}


def _validate_remotes(remotes, errors):
    p = "spec.regions.remotes"
    if not isinstance(remotes, list):
        errors.append(err(p, "invalid", f"{p} must be a list"))
        return remotes
    out = []
    seen = set()
    for i, remote in enumerate(remotes):
        rp = f"{p}[{i}]"
        if not isinstance(remote, dict):
            errors.append(err(rp, "invalid", "remote must be a mapping"))
            continue
        entry = {}
        for key in ("name", "url"):
            value = remote.get(key)
            if value is None or value == "":
                errors.append(err(f"{rp}.{key}", "required", f"{rp}.{key} is required"))
            elif not isinstance(value, str):
                errors.append(err(f"{rp}.{key}", "invalid", f"{rp}.{key} must be a string"))
            else:
                entry[key] = value
        name = entry.get("name")
        if name is not None:
            if name in seen:
                errors.append(err(f"{rp}.name", "duplicate",
                                  f"remote name {name!r} is already used"))
            seen.add(name)
        for key in REMOTE_OPTIONAL:
            value = remote.get(key)
            if value is None:
                continue
            if not isinstance(value, str):
                errors.append(err(f"{rp}.{key}", "invalid", f"{rp}.{key} must be a string"))
            entry[key] = value
        out.append(entry)
    return out


def validate_regions(regions, errors, warnings):
    p = "spec.regions"
    if not isinstance(regions, dict):
        errors.append(err(p, "invalid", f"{p} must be a mapping"))
        return regions
    out = {}
    local = regions.get("local")
    lp = f"{p}.local"
    if local is None:
        errors.append(err(lp, "required", f"{lp} is required when {p} is set"))
    elif not isinstance(local, dict):
        errors.append(err(lp, "invalid", f"{lp} must be a mapping"))
    else:
        out_local = {}
        name = local.get("name")
        if name is None:
            errors.append(err(f"{lp}.name", "required", f"{lp}.name is required"))
        elif not _nonempty_str(name):
            errors.append(err(f"{lp}.name", "invalid", f"{lp}.name must be a non-empty string"))
        out_local["name"] = name
        expose = local.get("expose")
        etype = None
        if expose is not None and not isinstance(expose, dict):
            errors.append(err(f"{lp}.expose", "invalid", f"{lp}.expose must be a mapping"))
        else:
            etype = (expose or {}).get("type")
            if etype is None or etype == "":
                errors.append(err(f"{lp}.expose.type", "required", f"{lp}.expose.type is required"))
            elif etype not in REGION_EXPOSE_TYPES:
                errors.append(err(f"{lp}.expose.type", "invalid",
                                  f"{lp}.expose.type must be one of "
                                  + ", ".join(REGION_EXPOSE_TYPES)))
            out_local["expose"] = {"type": etype}
        if "maxRelayNodes" in local:
            mrn = local["maxRelayNodes"]
            if not _is_int(mrn) or mrn <= 0:
                errors.append(err(f"{lp}.maxRelayNodes", "invalid",
                                  f"{lp}.maxRelayNodes must be an integer greater than 0"))
            out_local["maxRelayNodes"] = mrn
        enc = _validate_region_encryption(local.get("encryption"), etype, errors, warnings)
        if enc is not None:
            out_local["encryption"] = enc
        disc = _validate_discovery(local.get("discovery"), errors)
        if disc is not None:
            out_local["discovery"] = disc
        out["local"] = out_local
    if regions.get("remotes") is not None:
        out["remotes"] = _validate_remotes(regions["remotes"], errors)
    return out


def validate_placement(placement, errors):
    out = {"type": "preferred", "scope": "node"}
    if placement is None:
        placement = {}
    if not isinstance(placement, dict):
        errors.append(err("spec.placement", "invalid", "spec.placement must be a mapping"))
        return {"affinity": out}
    affinity = placement.get("affinity")
    if affinity is None:
        affinity = {}
    p = "spec.placement.affinity"
    if not isinstance(affinity, dict):
        errors.append(err(p, "invalid", f"{p} must be a mapping"))
        return {"affinity": out}
    for key, allowed in (("type", AFFINITY_TYPES), ("scope", AFFINITY_SCOPES)):
        value = affinity.get(key)
        if value is None:
            continue
        if value not in allowed:
            errors.append(err(f"{p}.{key}", "invalid",
                              f"{p}.{key} must be one of {', '.join(allowed)}"))
        out[key] = value
    return {"affinity": out}


def validate_extensions(extensions, errors):
    if not isinstance(extensions, list):
        errors.append(err("spec.extensions", "invalid", "spec.extensions must be a list"))
        return extensions
    out = []
    for i, ext in enumerate(extensions):
        p = f"spec.extensions[{i}]"
        if not isinstance(ext, dict):
            errors.append(err(p, "invalid", "exactly one of 'url' or 'artifact' must be set"))
            continue
        entry = {}
        for key in ("url", "artifact", "integrity"):
            value = ext.get(key)
            if value is None:
                continue
            if not isinstance(value, str):
                errors.append(err(f"{p}.{key}", "invalid", f"{p}.{key} must be a string"))
            entry[key] = value
        if ("url" in entry) == ("artifact" in entry):
            errors.append(err(p, "invalid", "exactly one of 'url' or 'artifact' must be set"))
        out.append(entry)
    return out


def _split_labels(value):
    if not isinstance(value, str):
        return []
    return [part.strip() for part in value.split(",") if part.strip()]


def telemetry_probe(tags):
    tags = tags if isinstance(tags, dict) else {}
    if tags.get("mesh.io/telemetry") == "false":
        return {"enabled": False}
    out = {"enabled": True}
    labels = {}
    for category, key in TELEMETRY_LABEL_TAGS:
        if key in tags and tags[key] is not None:
            labels[category] = _split_labels(tags[key])
    if labels:
        out["labels"] = labels
    return out


def validate(doc, allow_zero_instances=False, warnings=None):
    """Validate a parsed document; returns (resource, errors).

    Non-fatal warnings are appended to `warnings` when a list is given."""
    errors = []
    if warnings is None:
        warnings = []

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
        elif runtime not in RUNTIME_CATALOG:
            errors.append(err("spec.runtime", "invalid",
                              f"runtime version '{runtime}' is not in the runtime catalog"))
        elif RUNTIME_CATALOG[runtime] == "skipped":
            errors.append(err("spec.runtime", "invalid",
                              f"runtime version '{runtime}' is skipped and cannot be targeted"))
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

    out_spec["access"] = validate_access(spec.get("access"), errors)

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
        if strategy not in MIGRATION_STRATEGIES:
            errors.append(err("spec.migration.strategy", "invalid",
                              "spec.migration.strategy must be one of "
                              + ", ".join(MIGRATION_STRATEGIES)))
    out_spec["migration"] = {"strategy": strategy}

    if spec.get("regions") is not None:
        out_spec["regions"] = validate_regions(spec["regions"], errors, warnings)
        if strategy == "LiveMigration":
            errors.append(err("spec.migration.strategy", "invalid",
                              "LiveMigration strategy is not supported with multi-region topology"))

    out_spec["placement"] = validate_placement(spec.get("placement"), errors)

    if spec.get("configBundleRef") is not None:
        ref = spec["configBundleRef"]
        if not isinstance(ref, str):
            errors.append(err("spec.configBundleRef", "invalid",
                              "spec.configBundleRef must be a string"))
        out_spec["configBundleRef"] = ref

    if spec.get("extensions") is not None:
        out_spec["extensions"] = validate_extensions(spec["extensions"], errors)

    out_spec["network"] = validate_network(spec, instances, errors)

    exposure = validate_exposure(spec.get("exposure"), errors)
    if exposure is not None:
        out_spec["exposure"] = exposure
    out_spec["management"] = validate_management(spec.get("management"), errors)

    out_meta = {"name": name}
    tags = metadata.get("tags") if isinstance(metadata, dict) else None
    if tags is not None:
        if not isinstance(tags, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in tags.items()):
            errors.append(err("metadata.tags", "invalid",
                              "metadata.tags must be a mapping of strings to strings"))
        out_meta["tags"] = tags

    resource = {
        "metadata": out_meta,
        "spec": out_spec,
        "status": initial_status(instances if _is_int(instances) else 0,
                                 regions="regions" in out_spec),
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


REGION_CONDITIONS = ("DiscoveryRelayReady", "RegionViewFormed")


def add_region_conditions(conditions):
    for type_ in REGION_CONDITIONS:
        if not has_condition(conditions, type_):
            conditions = set_condition(conditions, cond(type_, "False"))
    return sorted(conditions, key=lambda x: x["type"])


def initial_status(instances, regions=False):
    conditions = [cond("Healthy"), cond("PrechecksPassed")]
    if regions:
        conditions = add_region_conditions(conditions)
    return {
        "conditions": conditions,
        "instances": {"ready": instances, "starting": 0, "stopped": 0},
        "stable": True,
        "state": "Running" if instances > 0 else "Stopped",
    }


def render(mesh):
    """Public view of a stored mesh (hides storage size when ephemeral)."""
    out = json.loads(json.dumps(mesh))
    if isinstance(out.get("status"), dict):
        apply_connection_status(out.get("metadata", {}).get("name"), out.get("spec"), out["status"])
        out["status"]["telemetryProbe"] = telemetry_probe(out.get("metadata", {}).get("tags"))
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


def prune_access_for_update(old_spec, upd_spec):
    """Drop stored access values that depend on settings the update changes,
    unless the update provides them explicitly."""
    old_access = old_spec.get("access")
    upd_access = upd_spec.get("access")
    if not isinstance(old_access, dict) or not isinstance(upd_access, dict):
        return old_spec
    old_spec = json.loads(json.dumps(old_spec))
    old_access = old_spec["access"]
    upd_auth = upd_access.get("authentication")
    if isinstance(upd_auth, dict) and upd_auth.get("enabled") is not None:
        old_auth = old_access.get("authentication")
        if isinstance(old_auth, dict) and old_auth.get("enabled") != upd_auth.get("enabled"):
            old_auth.pop("digestAlgorithm", None)
            if upd_auth.get("enabled") is False:
                old_access.pop("credentialRef", None)
    upd_enc = upd_access.get("encryption")
    old_enc = old_access.get("encryption")
    if isinstance(upd_enc, dict) and isinstance(old_enc, dict):
        new_source = upd_enc.get("source")
        if new_source is not None and new_source != old_enc.get("source"):
            for key in ("certRef", "certServiceRef", "clientMode"):
                old_enc.pop(key, None)
    upd_perm = upd_access.get("permissions")
    old_perm = old_access.get("permissions")
    if isinstance(upd_perm, dict) and isinstance(old_perm, dict):
        if upd_perm.get("roles") is not None:
            old_perm.pop("roles", None)
    return old_spec


def normalize_stored(mesh):
    """Bring a stored mesh up to the current schema (for older state files)."""
    spec = mesh.setdefault("spec", {})
    if "network" not in spec:
        spec["network"] = validate_network({}, spec.get("instances"), [])
    if not isinstance(spec.get("management"), dict):
        spec["management"] = {"enabled": False}
    if not isinstance(spec.get("placement"), dict):
        spec["placement"] = validate_placement(None, [])
    status = mesh.get("status")
    if not isinstance(status, dict):
        status = {}
    count = spec.get("instances") if _is_int(spec.get("instances")) else 0
    for key, value in initial_status(count).items():
        status.setdefault(key, value)
    mesh["status"] = status
    return mesh


# ---------------------------------------------------------------- runtime / migration

def _version_tuple(version):
    m = SEMVER_RE.match(version) if isinstance(version, str) else None
    return tuple(int(x) for x in m.groups()) if m else None


def _catalog_target(version):
    """True when the version may be targeted (listed and not skipped)."""
    return isinstance(version, str) and RUNTIME_CATALOG.get(version) in ("supported", "deprecated")


def runtime_warnings(runtime):
    if isinstance(runtime, str) and RUNTIME_CATALOG.get(runtime) == "deprecated":
        return [{"field": "spec.runtime", "message": f"runtime version '{runtime}' is deprecated"}]
    return []


def with_warnings(out, warnings):
    if warnings:
        out["warnings"] = sorted(warnings, key=lambda w: (w["field"], w["message"]))
    return out


def version_change_errors(source, target, strategy, spec):
    """Errors for starting a migration from `source` to `target`."""
    errors = []
    src, tgt = _version_tuple(source), _version_tuple(target)
    if src is None or tgt is None:
        return errors
    if tgt < src:
        errors.append(err("spec.runtime", "invalid",
                          f"version downgrade from '{source}' to '{target}' is not allowed"))
    if strategy == "RollingPatch":
        if src[:2] != tgt[:2]:
            errors.append(err("spec.runtime", "invalid",
                              f"RollingPatch strategy requires source '{source}' and target "
                              f"'{target}' to share the same major and minor version"))
        if tgt[0] < 4:
            errors.append(err("spec.runtime", "invalid",
                              f"RollingPatch strategy requires target major version of at "
                              f"least 4, got '{target}'"))
    # LiveMigration with multi-region topology is rejected by validate().
    return errors


def migration_active(status):
    return isinstance(status.get("migration"), dict) or any(
        c.get("type") == "Migration" and c.get("status") == "True"
        for c in status.get("conditions", []))


def _cond_status(conditions, type_):
    for c in conditions:
        if c.get("type") == type_:
            return c.get("status")
    return None


def compute_stable(status):
    conditions = status.get("conditions", [])
    return (_cond_status(conditions, "Healthy") == "True"
            and _cond_status(conditions, "PrechecksPassed") == "True"
            and _cond_status(conditions, "GracefulShutdown") in (None, "False")
            and _cond_status(conditions, "Scaling") in (None, "False")
            and _cond_status(conditions, "Migration") in (None, "False"))


def end_migration(status):
    status["conditions"] = clear_condition(status.get("conditions", []), "Migration")
    status.pop("migration", None)


def cmd_migrate(args):
    name = _require_name(args)
    meshes = load_state()
    if name not in meshes:
        raise CliError([err("metadata.name", "not_found", f"mesh {name!r} not found")])
    mesh = normalize_stored(meshes[name])
    status = mesh["status"]
    if not migration_active(status) or not isinstance(status.get("migration"), dict):
        raise CliError([err("status.migration", "invalid",
                            f"no active migration for mesh '{name}'")])
    strategy = mesh["spec"].get("migration", {}).get("strategy", "FullStop")
    stages = MIGRATION_STAGES.get(strategy, ("Migrate",))
    stage = status["migration"].get("stage")
    idx = stages.index(stage) if stage in stages else len(stages) - 1
    if idx >= len(stages) - 1:
        end_migration(status)
        status["stable"] = compute_stable(status)
    else:
        status["migration"]["stage"] = stages[idx + 1]
        status["stable"] = False
    meshes[name] = mesh
    save_state(meshes)
    return render(mesh)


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
    warnings = []
    resource, errors = validate(doc, warnings=warnings)
    if errors:
        raise CliError(errors)
    meshes = load_state()
    name = resource["metadata"]["name"]
    if name in meshes:
        raise CliError([err("metadata.name", "duplicate", f"mesh {name!r} already exists")])
    meshes[name] = resource
    save_state(meshes)
    return with_warnings(render(resource),
                         runtime_warnings(resource["spec"].get("runtime")) + warnings)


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

    upd_mgmt = upd_spec.get("management")
    if isinstance(upd_mgmt, dict) and upd_mgmt.get("enabled") is not None:
        old_enabled = old_spec.get("management", {}).get("enabled", False)
        if upd_mgmt["enabled"] != old_enabled or not isinstance(upd_mgmt["enabled"], bool):
            field = "spec.management.enabled"
            errors.append(err(field, "immutable", f"field '{field}' is immutable after creation"))
            upd_mgmt["enabled"] = old_enabled

    # switching exposure type replaces the stored exposure instead of merging
    upd_exp = upd_spec.get("exposure")
    old_exp = old_spec.get("exposure")
    if (isinstance(upd_exp, dict) and isinstance(old_exp, dict)
            and upd_exp.get("type") not in (None, old_exp.get("type"))):
        old_spec = dict(old_spec)
        old_spec.pop("exposure", None)

    # resume target when instances is omitted or null on a stopped mesh
    if stopped and upd_spec.get("instances") is None:
        upd_spec["instances"] = old_status.get("desiredInstancesOnResume", 1)

    merged_spec = deep_merge(prune_access_for_update(old_spec, upd_spec), upd_spec)
    if "configBundleRef" in upd_spec and upd_spec["configBundleRef"] is None:
        merged_spec.pop("configBundleRef", None)

    merged_meta = {"name": name}
    old_tags = stored.get("metadata", {}).get("tags")
    upd_tags = metadata.get("tags")
    if isinstance(upd_tags, dict) and isinstance(old_tags, dict):
        tags = dict(old_tags)
        for key, value in upd_tags.items():
            if value is None:
                tags.pop(key, None)
            else:
                tags[key] = value
        merged_meta["tags"] = tags
    elif upd_tags is not None:
        merged_meta["tags"] = upd_tags
    elif old_tags is not None:
        merged_meta["tags"] = old_tags

    resource, verrors = validate({"metadata": merged_meta, "spec": merged_spec},
                                 allow_zero_instances=True)
    errors.extend(verrors)

    # runtime version changes / migrations
    new_spec = resource["spec"]
    old_runtime = old_spec.get("runtime")
    new_runtime = new_spec.get("runtime")
    old_strategy = (old_spec.get("migration") or {}).get("strategy", "FullStop")
    new_strategy = new_spec["migration"]["strategy"]
    migration_action = None  # None | "start" | "rollback"
    if migration_active(old_status):
        mig = old_status.get("migration") or {}
        if new_strategy != old_strategy:
            errors.append(err("spec.migration.strategy", "invalid",
                              "cannot change migration strategy while a migration is in progress"))
        if new_runtime != old_runtime:
            if old_strategy == "LiveMigration" and new_runtime == mig.get("sourceRuntime"):
                migration_action = "rollback"
            else:
                errors.append(err("spec.runtime", "invalid",
                                  "cannot change runtime version while a migration is in progress"))
    elif (old_runtime is not None and new_runtime != old_runtime
          and _catalog_target(new_runtime) and _version_tuple(old_runtime) is not None):
        errors.extend(version_change_errors(old_runtime, new_runtime, new_strategy, new_spec))
        migration_action = "start"

    if errors:
        raise CliError(errors)

    new_count = resource["spec"]["instances"]
    status = json.loads(json.dumps(old_status))
    if migration_action == "rollback":
        end_migration(status)
    elif migration_action == "start":
        status["conditions"] = set_condition(status.get("conditions", []), cond("Migration"))
        status["migration"] = {
            "sourceRuntime": old_runtime,
            "stage": MIGRATION_STAGES[new_strategy][0],
            "targetRuntime": new_runtime,
        }
    conditions = list(status.get("conditions", []))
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

    if "regions" in resource["spec"]:
        status["conditions"] = add_region_conditions(status.get("conditions", []))

    out_meta = resource["metadata"]
    response = {"metadata": out_meta, "spec": resource["spec"], "status": status}

    # Transient states (Scaling, starting instances) settle before the next read.
    stored_status = json.loads(json.dumps(status))
    if settled is not None:
        stored_status["conditions"] = clear_condition(stored_status["conditions"], "Scaling")
        stored_status["instances"] = settled
        stored_status["stable"] = True
    if migration_action == "rollback":
        for st in (status, stored_status):
            if settled is None or st is stored_status:
                st["stable"] = compute_stable(st)
    for st in (status, stored_status):
        if migration_active(st):
            st["stable"] = False
    meshes[name] = {"metadata": out_meta, "spec": resource["spec"], "status": stored_status}
    save_state(meshes)
    old_ref = old_spec.get("configBundleRef")
    new_ref = resource["spec"].get("configBundleRef")
    if old_ref != new_ref:
        # transient: reported only in this update response, never stored
        response = json.loads(json.dumps(response))
        response["status"]["configRefresh"] = {
            "currentRef": new_ref, "pending": True, "previousRef": old_ref}
    upd_runtime = upd_spec.get("runtime")
    return with_warnings(render(response), runtime_warnings(upd_runtime))


def cmd_list(_args):
    meshes = load_state()
    return [
        {"name": name, "status": render(normalize_stored(meshes[name]))["status"]}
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


def cmd_shell(args):
    name = _require_name(args)
    meshes = load_state()
    if name not in meshes:
        raise CliError([err("metadata.name", "not_found", f"mesh {name!r} not found")])
    mesh = normalize_stored(meshes[name])
    details = connection_details(name, mesh["spec"])
    if details is None:
        raise CliError([err("spec.exposure", "invalid",
                            f"mesh '{name}' has no exposure configured")])
    return details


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


# ---------------------------------------------------------------- one-shot operations

SCOPE_KEYS = ("stores", "blueprints", "tallies", "definitions", "procedures")
ONESHOT_STORE = {"task": "tasks", "snapshot": "snapshots", "recovery": "recoveries"}


def _oneshot_name(doc, errors):
    return _vault_name(doc, errors)


def _check_mesh_ref(spec, meshes, errors, check_exists=True):
    mesh_ref = spec.get("meshRef")
    if not _nonempty_str(mesh_ref):
        errors.append(err("spec.meshRef", "invalid",
                          "spec.meshRef is required and must be a non-empty string"))
        return None
    if check_exists and mesh_ref not in meshes:
        errors.append(err("spec.meshRef", "invalid",
                          f"spec.meshRef references mesh {mesh_ref!r} which does not exist"))
    return mesh_ref


def _validate_scope(scope, errors):
    if not isinstance(scope, dict):
        errors.append(err("spec.scope", "invalid", "spec.scope must be a mapping"))
        return scope
    for key, value in scope.items():
        path = f"spec.scope.{key}"
        if key not in SCOPE_KEYS:
            errors.append(err(path, "invalid",
                              f"unknown scope key {key!r}; allowed: {', '.join(SCOPE_KEYS)}"))
        elif value is not None and (not isinstance(value, list)
                                    or not all(_nonempty_str(x) for x in value)):
            errors.append(err(path, "invalid", f"{path} must be a list of non-empty strings"))
    return scope


def _validate_job_resources(spec, errors):
    resources = spec.get("resources")
    if resources is None:
        resources = {}
    if not isinstance(resources, dict):
        errors.append(err("spec.resources", "invalid", "spec.resources must be a mapping"))
        resources = {}
    out = {}
    mem = validate_resource(resources.get("memory"), "spec.resources.memory", "memory",
                            parse_memory, errors, default={"limit": "1Gi", "request": "1Gi"})
    if mem is not None:
        out["memory"] = mem
    if resources.get("cpu") is not None:
        cpu = validate_resource(resources.get("cpu"), "spec.resources.cpu", "cpu", parse_cpu, errors)
        if cpu is not None:
            out["cpu"] = cpu
    return out


def _validate_storage(storage, errors):
    if not isinstance(storage, dict):
        errors.append(err("spec.storage", "invalid", "spec.storage must be a mapping"))
        return storage
    out = {}
    for key, value in storage.items():
        if value is None:
            continue
        if key == "size":
            if parse_memory(value) is None:
                errors.append(err("spec.storage.size", "invalid",
                                  f"invalid storage size quantity: {value!r}"))
        elif key == "className":
            if not _nonempty_str(value):
                errors.append(err("spec.storage.className", "invalid",
                                  "spec.storage.className must be a non-empty string"))
        else:
            errors.append(err(f"spec.storage.{key}", "invalid", f"unknown field 'spec.storage.{key}'"))
        out[key] = value
    return out


def normalize_task_spec(raw, state, errors, check_refs=True):
    spec = {}
    mesh_ref = _check_mesh_ref(raw, state["meshes"], errors, check_refs)
    if mesh_ref is not None:
        spec["meshRef"] = mesh_ref
    inline = raw.get("inline")
    bundle = raw.get("bundleRef")
    set_count = sum(1 for v in (inline, bundle) if v is not None)
    if set_count != 1:
        errors.append(err("spec", "invalid",
                          "exactly one of 'spec.inline' or 'spec.bundleRef' must be set"))
    for key, value in (("inline", inline), ("bundleRef", bundle)):
        if value is None:
            continue
        if not _nonempty_str(value) or (key == "inline" and not value.strip()):
            errors.append(err(f"spec.{key}", "invalid", f"spec.{key} must be a non-empty string"))
        spec[key] = value
    return spec


def _normalize_job_common(raw, spec, errors):
    if raw.get("scope") is not None:
        spec["scope"] = _validate_scope(raw["scope"], errors)
    spec["resources"] = _validate_job_resources(raw, errors)


def normalize_snapshot_spec(raw, state, errors, check_refs=True):
    spec = {}
    mesh_ref = _check_mesh_ref(raw, state["meshes"], errors, check_refs)
    if mesh_ref is not None:
        spec["meshRef"] = mesh_ref
    if raw.get("storage") is not None:
        spec["storage"] = _validate_storage(raw["storage"], errors)
    _normalize_job_common(raw, spec, errors)
    return spec


def normalize_recovery_spec(raw, state, errors, check_refs=True):
    spec = {}
    mesh_ref = _check_mesh_ref(raw, state["meshes"], errors, check_refs)
    if mesh_ref is not None:
        spec["meshRef"] = mesh_ref
    snap_ref = raw.get("snapshotRef")
    if not _nonempty_str(snap_ref):
        errors.append(err("spec.snapshotRef", "invalid",
                          "spec.snapshotRef is required and must be a non-empty string"))
    else:
        spec["snapshotRef"] = snap_ref
        if check_refs:
            snap = state["snapshots"].get(snap_ref)
            if not isinstance(snap, dict):
                errors.append(err("spec.snapshotRef", "invalid",
                                  f"spec.snapshotRef references snapshot {snap_ref!r} "
                                  "which does not exist"))
            elif mesh_ref is not None:
                snap_mesh = snap.get("spec", {}).get("meshRef")
                if snap_mesh != mesh_ref:
                    errors.append(err("spec.snapshotRef", "invalid",
                                      f"snapshot '{snap_ref}' belongs to mesh '{snap_mesh}', "
                                      f"not '{mesh_ref}'"))
    _normalize_job_common(raw, spec, errors)
    return spec


NORMALIZERS = {
    "task": normalize_task_spec,
    "snapshot": normalize_snapshot_spec,
    "recovery": normalize_recovery_spec,
}


def _not_found(kind, name):
    return CliError([err("metadata.name", "not_found", f"{kind} {name!r} not found")])


def _require_kind_name(kind, args):
    if not args:
        raise CliError([err("metadata.name", "required", f"{kind} name is required")])
    return args[0]


def oneshot_create(kind, args):
    doc = read_yaml(_file_arg(args))
    errors = []
    name = _oneshot_name(doc, errors)
    raw = _vault_spec_input(doc, errors)
    state = load_all()
    items = state[ONESHOT_STORE[kind]]
    spec = NORMALIZERS[kind](raw, state, errors)
    if name is not None and name in items:
        errors.append(err("metadata.name", "duplicate", f"{kind} {name!r} already exists"))
    if errors:
        raise CliError(errors)
    resource = {"metadata": {"name": name}, "spec": spec, "status": {"state": "Initializing"}}
    items[name] = resource
    save_all(state)
    return resource


def _diff_paths(old, new, path, out):
    if isinstance(old, dict) and isinstance(new, dict):
        for key in sorted(set(old) | set(new)):
            child = f"{path}.{key}"
            if key not in old or key not in new:
                out.append(child)
            else:
                _diff_paths(old[key], new[key], child, out)
    elif old != new:
        out.append(path)


def oneshot_update(kind, args):
    doc = read_yaml(_file_arg(args))
    errors = []
    name = _oneshot_name(doc, errors)
    if name is None:
        raise CliError(errors)
    state = load_all()
    items = state[ONESHOT_STORE[kind]]
    if name not in items:
        raise _not_found(kind, name)
    stored = items[name]
    raw = _vault_spec_input(doc, errors)
    if errors:
        raise CliError(errors)
    raw = json.loads(json.dumps(raw, default=str))
    new_spec = NORMALIZERS[kind](raw, state, [], check_refs=False)
    changed = []
    _diff_paths(stored.get("spec", {}), new_spec, "spec", changed)
    if changed:
        raise CliError([err(path, "immutable",
                            f"field '{path}' is immutable after creation") for path in changed])
    return stored


def oneshot_list(kind, _args):
    items = load_all()[ONESHOT_STORE[kind]]
    return [{"name": n, "status": items[n].get("status", {})} for n in sorted(items)]


def oneshot_describe(kind, args):
    name = _require_kind_name(kind, args)
    items = load_all()[ONESHOT_STORE[kind]]
    if name not in items:
        raise _not_found(kind, name)
    return items[name]


def oneshot_delete(kind, args):
    name = _require_kind_name(kind, args)
    state = load_all()
    items = state[ONESHOT_STORE[kind]]
    if name not in items:
        raise _not_found(kind, name)
    if kind == "snapshot":
        dependents = sorted(
            rname for rname, r in state["recoveries"].items()
            if isinstance(r, dict) and r.get("spec", {}).get("snapshotRef") == name
        )
        if dependents:
            raise CliError([err(
                "metadata.name", "conflict",
                f"snapshot {name!r} cannot be deleted: referenced by recoveries: "
                + ", ".join(dependents),
            )])
    del items[name]
    save_all(state)
    return {"message": f"{kind} {name!r} deleted", "metadata": {"name": name}}


def _execute_task(spec):
    inline = spec.get("inline")
    if inline is None:
        return "Succeeded", None
    for index, line in enumerate(inline.splitlines(), start=1):
        command = line.strip()
        if not command:
            continue
        if command.startswith("FAIL:"):
            reason = command[len("FAIL:"):].strip()
            return "Failed", f"command {index} failed: {reason}"
    return "Succeeded", None


def _mesh_stable(state, mesh_ref):
    mesh = state["meshes"].get(mesh_ref)
    if not isinstance(mesh, dict):
        return False, f"mesh {mesh_ref!r} not found"
    if normalize_stored(mesh)["status"].get("stable") is not True:
        return False, f"mesh {mesh_ref!r} is not stable"
    return True, None


def oneshot_run(kind, args):
    name = _require_kind_name(kind, args)
    state = load_all()
    items = state[ONESHOT_STORE[kind]]
    if name not in items:
        raise _not_found(kind, name)
    resource = items[name]
    status = resource.get("status") or {}
    current = status.get("state")
    if current != "Initializing":
        raise CliError([err("status.state", "invalid",
                            f"resource is in state '{current}', expected 'Initializing'")])
    # Initializing -> Running -> terminal
    resource["status"] = {"state": "Running"}
    spec = resource.get("spec", {})
    if kind == "task":
        phase, detail = _execute_task(spec)
        new_status = {"state": phase}
        if detail is not None:
            new_status["detail"] = detail
    else:
        stable, reason = _mesh_stable(state, spec.get("meshRef"))
        if not stable:
            new_status = {"state": "Unknown", "detail": reason}
        else:
            new_status = {"state": "Succeeded"}
            if kind == "snapshot":
                new_status["storageRef"] = f"snapshot://{spec.get('meshRef')}/{name}"
    resource["status"] = new_status
    items[name] = resource
    save_all(state)
    return resource


def _bind(kind):
    return {
        "create": lambda a: oneshot_create(kind, a),
        "update": lambda a: oneshot_update(kind, a),
        "list": lambda a: oneshot_list(kind, a),
        "describe": lambda a: oneshot_describe(kind, a),
        "delete": lambda a: oneshot_delete(kind, a),
        "run": lambda a: oneshot_run(kind, a),
    }


ONESHOT_KINDS = {kind: _bind(kind) for kind in ONESHOT_STORE}


COMMANDS = {
    "migrate": cmd_migrate,
    "create": cmd_create,
    "update": cmd_update,
    "list": cmd_list,
    "describe": cmd_describe,
    "delete": cmd_delete,
    "shell": cmd_shell,
}

VAULT_COMMANDS = {
    "create": cmd_vault_create,
    "update": cmd_vault_update,
    "list": cmd_vault_list,
    "describe": cmd_vault_describe,
    "delete": cmd_vault_delete,
}

KINDS = {"mesh": COMMANDS, "vault": VAULT_COMMANDS}
KINDS.update(ONESHOT_KINDS)


def main(argv):
    try:
        kind = argv[0] if argv else None
        if kind not in KINDS or len(argv) < 2 or argv[1] not in KINDS[kind]:
            label = kind if kind in KINDS else "<" + "|".join(KINDS) + ">"
            run_cmd = ("|run NAME" if kind in ONESHOT_KINDS
                       else "|migrate NAME|shell NAME" if kind == "mesh" else "")
            raise CliError([err("", "invalid",
                                f"usage: meshctl.py {label} <create -f PATH|update -f PATH|list|"
                                f"describe NAME|delete NAME{run_cmd}>")])
        emit(KINDS[kind][argv[1]](argv[2:]))
        return 0
    except CliError as exc:
        emit({"errors": sorted(exc.errors, key=lambda e: (e.get("field", ""), e.get("type", "")))})
        return 1
    except Exception as exc:  # never write to stderr
        emit({"errors": [err("", "invalid", f"internal error: {exc}")]})
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
