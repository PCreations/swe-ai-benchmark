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

RUNTIME_CATALOG = {
    "3.0.0": "deprecated",
    "3.1.0": "skipped",
    "3.1.1": "supported",
    "4.0.0": "supported",
}
STRATEGIES = ("FullStop", "LiveMigration", "RollingPatch")
STAGES = {
    "FullStop": ["Migrate"],
    "RollingPatch": ["Migrate"],
    "LiveMigration": ["Prepare", "Replicate", "Switchover", "Finalize"],
}


def version_tuple(value):
    match = RUNTIME_RE.match(value) if isinstance(value, str) else None
    if not match:
        return None
    return tuple(int(g) for g in match.groups())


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
    errors = sorted(errors, key=lambda e: (e["field"], e["type"]))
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


def state_file(kind="mesh"):
    files = {
        "mesh": "meshes.json",
        "vault": "vaults.json",
        "task": "tasks.json",
        "snapshot": "snapshots.json",
        "recovery": "recoveries.json",
    }
    return state_dir() / files[kind]


def load_state(kind="mesh"):
    path = state_file(kind)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {}


def save_state(state, kind="mesh"):
    directory = state_dir()
    directory.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(directory), prefix=f".{kind}-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2, sort_keys=True)
        os.replace(tmp, state_file(kind))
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


def build_resource(doc, allow_zero=False):
    """Validate the document and return (resource, errors).

    ``allow_zero`` permits ``spec.instances == 0`` (used for post-merge
    validation during update, where 0 means "stop").
    """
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
    minimum = 0 if allow_zero else 1
    if (
        isinstance(instances, bool)
        or not isinstance(instances, int)
        or instances < minimum
    ):
        kind = "a non-negative" if allow_zero else "a positive"
        errors.append(
            err("spec.instances", "invalid", f"spec.instances must be {kind} integer")
        )
        instances = None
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
        elif runtime not in RUNTIME_CATALOG:
            errors.append(
                err(
                    "spec.runtime",
                    "invalid",
                    f"runtime version '{runtime}' is not in the runtime catalog",
                )
            )
        elif RUNTIME_CATALOG[runtime] == "skipped":
            errors.append(
                err(
                    "spec.runtime",
                    "invalid",
                    f"runtime version '{runtime}' is skipped and cannot be targeted",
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
    access = validate_access(spec_raw.get("access"), errors)
    if access is not None:
        spec["access"] = access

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
        if not isinstance(strategy, str) or strategy not in STRATEGIES:
            errors.append(
                err(
                    "spec.migration.strategy",
                    "invalid",
                    "spec.migration.strategy must be one of " + ", ".join(STRATEGIES),
                )
            )
        else:
            spec["migration"] = {"strategy": strategy}
            if strategy == "LiveMigration" and spec_raw.get("regions") is not None:
                errors.append(
                    err(
                        "spec.migration.strategy",
                        "invalid",
                        "LiveMigration strategy is not supported with multi-region topology",
                    )
                )
    spec.setdefault("migration", {"strategy": "FullStop"})

    if spec_raw.get("regions") is not None:
        regions = validate_regions(spec_raw["regions"], errors)
        if regions is not None:
            spec["regions"] = regions

    placement = validate_placement(spec_raw.get("placement"), errors)
    if placement is not None:
        spec["placement"] = placement

    bundle = spec_raw.get("configBundleRef")
    if bundle is not None:
        if not isinstance(bundle, str):
            errors.append(err("spec.configBundleRef", "invalid",
                              "spec.configBundleRef must be a string"))
        else:
            spec["configBundleRef"] = bundle

    if spec_raw.get("extensions") is not None:
        extensions = validate_extensions(spec_raw["extensions"], errors)
        if extensions is not None:
            spec["extensions"] = extensions

    network = validate_network(spec_raw.get("network"), instances, errors)
    if network is not None:
        spec["network"] = network

    exposure = validate_exposure(spec_raw.get("exposure"), errors)
    if exposure is not None:
        spec["exposure"] = exposure

    management = validate_management(spec_raw.get("management"), errors)
    if management is not None:
        spec["management"] = management

    tags = validate_tags(metadata.get("tags") if metadata else None, errors)

    if errors:
        return None, errors
    meta = {"name": name}
    if tags is not None:
        meta["tags"] = tags
    return {"metadata": meta, "spec": spec}, []


EXPOSE_TYPES = ("Internal", "DirectPort", "Balancer", "Gateway")
REGION_PROTOCOLS = ("TLSv1.2", "TLSv1.3")
KEYSTORE_FIELDS = ("secretRef", "alias", "filename")
REMOTE_OPTIONAL = ("credentialRef", "namespace", "clusterRef")
AFFINITY_TYPES = ("preferred", "required")
AFFINITY_SCOPES = ("node", "zone")
TELEMETRY_LABEL_TAGS = (
    ("targetLabels", "mesh.io/targetLabels"),
    ("probeTargetLabels", "mesh.io/probeTargetLabels"),
    ("instanceLabels", "mesh.io/instanceLabels"),
)


def _pos_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def validate_keystore(raw, base, errors):
    if not isinstance(raw, dict):
        errors.append(err(base, "invalid", f"{base} must be an object"))
        return None
    out = {}
    for key in KEYSTORE_FIELDS:
        field = f"{base}.{key}"
        value = raw.get(key)
        if value is None or value == "":
            errors.append(err(field, "required", f"{field} is required"))
        elif not isinstance(value, str):
            errors.append(err(field, "invalid", f"{field} must be a string"))
        else:
            out[key] = value
    return out


def validate_region_encryption(raw, expose_type, errors):
    base = "spec.regions.local.encryption"
    ts_field = f"{base}.transportKeyStore"
    if raw is None:
        if expose_type == "Gateway":
            errors.append(
                err(ts_field, "required",
                    f"{ts_field} is required when expose type is \"Gateway\"")
            )
        return None
    if not isinstance(raw, dict):
        errors.append(err(base, "invalid", f"{base} must be an object"))
        return None
    out = {}
    protocol = raw.get("protocol")
    if protocol is None:
        protocol = "TLSv1.3"
    if not isinstance(protocol, str) or protocol not in REGION_PROTOCOLS:
        errors.append(
            err(f"{base}.protocol", "invalid",
                f"{base}.protocol must be one of {', '.join(REGION_PROTOCOLS)}")
        )
    else:
        out["protocol"] = protocol
    for store in ("transportKeyStore", "relayKeyStore", "trustStore"):
        value = raw.get(store)
        if value is None:
            if store == "transportKeyStore" and expose_type == "Gateway":
                errors.append(
                    err(ts_field, "required",
                        f"{ts_field} is required when expose type is \"Gateway\"")
                )
            continue
        ks = validate_keystore(value, f"{base}.{store}", errors)
        if ks is not None:
            out[store] = ks
    return out


def validate_discovery(raw, errors):
    base = "spec.regions.local.discovery"
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        errors.append(err(base, "invalid", f"{base} must be an object"))
        return None
    dtype = raw.get("type")
    if dtype is None:
        dtype = "relay"
    if dtype != "relay":
        errors.append(err(f"{base}.type", "invalid", f"{base}.type must be \"relay\""))
    hb_base = f"{base}.heartbeat"
    hb_raw = raw.get("heartbeat")
    if hb_raw is None:
        hb_raw = {}
    if not isinstance(hb_raw, dict):
        errors.append(err(hb_base, "invalid", f"{hb_base} must be an object"))
        return None
    heartbeat = {}
    ok = True
    enabled = hb_raw.get("enabled")
    if enabled is None:
        enabled = True
    if not isinstance(enabled, bool):
        errors.append(err(f"{hb_base}.enabled", "invalid", f"{hb_base}.enabled must be a boolean"))
        ok = False
    heartbeat["enabled"] = enabled
    for key, default in (("interval", 10000), ("timeout", 30000)):
        value = hb_raw.get(key)
        if value is None:
            value = default
        if not _pos_int(value):
            errors.append(
                err(f"{hb_base}.{key}", "invalid", f"{hb_base}.{key} must be a positive integer")
            )
            ok = False
        heartbeat[key] = value
    if ok and heartbeat["interval"] >= heartbeat["timeout"]:
        errors.append(
            err(hb_base, "invalid",
                f"{hb_base}.interval ({heartbeat['interval']}) must be less than "
                f"{hb_base}.timeout ({heartbeat['timeout']})")
        )
        ok = False
    return {"type": dtype, "heartbeat": heartbeat} if ok else None


def validate_regions(raw, errors):
    base = "spec.regions"
    if not isinstance(raw, dict):
        errors.append(err(base, "invalid", f"{base} must be an object"))
        return None
    out = {}
    local_raw = raw.get("local")
    lbase = f"{base}.local"
    if local_raw is None:
        errors.append(err(lbase, "required", f"{lbase} is required"))
    elif not isinstance(local_raw, dict):
        errors.append(err(lbase, "invalid", f"{lbase} must be an object"))
    else:
        local = {}
        lname = local_raw.get("name")
        if lname is None or lname == "":
            errors.append(err(f"{lbase}.name", "required", f"{lbase}.name is required"))
        elif not isinstance(lname, str):
            errors.append(err(f"{lbase}.name", "invalid", f"{lbase}.name must be a string"))
        else:
            local["name"] = lname
        expose_raw = local_raw.get("expose")
        expose_type = None
        if expose_raw is not None and not isinstance(expose_raw, dict):
            errors.append(err(f"{lbase}.expose", "invalid", f"{lbase}.expose must be an object"))
        else:
            etype = (expose_raw or {}).get("type")
            efield = f"{lbase}.expose.type"
            if etype is None or etype == "":
                errors.append(err(efield, "required", f"{efield} is required"))
            elif not isinstance(etype, str) or etype not in EXPOSE_TYPES:
                errors.append(
                    err(efield, "invalid", f"{efield} must be one of {', '.join(EXPOSE_TYPES)}")
                )
            else:
                expose_type = etype
                local["expose"] = {"type": etype}
        if "maxRelayNodes" in local_raw:
            value = local_raw["maxRelayNodes"]
            field = f"{lbase}.maxRelayNodes"
            if not _pos_int(value):
                errors.append(err(field, "invalid", f"{field} must be an integer greater than 0"))
            else:
                local["maxRelayNodes"] = value
        encryption = validate_region_encryption(
            local_raw.get("encryption"), expose_type, errors
        )
        if encryption is not None:
            local["encryption"] = encryption
        discovery = validate_discovery(local_raw.get("discovery"), errors)
        if discovery is not None:
            local["discovery"] = discovery
        out["local"] = local

    remotes_raw = raw.get("remotes")
    if remotes_raw is not None:
        rbase = f"{base}.remotes"
        if not isinstance(remotes_raw, list):
            errors.append(err(rbase, "invalid", f"{rbase} must be an array"))
        else:
            remotes = []
            seen = set()
            for index, entry in enumerate(remotes_raw):
                ebase = f"{rbase}[{index}]"
                if not isinstance(entry, dict):
                    errors.append(err(ebase, "invalid", f"{ebase} must be an object"))
                    continue
                remote = {}
                for key in ("name", "url"):
                    value = entry.get(key)
                    field = f"{ebase}.{key}"
                    if value is None or value == "":
                        errors.append(err(field, "required", f"{field} is required"))
                    elif not isinstance(value, str):
                        errors.append(err(field, "invalid", f"{field} must be a string"))
                    else:
                        remote[key] = value
                if "name" in remote:
                    if remote["name"] in seen:
                        errors.append(
                            err(f"{ebase}.name", "duplicate",
                                f"duplicate remote name '{remote['name']}' in {rbase}")
                        )
                    seen.add(remote["name"])
                for key in REMOTE_OPTIONAL:
                    value = entry.get(key)
                    if value is None:
                        continue
                    field = f"{ebase}.{key}"
                    if not isinstance(value, str):
                        errors.append(err(field, "invalid", f"{field} must be a string"))
                    else:
                        remote[key] = value
                remotes.append(remote)
            out["remotes"] = remotes
    return out


def region_warnings(spec):
    local = (spec.get("regions") or {}).get("local") or {}
    enc = local.get("encryption")
    if isinstance(enc, dict) and "trustStore" not in enc:
        field = "spec.regions.local.encryption.trustStore"
        return [{"field": field,
                 "message": f"{field} is not set; remote region certificates "
                            "will not be verified"}]
    return []


def validate_placement(raw, errors):
    base = "spec.placement"
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        errors.append(err(base, "invalid", f"{base} must be an object"))
        return None
    aff_base = f"{base}.affinity"
    aff = raw.get("affinity")
    if aff is None:
        aff = {}
    if not isinstance(aff, dict):
        errors.append(err(aff_base, "invalid", f"{aff_base} must be an object"))
        return None
    out = {}
    ok = True
    for key, default, allowed in (
        ("type", "preferred", AFFINITY_TYPES),
        ("scope", "node", AFFINITY_SCOPES),
    ):
        value = aff.get(key)
        if value is None:
            value = default
        if not isinstance(value, str) or value not in allowed:
            errors.append(
                err(f"{aff_base}.{key}", "invalid",
                    f"{aff_base}.{key} must be one of {', '.join(allowed)}")
            )
            ok = False
        out[key] = value
    return {"affinity": out} if ok else None


def validate_extensions(raw, errors):
    base = "spec.extensions"
    if not isinstance(raw, list):
        errors.append(err(base, "invalid", f"{base} must be an array"))
        return None
    out = []
    for index, entry in enumerate(raw):
        ebase = f"{base}[{index}]"
        if not isinstance(entry, dict):
            errors.append(err(ebase, "invalid", f"{ebase} must be an object"))
            continue
        url = entry.get("url")
        artifact = entry.get("artifact")
        if (url is None) == (artifact is None):
            errors.append(err(ebase, "invalid", "exactly one of 'url' or 'artifact' must be set"))
            continue
        ext = {}
        for key, value in (("url", url), ("artifact", artifact),
                           ("integrity", entry.get("integrity"))):
            if value is None:
                continue
            if not isinstance(value, str):
                errors.append(err(f"{ebase}.{key}", "invalid", f"{ebase}.{key} must be a string"))
            else:
                ext[key] = value
        out.append(ext)
    return out


def validate_tags(raw, errors):
    if raw is None:
        return None
    if not isinstance(raw, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in raw.items()
    ):
        errors.append(err("metadata.tags", "invalid",
                          "metadata.tags must be a map of string to string"))
        return None
    return dict(raw)


def telemetry_probe(tags):
    tags = tags or {}
    if str(tags.get("mesh.io/telemetry", "true")).strip().lower() == "false":
        return {"enabled": False}
    probe = {"enabled": True}
    labels = {}
    for key, tag in TELEMETRY_LABEL_TAGS:
        if tag in tags:
            labels[key] = [p.strip() for p in tags[tag].split(",") if p.strip()]
    if labels:
        probe["labels"] = labels
    return probe


EXPOSURE_FIELDS = {
    "Gateway": ("hostname", "annotations"),
    "DirectPort": ("port", "directPort"),
    "Balancer": ("port",),
}
DEFAULT_EXPOSURE_PORT = 11222
GATEWAY_PORT = 443
MANAGEMENT_PORT = 9990


def _valid_port(value):
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and 1 <= value <= 65535
    )


def validate_exposure(raw, errors):
    base = "spec.exposure"
    if raw is None:
        return None
    if not isinstance(raw, dict):
        errors.append(err(base, "invalid", f"{base} must be an object"))
        return None
    exp_type = raw.get("type")
    if exp_type is None or exp_type == "":
        errors.append(err(f"{base}.type", "required", f"{base}.type is required"))
        return None
    if not isinstance(exp_type, str) or exp_type not in EXPOSURE_FIELDS:
        errors.append(
            err(
                f"{base}.type",
                "invalid",
                f"{base}.type must be one of " + ", ".join(EXPOSURE_FIELDS),
            )
        )
        return None
    allowed = EXPOSURE_FIELDS[exp_type]
    out = {"type": exp_type}
    for key, value in raw.items():
        if key == "type" or value is None:
            continue
        field = f"{base}.{key}"
        if key not in allowed:
            errors.append(
                err(field, "forbidden",
                    f"field '{field}' is forbidden for exposure type '{exp_type}'")
            )
            continue
        if key == "hostname":
            if not _is_nonempty_str(value):
                errors.append(err(field, "invalid", f"{field} must be a non-empty string"))
            else:
                out[key] = value
        elif key == "annotations":
            if not isinstance(value, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in value.items()
            ):
                errors.append(
                    err(field, "invalid", f"{field} must be a map of string to string")
                )
            else:
                out[key] = dict(value)
        else:  # port / directPort
            if not _valid_port(value):
                errors.append(
                    err(field, "invalid", f"{field} must be an integer between 1 and 65535")
                )
            else:
                out[key] = value
    if "port" in allowed:
        out.setdefault("port", DEFAULT_EXPOSURE_PORT)
    return out


def validate_management(raw, errors):
    base = "spec.management"
    if raw is None:
        return None
    if not isinstance(raw, dict):
        errors.append(err(base, "invalid", f"{base} must be an object"))
        return None
    enabled = raw.get("enabled", False)
    if enabled is None:
        enabled = False
    if not isinstance(enabled, bool):
        errors.append(err(f"{base}.enabled", "invalid", f"{base}.enabled must be a boolean"))
        return None
    for key in raw:
        if key != "enabled":
            field = f"{base}.{key}"
            errors.append(err(field, "forbidden", f"field '{field}' is forbidden"))
    return {"enabled": enabled}


def connection_details(name, spec):
    exposure = spec.get("exposure")
    if not isinstance(exposure, dict):
        return None
    exp_type = exposure.get("type")
    if exp_type == "Gateway":
        host = exposure.get("hostname") or f"{name}.gateway.local"
        port = GATEWAY_PORT
    elif exp_type == "DirectPort":
        host = name
        port = exposure.get("directPort") or exposure.get("port") or DEFAULT_EXPOSURE_PORT
    elif exp_type == "Balancer":
        host = f"{name}-external"
        port = exposure.get("port") or DEFAULT_EXPOSURE_PORT
    else:
        return None
    return {"host": host, "port": port, "protocol": "https"}


def management_enabled(spec):
    management = spec.get("management")
    return isinstance(management, dict) and management.get("enabled") is True


DIGEST_ALGORITHMS = ("SHA-256", "SHA-384", "SHA-512")
ENCRYPTION_SOURCES = ("None", "Secret", "Service")
CLIENT_MODES = ("None", "Authenticate", "Validate")


def _is_nonempty_str(value):
    return isinstance(value, str) and value != ""


def runtime_warnings(runtime):
    if isinstance(runtime, str) and RUNTIME_CATALOG.get(runtime) == "deprecated":
        return [
            {"field": "spec.runtime", "message": f"runtime version '{runtime}' is deprecated"}
        ]
    return []


def emit_resource(resource, warnings):
    out = render(resource)
    if warnings:
        out["warnings"] = sorted(warnings, key=lambda w: (w["field"], w["message"]))
    return emit(out)


def validate_access(raw, errors):
    base = "spec.access"
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        errors.append(err(base, "invalid", f"{base} must be an object"))
        return None
    access = {}

    # authentication
    auth_base = f"{base}.authentication"
    auth_raw = raw.get("authentication")
    if auth_raw is None:
        auth_raw = {}
    enabled = True
    if not isinstance(auth_raw, dict):
        errors.append(err(auth_base, "invalid", f"{auth_base} must be an object"))
        auth_raw = {}
    value = auth_raw.get("enabled")
    if isinstance(value, bool):
        enabled = value
    elif value is not None:
        errors.append(
            err(f"{auth_base}.enabled", "invalid", f"{auth_base}.enabled must be a boolean")
        )
    auth = {"enabled": enabled}
    digest = auth_raw.get("digestAlgorithm")
    digest_field = f"{auth_base}.digestAlgorithm"
    if not enabled:
        if digest is not None:
            errors.append(
                err(digest_field, "forbidden",
                    f"{digest_field} is forbidden when authentication is disabled")
            )
    elif digest is None:
        auth["digestAlgorithm"] = "SHA-256"
    elif not isinstance(digest, str) or digest not in DIGEST_ALGORITHMS:
        errors.append(
            err(digest_field, "invalid",
                f"{digest_field} must be one of {', '.join(DIGEST_ALGORITHMS)}")
        )
    else:
        auth["digestAlgorithm"] = digest
    access["authentication"] = auth

    cred = raw.get("credentialRef")
    cred_field = f"{base}.credentialRef"
    if cred is not None:
        if not enabled:
            errors.append(
                err(cred_field, "forbidden",
                    f"{cred_field} is forbidden when authentication is disabled")
            )
        elif not isinstance(cred, str):
            errors.append(err(cred_field, "invalid", f"{cred_field} must be a string"))
        else:
            access["credentialRef"] = cred

    # permissions
    perm_base = f"{base}.permissions"
    perm_raw = raw.get("permissions")
    if perm_raw is None:
        perm_raw = {}
    if not isinstance(perm_raw, dict):
        errors.append(err(perm_base, "invalid", f"{perm_base} must be an object"))
        perm_raw = {}
    perm_enabled = perm_raw.get("enabled")
    if perm_enabled is None:
        perm_enabled = False
    elif not isinstance(perm_enabled, bool):
        errors.append(
            err(f"{perm_base}.enabled", "invalid", f"{perm_base}.enabled must be a boolean")
        )
        perm_enabled = False
    permissions = {"enabled": perm_enabled}
    if perm_enabled:
        roles_field = f"{perm_base}.roles"
        roles_raw = perm_raw.get("roles")
        if roles_raw is None or roles_raw == []:
            errors.append(
                err(roles_field, "required",
                    f"{roles_field} is required when permissions are enabled")
            )
        elif not isinstance(roles_raw, list):
            errors.append(err(roles_field, "invalid", f"{roles_field} must be an array"))
        else:
            roles = []
            seen = set()
            duplicates = set()
            for index, role in enumerate(roles_raw):
                role_base = f"{roles_field}[{index}]"
                if not isinstance(role, dict):
                    errors.append(err(role_base, "invalid", f"{role_base} must be an object"))
                    continue
                role_name = role.get("name")
                if role_name is None or role_name == "":
                    errors.append(
                        err(f"{role_base}.name", "required", f"{role_base}.name is required")
                    )
                elif not isinstance(role_name, str):
                    errors.append(
                        err(f"{role_base}.name", "invalid", f"{role_base}.name must be a string")
                    )
                else:
                    if role_name in seen:
                        duplicates.add(role_name)
                    seen.add(role_name)
                perms = role.get("permissions")
                if perms is None or perms == []:
                    errors.append(
                        err(f"{role_base}.permissions", "required",
                            f"{role_base}.permissions is required")
                    )
                elif not isinstance(perms, list) or not all(
                    _is_nonempty_str(p) for p in perms
                ):
                    errors.append(
                        err(f"{role_base}.permissions", "invalid",
                            f"{role_base}.permissions must be an array of non-empty strings")
                    )
                roles.append({"name": role_name, "permissions": perms})
            for dup in sorted(duplicates):
                errors.append(
                    err(roles_field, "duplicate", f"duplicate role name '{dup}' in {roles_field}")
                )
            permissions["roles"] = roles
    access["permissions"] = permissions

    # encryption
    enc_base = f"{base}.encryption"
    enc_raw = raw.get("encryption")
    if enc_raw is None:
        enc_raw = {}
    if not isinstance(enc_raw, dict):
        errors.append(err(enc_base, "invalid", f"{enc_base} must be an object"))
        enc_raw = {}
    source = enc_raw.get("source")
    if source is None:
        source = "None"
    source_ok = isinstance(source, str) and source in ENCRYPTION_SOURCES
    if not source_ok:
        errors.append(
            err(f"{enc_base}.source", "invalid",
                f"{enc_base}.source must be one of {', '.join(ENCRYPTION_SOURCES)}")
        )
    encryption = {"source": source}
    for ref_key, ref_source in (("certRef", "Secret"), ("certServiceRef", "Service")):
        ref_field = f"{enc_base}.{ref_key}"
        ref = enc_raw.get(ref_key)
        if not source_ok:
            if ref is not None:
                encryption[ref_key] = ref
            continue
        if source == ref_source:
            if ref is None or ref == "":
                errors.append(
                    err(ref_field, "required",
                        f"{ref_field} is required when {enc_base}.source is \"{ref_source}\"")
                )
            elif not isinstance(ref, str):
                errors.append(err(ref_field, "invalid", f"{ref_field} must be a string"))
            else:
                encryption[ref_key] = ref
        elif ref is not None:
            errors.append(
                err(ref_field, "forbidden",
                    f"{ref_field} is forbidden when {enc_base}.source is \"{source}\"")
            )
    mode = enc_raw.get("clientMode")
    if mode is None:
        mode = "None"
    mode_field = f"{enc_base}.clientMode"
    if not isinstance(mode, str) or mode not in CLIENT_MODES:
        errors.append(
            err(mode_field, "invalid", f"{mode_field} must be one of {', '.join(CLIENT_MODES)}")
        )
    elif source == "None" and mode != "None":
        errors.append(
            err(mode_field, "invalid",
                f"{mode_field} must be \"None\" when {enc_base}.source is \"None\"")
        )
    encryption["clientMode"] = mode
    access["encryption"] = encryption

    return access


def default_replication_factor(instances):
    return max(1, min(2, instances or 1))


def validate_network(raw, instances, errors):
    base = "spec.network"
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        errors.append(err(base, "invalid", f"{base} must be an object"))
        return None
    network = {}
    ok = True

    # storage
    storage_raw = raw.get("storage")
    if storage_raw is None:
        storage_raw = {}
    if not isinstance(storage_raw, dict):
        errors.append(err(f"{base}.storage", "invalid", f"{base}.storage must be an object"))
        ok = False
    else:
        storage = {}
        size = storage_raw.get("size")
        if size is None:
            storage["size"] = DEFAULT_MEMORY
        else:
            text, value = parse_memory(size)
            if value is None:
                errors.append(
                    err(
                        f"{base}.storage.size",
                        "invalid",
                        f"{base}.storage.size must be a non-negative integer "
                        "optionally suffixed with Ki, Mi, Gi or Ti",
                    )
                )
                ok = False
            else:
                storage["size"] = text
        ephemeral = storage_raw.get("ephemeral")
        if ephemeral is None:
            storage["ephemeral"] = False
        elif isinstance(ephemeral, bool):
            storage["ephemeral"] = ephemeral
        else:
            errors.append(
                err(
                    f"{base}.storage.ephemeral",
                    "invalid",
                    f"{base}.storage.ephemeral must be a boolean",
                )
            )
            ok = False
        class_name = storage_raw.get("className")
        if class_name is not None:
            if not isinstance(class_name, str) or class_name == "":
                errors.append(
                    err(
                        f"{base}.storage.className",
                        "invalid",
                        f"{base}.storage.className must be a non-empty string",
                    )
                )
                ok = False
            else:
                storage["className"] = class_name
        network["storage"] = storage

    # replication factor
    field = f"{base}.replicationFactor"
    rf = raw.get("replicationFactor")
    if rf is None:
        network["replicationFactor"] = default_replication_factor(instances)
    elif isinstance(rf, bool) or not isinstance(rf, int):
        errors.append(err(field, "invalid", f"{field} must be a positive integer"))
        ok = False
    elif rf < 1:
        errors.append(err(field, "invalid", f"{field} ({rf}) must be at least 1"))
        ok = False
    elif instances is not None and instances > 0 and rf > instances:
        errors.append(
            err(
                field,
                "invalid",
                f"{field} ({rf}) must not exceed spec.instances ({instances})",
            )
        )
        ok = False
    else:
        network["replicationFactor"] = rf

    return network if ok else None


# --------------------------------------------------------------------------
# Status / conditions / rendering
# --------------------------------------------------------------------------


def set_condition(status, type_, value="True", message=""):
    conds = [c for c in status.get("conditions", []) if c["type"] != type_]
    conds.append({"type": type_, "status": value, "message": message})
    conds.sort(key=lambda c: c["type"])
    status["conditions"] = conds


def clear_condition(status, type_):
    status["conditions"] = [
        c for c in status.get("conditions", []) if c["type"] != type_
    ]


def condition_status(status, type_):
    for c in status.get("conditions", []):
        if c["type"] == type_:
            return c["status"]
    return None


def compute_stable(status):
    return (
        condition_status(status, "Healthy") == "True"
        and condition_status(status, "PrechecksPassed") == "True"
        and condition_status(status, "GracefulShutdown") in (None, "False")
        and condition_status(status, "Scaling") in (None, "False")
        and condition_status(status, "Migration") in (None, "False")
    )


def render(resource):
    """Return the externally visible form of a stored resource."""
    out = json.loads(json.dumps(resource))
    out.pop("_pending", None)
    spec = out.get("spec", {})
    name = out.get("metadata", {}).get("name", "")
    status = out.get("status")
    if isinstance(status, dict):
        status["telemetryProbe"] = telemetry_probe(out.get("metadata", {}).get("tags"))
        status.pop("connectionDetails", None)
        status.pop("managementConnectionDetails", None)
        details = connection_details(name, spec)
        if details is not None:
            status["connectionDetails"] = details
        if management_enabled(spec):
            status["managementConnectionDetails"] = {
                "host": f"{name}-admin",
                "port": MANAGEMENT_PORT,
                "protocol": "https",
            }
    storage = out.get("spec", {}).get("network", {}).get("storage")
    if isinstance(storage, dict) and storage.get("ephemeral") is True:
        out["spec"]["network"]["storage"] = {"ephemeral": True}
    return out


def sync_region_conditions(spec, status):
    if spec.get("regions") is not None:
        for type_ in ("DiscoveryRelayReady", "RegionViewFormed"):
            if condition_status(status, type_) is None:
                set_condition(status, type_, "False", "")
    else:
        clear_condition(status, "DiscoveryRelayReady")
        clear_condition(status, "RegionViewFormed")


def settle(resource):
    """Complete a pending transition. Returns True if the resource changed."""
    if not resource.get("_pending"):
        return False
    status = resource["status"]
    count = resource["spec"]["instances"]
    if count > 0:
        status["instances"] = {"ready": count, "starting": 0, "stopped": 0}
        status["state"] = "Running"
    clear_condition(status, "Scaling")
    status["stable"] = compute_stable(status)
    resource.pop("_pending", None)
    return True


def deep_merge(base, patch):
    """Merge ``patch`` into a copy of ``base``; ``None`` leaves are ignored."""
    result = dict(base)
    for key, value in patch.items():
        if value is None:
            continue
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------


def parse_error(message):
    return fail([err("", "parse", message)])


def read_doc(args, verb):
    """Return (doc, None) or (None, exit_code) after emitting a parse error."""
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
        return None, parse_error(f"{verb} requires -f <path>")
    if yaml is None:
        return None, parse_error("PyYAML is not installed")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        return None, parse_error(f"cannot read file: {exc}")
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        return None, parse_error(f"cannot parse YAML: {exc}")
    if not isinstance(doc, dict):
        return None, parse_error("YAML document must be a mapping")
    return doc, None


def cmd_create(args):
    doc, code = read_doc(args, "create")
    if doc is None:
        return code

    resource, errors = build_resource(doc)
    if errors:
        return fail(errors)

    state = load_state()
    name = resource["metadata"]["name"]
    if name in state:
        return fail([err("metadata.name", "duplicate", f"mesh '{name}' already exists")])
    count = resource["spec"]["instances"]
    resource["status"] = {
        "state": "Running",
        "stable": True,
        "instances": {"ready": count, "starting": 0, "stopped": 0},
        "conditions": [],
    }
    set_condition(resource["status"], "Healthy")
    set_condition(resource["status"], "PrechecksPassed")
    sync_region_conditions(resource["spec"], resource["status"])
    state[name] = resource
    save_state(state)
    warnings = runtime_warnings(resource["spec"].get("runtime"))
    warnings += region_warnings(resource["spec"])
    return emit_resource(resource, warnings)


def drop_inherited_access(merged, patch_access):
    """Drop stored access values that the patch's discriminator change invalidates.

    Values given explicitly in the patch are kept (and validated as usual).
    """
    access = merged.get("access")
    if not isinstance(access, dict) or not isinstance(patch_access, dict):
        return
    patch_auth = patch_access.get("authentication")
    patch_auth = patch_auth if isinstance(patch_auth, dict) else {}
    auth = access.get("authentication")
    if patch_auth.get("enabled") is False and isinstance(auth, dict):
        if patch_auth.get("digestAlgorithm") is None:
            auth.pop("digestAlgorithm", None)
        if patch_access.get("credentialRef") is None:
            access.pop("credentialRef", None)
    patch_enc = patch_access.get("encryption")
    enc = access.get("encryption")
    if isinstance(patch_enc, dict) and isinstance(enc, dict) and patch_enc.get("source"):
        keys = ["certRef", "certServiceRef"]
        if patch_enc.get("source") == "None":
            keys.append("clientMode")
        for key in keys:
            if patch_enc.get(key) is None:
                enc.pop(key, None)


def size_changed(old, new):
    _, old_val = parse_memory(old)
    _, new_val = parse_memory(new)
    if old_val is not None and new_val is not None:
        return old_val != new_val
    return str(old) != str(new)


def cmd_update(args):
    doc, code = read_doc(args, "update")
    if doc is None:
        return code

    errors = []
    metadata = doc.get("metadata")
    if metadata is not None and not isinstance(metadata, dict):
        return fail([err("metadata", "invalid", "metadata must be an object")])
    name = metadata.get("name") if metadata else None
    if name is None or name == "":
        return fail([err("metadata.name", "required", "metadata.name is required")])
    if not isinstance(name, str):
        return fail([err("metadata.name", "invalid", "metadata.name must be a string")])

    state = load_state()
    if name not in state:
        return not_found(name)
    stored = state[name]
    settle(stored)  # any earlier transient transition has completed by now
    old_spec = stored["spec"]
    old_status = stored["status"]
    old_count = old_spec["instances"]

    patch = doc.get("spec")
    if patch is None:
        patch = {}
    if not isinstance(patch, dict):
        return fail([err("spec", "invalid", "spec must be an object")])

    find_forbidden(patch, "spec", errors)

    stopped = old_count == 0 and any(
        c["type"] == "GracefulShutdown" for c in old_status.get("conditions", [])
    )
    merged = deep_merge(old_spec, patch)
    if "configBundleRef" in patch and patch["configBundleRef"] is None:
        merged.pop("configBundleRef", None)
    drop_inherited_access(merged, patch.get("access"))
    patch_exposure = patch.get("exposure")
    old_exposure = old_spec.get("exposure")
    if (
        isinstance(patch_exposure, dict)
        and isinstance(old_exposure, dict)
        and patch_exposure.get("type") not in (None, old_exposure.get("type"))
    ):
        # a mode change replaces the exposure block instead of merging into it
        merged["exposure"] = dict(patch_exposure)

    # immutable management endpoint flag
    patch_management = patch.get("management")
    if isinstance(patch_management, dict):
        new_enabled = patch_management.get("enabled")
        if isinstance(new_enabled, bool) and new_enabled != management_enabled(old_spec):
            field = "spec.management.enabled"
            errors.append(
                err(field, "immutable", f"field '{field}' is immutable after creation")
            )
    resuming = False
    if "instances" in patch and patch["instances"] is None and stopped:
        merged["instances"] = old_status.get("desiredInstancesOnResume", 1)
        resuming = True

    # immutable storage size
    patch_network = patch.get("network")
    new_storage = patch_network.get("storage") if isinstance(patch_network, dict) else None
    if isinstance(new_storage, dict) and new_storage.get("size") is not None:
        old_size = old_spec["network"]["storage"]["size"]
        new_size = new_storage["size"]
        if size_changed(old_size, new_size):
            field = "spec.network.storage.size"
            errors.append(
                err(field, "immutable", f"field '{field}' is immutable after creation")
            )
        else:
            merged["network"]["storage"]["size"] = old_size

    new_meta = {"name": name}
    if "tags" in metadata:
        if metadata["tags"] is not None:
            new_meta["tags"] = metadata["tags"]
    elif "tags" in stored.get("metadata", {}):
        new_meta["tags"] = stored["metadata"]["tags"]
    resource, build_errors = build_resource(
        {"metadata": new_meta, "spec": merged}, allow_zero=True
    )
    errors.extend(build_errors)

    # runtime version change / migration rules
    old_runtime = old_spec.get("runtime")
    new_runtime = merged.get("runtime")
    old_strategy = old_spec.get("migration", {}).get("strategy", "FullStop")
    merged_migration = merged.get("migration")
    new_strategy = (
        merged_migration.get("strategy") if isinstance(merged_migration, dict) else None
    )
    if new_strategy is None:
        new_strategy = "FullStop"
    active = old_status.get("migration")
    start_migration = False
    rollback = False
    if active:
        if new_strategy != old_strategy:
            errors.append(
                err("spec.migration.strategy", "invalid",
                    "cannot change migration strategy while a migration is in progress")
            )
        if new_runtime != old_runtime:
            if old_strategy == "LiveMigration" and new_runtime == active.get("sourceRuntime"):
                rollback = True
            else:
                errors.append(
                    err("spec.runtime", "invalid",
                        "cannot change runtime version while a migration is in progress")
                )
    elif (
        old_runtime is not None
        and new_runtime != old_runtime
        and new_runtime in RUNTIME_CATALOG
        and RUNTIME_CATALOG[new_runtime] != "skipped"
    ):
        src = version_tuple(old_runtime)
        dst = version_tuple(new_runtime)
        if src is not None and dst is not None:
            if dst < src:
                errors.append(
                    err("spec.runtime", "invalid",
                        f"version downgrade from '{old_runtime}' to '{new_runtime}' "
                        "is not allowed")
                )
            if new_strategy == "RollingPatch":
                if src[:2] != dst[:2]:
                    errors.append(
                        err("spec.runtime", "invalid",
                            "RollingPatch strategy requires the same major and minor "
                            f"version (from '{old_runtime}' to '{new_runtime}')")
                    )
                if dst[0] < 4:
                    errors.append(
                        err("spec.runtime", "invalid",
                            "RollingPatch strategy requires target major version "
                            f"of at least 4 (got '{new_runtime}')")
                    )
            start_migration = True

    if errors:
        return fail(errors)

    new_spec = resource["spec"]
    new_count = new_spec["instances"]
    status = json.loads(json.dumps(old_status))
    status["stable"] = True
    pending = False

    if stopped and new_count > 0:
        resuming = True
    if resuming:
        clear_condition(status, "GracefulShutdown")
        status.pop("desiredInstancesOnResume", None)
        status["instances"] = {"ready": 0, "starting": new_count, "stopped": 0}
        status["state"] = "Running"
        status["stable"] = False
        pending = True
    elif old_count > 0 and new_count == 0:
        clear_condition(status, "Scaling")
        set_condition(status, "GracefulShutdown")
        status["desiredInstancesOnResume"] = old_count
        status["instances"] = {"ready": 0, "starting": 0, "stopped": old_count}
        status["state"] = "Stopped"
    elif new_count > old_count:
        set_condition(
            status, "Scaling", "True", f"scaling up from {old_count} to {new_count} instances"
        )
        status["instances"] = {
            "ready": old_count,
            "starting": new_count - old_count,
            "stopped": 0,
        }
        status["state"] = "Running"
        status["stable"] = False
        pending = True
    elif 0 < new_count < old_count:
        set_condition(
            status, "Scaling", "True", f"scaling down from {old_count} to {new_count} instances"
        )
        status["instances"] = {"ready": new_count, "starting": 0, "stopped": 0}
        status["state"] = "Running"
        status["stable"] = False
        pending = True

    if rollback:
        clear_condition(status, "Migration")
        status.pop("migration", None)
    if start_migration:
        set_condition(status, "Migration", "True", "")
        status["migration"] = {
            "sourceRuntime": old_runtime,
            "stage": STAGES[new_spec["migration"]["strategy"]][0],
            "targetRuntime": new_runtime,
        }
    sync_region_conditions(new_spec, status)
    status["stable"] = status["stable"] and compute_stable(status)

    warnings = []
    if patch.get("runtime") is not None and not active:
        warnings = runtime_warnings(new_spec.get("runtime"))
    if patch.get("regions") is not None:
        warnings += region_warnings(new_spec)

    updated = {"metadata": resource["metadata"], "spec": new_spec, "status": status}
    if pending:
        updated["_pending"] = True
    state[name] = updated
    save_state(state)
    out = render(updated)
    old_ref = old_spec.get("configBundleRef")
    new_ref = new_spec.get("configBundleRef")
    if old_ref != new_ref:
        out["status"]["configRefresh"] = {
            "currentRef": new_ref,
            "pending": True,
            "previousRef": old_ref,
        }
    if warnings:
        out["warnings"] = sorted(warnings, key=lambda w: (w["field"], w["message"]))
    return emit(out)


def not_found(name):
    return fail([err("metadata.name", "not_found", f"mesh '{name}' not found")])


def cmd_shell(args):
    if not args:
        return fail([err("metadata.name", "required", "mesh name is required")])
    name = args[0]
    state = load_state()
    if name not in state:
        return not_found(name)
    details = connection_details(name, state[name]["spec"])
    if details is None:
        return fail(
            [err("spec.exposure", "invalid", f"mesh '{name}' has no exposure configured")]
        )
    return emit(details)


def cmd_list(_args):
    state = load_state()
    changed = False
    for resource in state.values():
        changed = settle(resource) or changed
    if changed:
        save_state(state)
    items = [
        {"name": name, "status": render(state[name]).get("status", {"state": "Running"})}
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
    if settle(state[name]):
        save_state(state)
    return emit(render(state[name]))


def cmd_migrate(args):
    if not args:
        return fail([err("metadata.name", "required", "mesh name is required")])
    name = args[0]
    state = load_state()
    if name not in state:
        return not_found(name)
    resource = state[name]
    changed = settle(resource)
    status = resource["status"]
    migration = status.get("migration")
    if not migration:
        if changed:
            save_state(state)
        return fail([
            err("status.migration", "invalid", f"no active migration for mesh '{name}'")
        ])
    strategy = resource["spec"].get("migration", {}).get("strategy", "FullStop")
    stages = STAGES.get(strategy, ["Migrate"])
    stage = migration.get("stage")
    index = stages.index(stage) if stage in stages else len(stages) - 1
    if index + 1 < len(stages):
        migration["stage"] = stages[index + 1]
    else:
        clear_condition(status, "Migration")
        status.pop("migration", None)
    if not resource.get("_pending"):
        status["stable"] = compute_stable(status)
    save_state(state)
    return emit(render(resource))


def cmd_delete(args):
    if not args:
        return fail([err("metadata.name", "required", "mesh name is required")])
    name = args[0]
    state = load_state()
    if name not in state:
        return not_found(name)
    dependents = sorted(
        vname
        for vname, v in load_state("vault").items()
        if isinstance(v, dict) and v.get("spec", {}).get("meshRef") == name
    )
    if dependents:
        return fail(
            [
                err(
                    "metadata.name",
                    "conflict",
                    f"mesh '{name}' cannot be deleted: referenced by vaults "
                    + ", ".join(f"'{d}'" for d in dependents),
                )
            ]
        )
    del state[name]
    save_state(state)
    return emit({"message": f"mesh '{name}' deleted", "metadata": {"name": name}})


# --------------------------------------------------------------------------
# Vault resources
# --------------------------------------------------------------------------

VAULT_POLICIES = ("retain", "recreate")


def vault_not_found(name):
    return fail([err("metadata.name", "not_found", f"vault '{name}' not found")])


def validate_vault_name(doc, errors):
    metadata = doc.get("metadata")
    if metadata is not None and not isinstance(metadata, dict):
        errors.append(err("metadata", "invalid", "metadata must be an object"))
        return None
    raw = metadata.get("name") if metadata else None
    if raw is None or raw == "":
        errors.append(err("metadata.name", "required", "metadata.name is required"))
        return None
    if not isinstance(raw, str) or not NAME_RE.match(raw):
        errors.append(
            err(
                "metadata.name",
                "invalid",
                "metadata.name must match ^[a-z0-9][a-z0-9-]*[a-z0-9]$",
            )
        )
        return None
    return raw


def vault_spec_raw(doc, errors):
    spec = doc.get("spec")
    if spec is None:
        return {}
    if not isinstance(spec, dict):
        errors.append(err("spec", "invalid", "spec must be an object"))
        return {}
    return spec


def build_vault_spec(name, raw, meshes, errors):
    """Validate a complete vault spec (defaults applied). Returns spec dict."""
    spec = {}
    mesh_ref = raw.get("meshRef")
    if mesh_ref is None or mesh_ref == "":
        errors.append(err("spec.meshRef", "required", "spec.meshRef is required"))
    elif not isinstance(mesh_ref, str):
        errors.append(err("spec.meshRef", "invalid", "spec.meshRef must be a string"))
    elif mesh_ref not in meshes:
        errors.append(
            err("spec.meshRef", "invalid", f"referenced mesh '{mesh_ref}' does not exist")
        )
    else:
        spec["meshRef"] = mesh_ref

    vault_name = raw.get("vaultName")
    if vault_name is None:
        vault_name = name
    if not isinstance(vault_name, str) or vault_name == "":
        errors.append(
            err("spec.vaultName", "invalid", "spec.vaultName must be a non-empty string")
        )
    else:
        spec["vaultName"] = vault_name

    policy = raw.get("updatePolicy")
    if policy is None:
        policy = "retain"
    if policy not in VAULT_POLICIES:
        errors.append(
            err(
                "spec.updatePolicy",
                "invalid",
                'spec.updatePolicy must be "retain" or "recreate"',
            )
        )
    else:
        spec["updatePolicy"] = policy

    template = raw.get("template")
    template_ref = raw.get("templateRef")
    if template is not None and template_ref is not None:
        errors.append(
            err(
                "spec.template",
                "invalid",
                "spec.template and spec.templateRef are mutually exclusive",
            )
        )
    else:
        for key, value in (("template", template), ("templateRef", template_ref)):
            if value is None:
                continue
            if not isinstance(value, str):
                errors.append(err(f"spec.{key}", "invalid", f"spec.{key} must be a string"))
            else:
                spec[key] = value
    return spec


def vault_status(meshes, mesh_ref):
    parent = meshes.get(mesh_ref)
    stable = bool(parent and parent.get("status", {}).get("stable"))
    ready = "True" if stable else "False"
    message = "" if stable else f"mesh '{mesh_ref}' is not stable"
    return {
        "conditions": [{"message": message, "status": ready, "type": "Ready"}],
        "state": "Ready" if stable else "Pending",
    }


def load_meshes_settled():
    meshes = load_state()
    changed = False
    for resource in meshes.values():
        changed = settle(resource) or changed
    if changed:
        save_state(meshes)
    return meshes


def check_pair_duplicate(vaults, name, spec, errors):
    if "meshRef" not in spec or "vaultName" not in spec:
        return
    for other_name, other in vaults.items():
        if other_name == name:
            continue
        ospec = other.get("spec", {})
        if (
            ospec.get("meshRef") == spec["meshRef"]
            and ospec.get("vaultName") == spec["vaultName"]
        ):
            errors.append(
                err(
                    "spec.vaultName",
                    "duplicate",
                    f"vault '{spec['vaultName']}' already exists in mesh "
                    f"'{spec['meshRef']}' (used by vault '{other_name}')",
                )
            )
            return


def vault_cmd_create(args):
    doc, code = read_doc(args, "create")
    if doc is None:
        return code
    errors = []
    name = validate_vault_name(doc, errors)
    raw = vault_spec_raw(doc, errors)
    meshes = load_meshes_settled()
    vaults = load_state("vault")
    spec = build_vault_spec(name, raw, meshes, errors)
    if name is not None and name in vaults:
        errors.append(err("metadata.name", "duplicate", f"vault '{name}' already exists"))
    check_pair_duplicate(vaults, name, spec, errors)
    if errors:
        return fail(errors)
    resource = {
        "metadata": {"name": name},
        "spec": spec,
        "status": vault_status(meshes, spec["meshRef"]),
    }
    vaults[name] = resource
    save_state(vaults, "vault")
    return emit(resource)


def vault_cmd_update(args):
    doc, code = read_doc(args, "update")
    if doc is None:
        return code
    errors = []
    name = validate_vault_name(doc, errors)
    if name is None:
        return fail(errors)
    vaults = load_state("vault")
    if name not in vaults:
        return vault_not_found(name)
    stored = vaults[name]
    old_spec = stored["spec"]
    patch = vault_spec_raw(doc, errors)
    if errors:
        return fail(errors)

    for key in ("meshRef", "vaultName"):
        value = patch.get(key)
        if value is not None and value != old_spec.get(key):
            errors.append(
                err(f"spec.{key}", "immutable", f"field 'spec.{key}' is immutable after creation")
            )

    merged = {k: v for k, v in old_spec.items()}
    # Setting exactly one template source replaces the other one.
    new_template = patch.get("template")
    new_ref = patch.get("templateRef")
    if new_template is not None and new_ref is None:
        merged.pop("templateRef", None)
    if new_ref is not None and new_template is None:
        merged.pop("template", None)
    for key, value in patch.items():
        if value is None or key in ("meshRef", "vaultName"):
            continue
        merged[key] = value

    meshes = load_meshes_settled()
    spec = build_vault_spec(name, merged, meshes, errors)
    if errors:
        return fail(errors)
    resource = {
        "metadata": {"name": name},
        "spec": spec,
        "status": vault_status(meshes, spec["meshRef"]),
    }
    vaults[name] = resource
    save_state(vaults, "vault")
    return emit(resource)


def vault_cmd_list(_args):
    vaults = load_state("vault")
    items = [
        {"name": name, "status": vaults[name].get("status", {})}
        for name in sorted(vaults)
    ]
    return emit(items)


def vault_cmd_describe(args):
    if not args:
        return fail([err("metadata.name", "required", "vault name is required")])
    name = args[0]
    vaults = load_state("vault")
    if name not in vaults:
        return vault_not_found(name)
    return emit(vaults[name])


def vault_cmd_delete(args):
    if not args:
        return fail([err("metadata.name", "required", "vault name is required")])
    name = args[0]
    vaults = load_state("vault")
    if name not in vaults:
        return vault_not_found(name)
    del vaults[name]
    save_state(vaults, "vault")
    return emit({"message": f"vault '{name}' deleted", "metadata": {"name": name}})


VAULT_COMMANDS = {
    "create": vault_cmd_create,
    "list": vault_cmd_list,
    "describe": vault_cmd_describe,
    "delete": vault_cmd_delete,
    "update": vault_cmd_update,
}


COMMANDS = {
    "create": cmd_create,
    "list": cmd_list,
    "describe": cmd_describe,
    "delete": cmd_delete,
    "update": cmd_update,
    "migrate": cmd_migrate,
    "shell": cmd_shell,
}


# --------------------------------------------------------------------------
# One-shot resources: task, snapshot, recovery
# --------------------------------------------------------------------------

ONESHOT_KINDS = ("task", "snapshot", "recovery")
SCOPE_KEYS = ("stores", "blueprints", "tallies", "definitions", "procedures")


def oneshot_not_found(kind, name):
    return fail([err("metadata.name", "not_found", f"{kind} '{name}' not found")])


def _set(value):
    return value is not None and value != ""


def validate_mesh_ref(raw, meshes, errors):
    mesh_ref = raw.get("meshRef")
    if not _set(mesh_ref):
        errors.append(err("spec.meshRef", "invalid", "spec.meshRef is required"))
    elif not isinstance(mesh_ref, str):
        errors.append(err("spec.meshRef", "invalid", "spec.meshRef must be a string"))
    elif meshes is not None and mesh_ref not in meshes:
        errors.append(
            err("spec.meshRef", "invalid", f"referenced mesh '{mesh_ref}' does not exist")
        )
    else:
        return mesh_ref
    return None


def validate_scope(raw, errors):
    if not isinstance(raw, dict):
        errors.append(err("spec.scope", "invalid", "spec.scope must be an object"))
        return None
    scope = {}
    for key, value in raw.items():
        field = f"spec.scope.{key}"
        if key not in SCOPE_KEYS:
            errors.append(
                err(field, "invalid", f"{field} is not allowed; keys: {', '.join(SCOPE_KEYS)}")
            )
            continue
        if value is None:
            continue
        if not isinstance(value, list) or not all(_is_nonempty_str(v) for v in value):
            errors.append(err(field, "invalid", f"{field} must be an array of non-empty strings"))
            continue
        scope[key] = value
    return scope


def validate_oneshot_resources(raw, errors):
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        errors.append(err("spec.resources", "invalid", "spec.resources must be an object"))
        return None
    resources = {}
    if raw.get("memory") is not None:
        memory = validate_resource(
            "memory", raw["memory"], parse_memory,
            "a non-negative integer optionally suffixed with Ki, Mi, Gi or Ti", errors,
        )
        if memory is not None:
            resources["memory"] = memory
    else:
        resources["memory"] = {"limit": DEFAULT_MEMORY, "request": DEFAULT_MEMORY}
    if raw.get("cpu") is not None:
        cpu = validate_resource(
            "cpu", raw["cpu"], parse_cpu,
            "a non-negative integer optionally suffixed with m", errors,
        )
        if cpu is not None:
            resources["cpu"] = cpu
    return resources


def validate_storage(raw, errors):
    if not isinstance(raw, dict):
        errors.append(err("spec.storage", "invalid", "spec.storage must be an object"))
        return None
    storage = {}
    size = raw.get("size")
    if size is not None:
        text, value = parse_memory(size)
        if value is None:
            errors.append(
                err("spec.storage.size", "invalid",
                    "spec.storage.size must be a non-negative integer "
                    "optionally suffixed with Ki, Mi, Gi or Ti")
            )
        else:
            storage["size"] = text
    class_name = raw.get("className")
    if class_name is not None:
        if not _is_nonempty_str(class_name):
            errors.append(
                err("spec.storage.className", "invalid",
                    "spec.storage.className must be a non-empty string")
            )
        else:
            storage["className"] = class_name
    return storage


def build_oneshot_spec(kind, raw, ctx, errors):
    """Validate and normalize a one-shot spec.

    ``ctx`` holds ``meshes`` and ``snapshots`` for reference checks, or is
    None to skip reference checks (used to normalize update documents).
    """
    meshes = ctx["meshes"] if ctx else None
    spec = {}
    mesh_ref = validate_mesh_ref(raw, meshes, errors)
    if mesh_ref is not None:
        spec["meshRef"] = mesh_ref

    if kind == "task":
        inline = raw.get("inline")
        bundle = raw.get("bundleRef")
        if _set(inline) == _set(bundle):
            errors.append(
                err("spec", "invalid",
                    "exactly one of 'spec.inline' or 'spec.bundleRef' must be set")
            )
        else:
            key, value = ("inline", inline) if _set(inline) else ("bundleRef", bundle)
            if not isinstance(value, str):
                errors.append(err(f"spec.{key}", "invalid", f"spec.{key} must be a string"))
            else:
                spec[key] = value
        return spec

    if kind == "recovery":
        snap_ref = raw.get("snapshotRef")
        if not _set(snap_ref):
            errors.append(err("spec.snapshotRef", "invalid", "spec.snapshotRef is required"))
        elif not isinstance(snap_ref, str):
            errors.append(err("spec.snapshotRef", "invalid", "spec.snapshotRef must be a string"))
        elif ctx is not None and snap_ref not in ctx["snapshots"]:
            errors.append(
                err("spec.snapshotRef", "invalid",
                    f"referenced snapshot '{snap_ref}' does not exist")
            )
        else:
            if ctx is not None and mesh_ref is not None:
                owner = ctx["snapshots"][snap_ref].get("spec", {}).get("meshRef")
                if owner != mesh_ref:
                    errors.append(
                        err("spec.snapshotRef", "invalid",
                            f"snapshot '{snap_ref}' belongs to mesh '{owner}', "
                            f"not '{mesh_ref}'")
                    )
            spec["snapshotRef"] = snap_ref

    if kind == "snapshot" and raw.get("storage") is not None:
        storage = validate_storage(raw["storage"], errors)
        if storage is not None:
            spec["storage"] = storage

    if raw.get("scope") is not None:
        scope = validate_scope(raw["scope"], errors)
        if scope is not None:
            spec["scope"] = scope

    resources = validate_oneshot_resources(raw.get("resources"), errors)
    if resources is not None:
        spec["resources"] = resources
    return spec


def oneshot_doc(args, verb):
    doc, code = read_doc(args, verb)
    if doc is None:
        return None, None, None, code
    errors = []
    name = validate_vault_name(doc, errors)
    raw = vault_spec_raw(doc, errors)
    return name, raw, errors, None


def make_oneshot(kind):
    def not_found(name):
        return oneshot_not_found(kind, name)

    def cmd_create(args):
        name, raw, errors, code = oneshot_doc(args, "create")
        if code is not None:
            return code
        store = load_state(kind)
        ctx = {
            "meshes": load_state("mesh"),
            "snapshots": load_state("snapshot") if kind == "recovery" else {},
        }
        spec = build_oneshot_spec(kind, raw, ctx, errors)
        if name is not None and name in store:
            errors.append(err("metadata.name", "duplicate", f"{kind} '{name}' already exists"))
        if errors:
            return fail(errors)
        resource = {
            "metadata": {"name": name},
            "spec": spec,
            "status": {"state": "Initializing"},
        }
        store[name] = resource
        save_state(store, kind)
        return emit(resource)

    def cmd_update(args):
        name, raw, errors, code = oneshot_doc(args, "update")
        if code is not None:
            return code
        if name is None:
            return fail(errors)
        store = load_state(kind)
        if name not in store:
            return not_found(name)
        if errors:
            return fail(errors)
        stored = store[name]
        old_spec = stored["spec"]
        merged = deep_merge(old_spec, raw)
        normalized = build_oneshot_spec(kind, merged, None, errors)
        keys = sorted(set(old_spec) | set(normalized) | set(k for k, v in raw.items() if v is not None))
        for key in keys:
            if old_spec.get(key) != normalized.get(key):
                field = f"spec.{key}"
                errors.append(
                    err(field, "immutable", f"field '{field}' is immutable after creation")
                )
        if errors:
            return fail(errors)
        return emit(stored)

    def cmd_list(_args):
        store = load_state(kind)
        return emit([store[n] for n in sorted(store)])

    def cmd_describe(args):
        if not args:
            return fail([err("metadata.name", "required", f"{kind} name is required")])
        store = load_state(kind)
        if args[0] not in store:
            return not_found(args[0])
        return emit(store[args[0]])

    def cmd_delete(args):
        if not args:
            return fail([err("metadata.name", "required", f"{kind} name is required")])
        name = args[0]
        store = load_state(kind)
        if name not in store:
            return not_found(name)
        if kind == "snapshot":
            dependents = sorted(
                rname
                for rname, r in load_state("recovery").items()
                if isinstance(r, dict) and r.get("spec", {}).get("snapshotRef") == name
            )
            if dependents:
                return fail([
                    err("metadata.name", "conflict",
                        f"snapshot '{name}' cannot be deleted: referenced by recoveries "
                        + ", ".join(f"'{d}'" for d in dependents))
                ])
        del store[name]
        save_state(store, kind)
        return emit({"message": f"{kind} '{name}' deleted", "metadata": {"name": name}})

    def cmd_run(args):
        if not args:
            return fail([err("metadata.name", "required", f"{kind} name is required")])
        name = args[0]
        store = load_state(kind)
        if name not in store:
            return not_found(name)
        resource = store[name]
        current = resource.get("status", {}).get("state")
        if current != "Initializing":
            return fail([
                err("status.state", "invalid",
                    f"resource is in state '{current}', expected 'Initializing'")
            ])
        resource["status"] = {"state": "Running"}
        resource["status"] = execute_oneshot(kind, resource)
        store[name] = resource
        save_state(store, kind)
        return emit(resource)

    return {
        "create": cmd_create,
        "list": cmd_list,
        "describe": cmd_describe,
        "delete": cmd_delete,
        "update": cmd_update,
        "run": cmd_run,
    }


def execute_oneshot(kind, resource):
    """Run a resource from "Running" to its terminal status."""
    spec = resource["spec"]
    name = resource["metadata"]["name"]
    if kind == "task":
        inline = spec.get("inline")
        if inline is not None:
            for index, line in enumerate(inline.splitlines(), start=1):
                if line.startswith("FAIL:"):
                    reason = line[len("FAIL:"):].strip()
                    return {
                        "state": "Failed",
                        "detail": f"command {index} failed: {reason}",
                    }
        return {"state": "Succeeded"}

    # Raw mesh state: a pending transition means the mesh is not yet stable.
    mesh_ref = spec["meshRef"]
    parent = load_state("mesh").get(mesh_ref)
    if parent is None:
        return {"state": "Failed", "detail": f"mesh '{mesh_ref}' does not exist"}
    stable = parent.get("status", {}).get("stable") is True and not parent.get("_pending")
    if not stable:
        return {"state": "Unknown", "detail": f"mesh '{mesh_ref}' is not stable"}
    if kind == "snapshot":
        return {"state": "Succeeded", "storageRef": f"snapshot://{mesh_ref}/{name}"}
    return {"state": "Succeeded"}


ONESHOT_COMMANDS = {kind: make_oneshot(kind) for kind in ONESHOT_KINDS}


def main(argv):
    table = {"mesh": COMMANDS, "vault": VAULT_COMMANDS, **ONESHOT_COMMANDS}
    if len(argv) < 2 or argv[0] not in table or argv[1] not in table[argv[0]]:
        return fail(
            [
                err(
                    "",
                    "invalid",
                    "usage: meshctl.py <mesh|vault|task|snapshot|recovery> "
                    "<create -f PATH|list|describe NAME|delete NAME|update -f PATH|run NAME|migrate NAME|shell NAME>",
                )
            ]
        )
    return table[argv[0]][argv[1]](argv[2:])


if __name__ == "__main__":
    try:
        code = main(sys.argv[1:])
    except Exception as exc:  # never write to stderr
        code = emit({"errors": [err("", "invalid", f"internal error: {exc}")]}, 1)
    sys.exit(code)
