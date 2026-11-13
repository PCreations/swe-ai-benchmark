#!/usr/bin/env python3
"""meshctl: manage mesh resources from YAML specs, printing JSON to stdout."""

import json
import os
import re
import sys

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*[a-z0-9]$")
RUNTIME_RE = re.compile(r"^(0|[0-9]+)\.([0-9]+)\.([0-9]+)$")
MEMORY_RE = re.compile(r"^([0-9]+)(Ki|Mi|Gi|Ti)?$")
CPU_RE = re.compile(r"^([0-9]+)(m)?$")
MEMORY_UNITS = {None: 1, "Ki": 1024, "Mi": 1024 ** 2, "Gi": 1024 ** 3, "Ti": 1024 ** 4}
DEFAULT_MEMORY = {"limit": "1Gi", "request": "1Gi"}

RUNTIME_CATALOG = {
    "3.0.0": "deprecated",
    "3.1.0": "skipped",
    "3.1.1": "supported",
    "3.1.2": "supported",
    "3.2.0": "supported",
    "4.0.0": "supported",
    "4.0.1": "supported",
    "4.0.2": "supported",
    "4.1.0": "supported",
    "4.1.1": "supported",
    "4.2.0": "supported",
    "5.0.0": "supported",
    "5.0.1": "supported",
    "5.1.0": "supported",
}
STRATEGIES = ("FullStop", "LiveMigration", "RollingPatch")
STRATEGY_STAGES = {
    "FullStop": ["Migrate"],
    "RollingPatch": ["Migrate"],
    "LiveMigration": ["Prepare", "Migrate", "Finalize"],
}
LIVE_REGIONS_MSG = "LiveMigration strategy is not supported with multi-region topology"


def version_tuple(v):
    return tuple(int(x) for x in v.split("."))


def in_catalog(v):
    return isinstance(v, str) and RUNTIME_CATALOG.get(v) in ("supported", "deprecated")


# --------------------------------------------------------------------------
# Output helpers
# --------------------------------------------------------------------------

def emit(obj):
    sys.stdout.write(json.dumps(obj, indent=2) + "\n")
    sys.stdout.flush()


def err(field, message, etype):
    return {"field": field, "message": message, "type": etype}


def fail(errors, code=1):
    errors = sorted(errors, key=lambda e: (str(e.get("field", "")), str(e.get("type", ""))))
    emit({"errors": errors})
    return code


# --------------------------------------------------------------------------
# Storage
# --------------------------------------------------------------------------

def state_path():
    base = os.environ.get("MESHCTL_STATE_DIR")
    if not base:
        base = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, ".meshctl_state.json")


def load_state():
    path = state_path()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and isinstance(data.get("meshes"), dict):
            for key in ("vaults", "tasks", "snapshots", "recoveries"):
                if not isinstance(data.get(key), dict):
                    data[key] = {}
            return data
    except (OSError, ValueError):
        pass
    return {"meshes": {}, "vaults": {}, "tasks": {}, "snapshots": {}, "recoveries": {}}


def save_state(state):
    path = state_path()
    tmp = path + ".tmp.%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, sort_keys=True)
    os.replace(tmp, path)


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def is_blank(v):
    return v is None or (isinstance(v, str) and v.strip() == "")


def parse_memory(v):
    """Return bytes or None if invalid."""
    if is_int(v):
        return v if v >= 0 else None
    if not isinstance(v, str):
        return None
    m = MEMORY_RE.match(v)
    if not m:
        return None
    return int(m.group(1)) * MEMORY_UNITS[m.group(2)]


def parse_cpu(v):
    """Return millicores or None if invalid."""
    if is_int(v):
        return v * 1000 if v >= 0 else None
    if not isinstance(v, str):
        return None
    m = CPU_RE.match(v)
    if not m:
        return None
    n = int(m.group(1))
    return n if m.group(2) else n * 1000


def find_forbidden(node, path, errors):
    if isinstance(node, dict):
        for key, value in node.items():
            sub = "%s.%s" % (path, key)
            if key == "autoScaling":
                errors.append(err(sub, "field 'autoScaling' is forbidden", "forbidden"))
            find_forbidden(value, sub, errors)
    elif isinstance(node, list):
        for i, item in enumerate(node):
            find_forbidden(item, "%s[%d]" % (path, i), errors)


def validate_quantity(obj, base, parser, kind, errors):
    """Validate a {limit, request} resource object; return normalized dict or None."""
    if not isinstance(obj, dict):
        errors.append(err(base, "%s must be an object with 'limit' and 'request'" % kind, "invalid"))
        return None
    limit = obj.get("limit")
    request = obj.get("request")
    limit_val = None
    ok = True
    if is_blank(limit):
        errors.append(err(base + ".limit", "%s limit is required" % kind, "required"))
        ok = False
    else:
        limit_val = parser(limit)
        if limit_val is None:
            errors.append(err(base + ".limit", "invalid %s quantity: %r" % (kind, limit), "invalid"))
            ok = False
    if request is None:
        request = limit
        request_val = limit_val
    else:
        request_val = parser(request)
        if request_val is None:
            errors.append(err(base + ".request", "invalid %s quantity: %r" % (kind, request), "invalid"))
            ok = False
    if ok and request_val is not None and limit_val is not None and request_val > limit_val:
        errors.append(err(base + ".request",
                          "%s request (%s) must not exceed limit (%s)" % (kind, request, limit),
                          "invalid"))
        ok = False
    if not ok:
        return None
    return {"limit": str(limit), "request": str(request)}


def validate(doc, allow_zero=False, check_forbidden=True, warnings=None):
    """Return (resource, errors)."""
    errors = []
    if warnings is None:
        warnings = []

    metadata = doc.get("metadata")
    name = None
    if not isinstance(metadata, dict):
        if metadata is None:
            errors.append(err("metadata.name", "metadata.name is required", "required"))
        else:
            errors.append(err("metadata.name", "metadata must be a mapping containing 'name'", "required"))
    else:
        raw = metadata.get("name")
        if is_blank(raw):
            errors.append(err("metadata.name", "metadata.name is required", "required"))
        elif not isinstance(raw, str) or not NAME_RE.match(raw):
            errors.append(err("metadata.name",
                              "metadata.name must match ^[a-z0-9][a-z0-9-]*[a-z0-9]$",
                              "invalid"))
        else:
            name = raw

    spec_in = doc.get("spec")
    if spec_in is None:
        spec_in = {}
    spec = {}
    if not isinstance(spec_in, dict):
        errors.append(err("spec", "spec must be a mapping", "invalid"))
        spec_in = {}

    if check_forbidden:
        find_forbidden(spec_in, "spec", errors)

    # instances
    instances = spec_in.get("instances", None)
    if instances is None:
        spec["instances"] = 1
    elif not is_int(instances) or instances < (0 if allow_zero else 1):
        if allow_zero:
            errors.append(err("spec.instances",
                              "spec.instances must be a non-negative integer, got %r" % (instances,),
                              "invalid"))
        else:
            errors.append(err("spec.instances", "spec.instances must be a positive integer", "invalid"))
    else:
        spec["instances"] = instances

    # runtime
    runtime = spec_in.get("runtime", None)
    if runtime is not None:
        if not isinstance(runtime, str) or not RUNTIME_RE.match(runtime):
            errors.append(err("spec.runtime",
                              "spec.runtime must be a semantic version major.minor.patch",
                              "invalid"))
        elif runtime not in RUNTIME_CATALOG:
            errors.append(err("spec.runtime",
                              "runtime version '%s' is not in the runtime catalog" % runtime,
                              "invalid"))
        elif RUNTIME_CATALOG[runtime] == "skipped":
            errors.append(err("spec.runtime",
                              "runtime version '%s' is skipped and cannot be targeted" % runtime,
                              "invalid"))
        else:
            spec["runtime"] = runtime
            if RUNTIME_CATALOG[runtime] == "deprecated":
                warnings.append({"field": "spec.runtime",
                                 "message": "runtime version '%s' is deprecated" % runtime})

    # resources
    resources_in = spec_in.get("resources", None)
    if resources_in is None:
        resources_in = {}
    resources = {}
    if not isinstance(resources_in, dict):
        errors.append(err("spec.resources", "spec.resources must be a mapping", "invalid"))
        resources_in = {}

    memory_in = resources_in.get("memory", None)
    if memory_in is None:
        resources["memory"] = dict(DEFAULT_MEMORY)
    else:
        mem = validate_quantity(memory_in, "spec.resources.memory", parse_memory, "memory", errors)
        if mem is not None:
            resources["memory"] = mem

    cpu_in = resources_in.get("cpu", None)
    if cpu_in is not None:
        cpu = validate_quantity(cpu_in, "spec.resources.cpu", parse_cpu, "cpu", errors)
        if cpu is not None:
            resources["cpu"] = cpu
    spec["resources"] = resources

    # access
    spec["access"] = validate_access(spec_in.get("access", None), errors)

    # migration
    migration_in = spec_in.get("migration", None)
    if migration_in is None:
        migration_in = {}
    strategy = "FullStop"
    if not isinstance(migration_in, dict):
        errors.append(err("spec.migration", "spec.migration must be a mapping", "invalid"))
    else:
        val = migration_in.get("strategy", None)
        if val is not None:
            if val not in STRATEGIES:
                errors.append(err("spec.migration.strategy",
                                  "spec.migration.strategy must be one of %s, got %r"
                                  % (", ".join(STRATEGIES), val), "invalid"))
            else:
                strategy = val
    spec["migration"] = {"strategy": strategy}

    regions = spec_in.get("regions", None)
    if regions is not None:
        reg = validate_regions(regions, errors, warnings)
        if reg is not None:
            spec["regions"] = reg
        if strategy == "LiveMigration":
            errors.append(err("spec.migration.strategy", LIVE_REGIONS_MSG, "invalid"))

    spec["placement"] = validate_placement(spec_in.get("placement", None), errors)

    if "configBundleRef" in spec_in and spec_in["configBundleRef"] is not None:
        ref = spec_in["configBundleRef"]
        if not isinstance(ref, str):
            errors.append(err("spec.configBundleRef", "spec.configBundleRef must be a string",
                              "invalid"))
        else:
            spec["configBundleRef"] = ref

    if spec_in.get("extensions", None) is not None:
        exts = validate_extensions(spec_in["extensions"], errors)
        if exts is not None:
            spec["extensions"] = exts

    validate_network(spec_in.get("network", None), spec, errors)

    exposure = validate_exposure(spec_in.get("exposure", None), errors)
    if exposure is not None:
        spec["exposure"] = exposure

    mgmt_in = _mapping(spec_in.get("management", None), "spec.management", errors)
    spec["management"] = {
        "enabled": _bool(mgmt_in, "enabled", "spec.management.enabled", False, errors)}

    meta_out = {"name": name}
    if isinstance(metadata, dict) and metadata.get("tags", None) is not None:
        tags = metadata["tags"]
        if not isinstance(tags, dict) or not all(
                isinstance(v, (str, bool, int, float)) for v in tags.values()):
            errors.append(err("metadata.tags", "metadata.tags must be a mapping of string to string",
                              "invalid"))
        else:
            meta_out["tags"] = {str(k): _tag_str(v) for k, v in tags.items()}

    resource = {
        "metadata": meta_out,
        "spec": spec,
        "status": {"state": "Running"},
    }
    return resource, errors


def _tag_str(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


EXPOSE_TYPES = ("Internal", "DirectPort", "Balancer", "Gateway")
REGION_PROTOCOLS = ("TLSv1.2", "TLSv1.3")
KEY_STORES = ("transportKeyStore", "relayKeyStore", "trustStore")
KEY_STORE_FIELDS = ("secretRef", "alias", "filename")
REMOTE_OPTIONAL = ("credentialRef", "namespace", "clusterRef")


def validate_regions(regions, errors, warnings):
    base = "spec.regions"
    if not isinstance(regions, dict):
        errors.append(err(base, "%s must be a mapping" % base, "invalid"))
        return None
    out = {}
    lbase = base + ".local"
    local_in = regions.get("local", None)
    if local_in is None:
        errors.append(err(lbase, "%s is required" % lbase, "required"))
    elif not isinstance(local_in, dict):
        errors.append(err(lbase, "%s must be a mapping" % lbase, "invalid"))
    else:
        out["local"] = validate_local_region(local_in, lbase, errors, warnings)

    rbase = base + ".remotes"
    remotes_in = regions.get("remotes", None)
    if remotes_in is not None:
        if not isinstance(remotes_in, list):
            errors.append(err(rbase, "%s must be an array" % rbase, "invalid"))
        else:
            remotes = []
            seen = set()
            for i, r in enumerate(remotes_in):
                rf = "%s[%d]" % (rbase, i)
                if not isinstance(r, dict):
                    errors.append(err(rf, "%s must be an object" % rf, "invalid"))
                    continue
                entry = {}
                for key in ("name", "url"):
                    val = r.get(key, None)
                    if is_blank(val):
                        errors.append(err("%s.%s" % (rf, key), "%s.%s is required" % (rf, key),
                                          "required"))
                    elif not isinstance(val, str):
                        errors.append(err("%s.%s" % (rf, key), "%s.%s must be a string" % (rf, key),
                                          "invalid"))
                    else:
                        entry[key] = val
                rname = entry.get("name")
                if rname is not None:
                    if rname in seen:
                        errors.append(err(rf + ".name", "duplicate remote name %r" % rname,
                                          "duplicate"))
                    seen.add(rname)
                for key in REMOTE_OPTIONAL:
                    val = r.get(key, None)
                    if val is None:
                        continue
                    if not isinstance(val, str):
                        errors.append(err("%s.%s" % (rf, key), "%s.%s must be a string" % (rf, key),
                                          "invalid"))
                    else:
                        entry[key] = val
                remotes.append(entry)
            out["remotes"] = remotes
    return out


def validate_local_region(local_in, lbase, errors, warnings):
    local = {}
    lname = local_in.get("name", None)
    if is_blank(lname):
        errors.append(err(lbase + ".name", "%s.name is required" % lbase, "required"))
    elif not isinstance(lname, str):
        errors.append(err(lbase + ".name", "%s.name must be a string" % lbase, "invalid"))
    else:
        local["name"] = lname

    expose_in = local_in.get("expose", None)
    tfield = lbase + ".expose.type"
    etype = None
    if expose_in is not None and not isinstance(expose_in, dict):
        errors.append(err(lbase + ".expose", "%s.expose must be a mapping" % lbase, "invalid"))
    else:
        raw = (expose_in or {}).get("type", None)
        if is_blank(raw):
            errors.append(err(tfield, "%s is required" % tfield, "required"))
        elif raw not in EXPOSE_TYPES:
            errors.append(err(tfield, "%s must be one of %s, got %r"
                              % (tfield, ", ".join(EXPOSE_TYPES), raw), "invalid"))
        else:
            etype = raw
            local["expose"] = {"type": etype}

    mfield = lbase + ".maxRelayNodes"
    if "maxRelayNodes" in local_in:
        mrn = local_in["maxRelayNodes"]
        if not is_int(mrn) or mrn <= 0:
            errors.append(err(mfield, "%s must be an integer greater than 0, got %r" % (mfield, mrn),
                              "invalid"))
        else:
            local["maxRelayNodes"] = mrn

    efield = lbase + ".encryption"
    enc_in = local_in.get("encryption", None)
    if "encryption" in local_in and not isinstance(enc_in, dict):
        errors.append(err(efield, "%s must be a mapping" % efield, "invalid"))
    elif isinstance(enc_in, dict):
        enc = {}
        proto = enc_in.get("protocol", None)
        if proto is None:
            enc["protocol"] = "TLSv1.3"
        elif proto not in REGION_PROTOCOLS:
            errors.append(err(efield + ".protocol", "%s.protocol must be one of %s, got %r"
                              % (efield, ", ".join(REGION_PROTOCOLS), proto), "invalid"))
        else:
            enc["protocol"] = proto
        for store in KEY_STORES:
            sfield = "%s.%s" % (efield, store)
            s_in = enc_in.get(store, None)
            if s_in is None:
                continue
            if not isinstance(s_in, dict):
                errors.append(err(sfield, "%s must be a mapping" % sfield, "invalid"))
                continue
            s_out = {}
            for key in KEY_STORE_FIELDS:
                val = s_in.get(key, None)
                f = "%s.%s" % (sfield, key)
                if is_blank(val):
                    errors.append(err(f, "%s is required" % f, "required"))
                elif not isinstance(val, str):
                    errors.append(err(f, "%s must be a string" % f, "invalid"))
                else:
                    s_out[key] = val
            enc[store] = s_out
        if etype == "Gateway" and enc_in.get("transportKeyStore", None) is None:
            errors.append(err(efield + ".transportKeyStore",
                              "%s.transportKeyStore is required when expose type is 'Gateway'"
                              % efield, "required"))
        if enc_in.get("trustStore", None) is None:
            warnings.append({"field": efield + ".trustStore",
                             "message": "%s.trustStore is not set; remote region certificates "
                                        "will not be verified" % efield})
        local["encryption"] = enc
    if etype == "Gateway" and enc_in is None and "encryption" not in local_in:
        errors.append(err(efield + ".transportKeyStore",
                          "%s.transportKeyStore is required when expose type is 'Gateway'"
                          % efield, "required"))

    local["discovery"] = validate_discovery(local_in, lbase + ".discovery", errors)
    return local


def validate_discovery(local_in, dbase, errors):
    disc = {"type": "relay", "heartbeat": {"enabled": True, "interval": 10000, "timeout": 30000}}
    if "discovery" not in local_in or local_in["discovery"] is None:
        return disc
    d_in = local_in["discovery"]
    if not isinstance(d_in, dict):
        errors.append(err(dbase, "%s must be a mapping" % dbase, "invalid"))
        return disc
    dtype = d_in.get("type", None)
    if dtype is not None and dtype != "relay":
        errors.append(err(dbase + ".type", "%s.type must be 'relay', got %r" % (dbase, dtype),
                          "invalid"))
    hfield = dbase + ".heartbeat"
    hb_in = d_in.get("heartbeat", None)
    if hb_in is None:
        return disc
    if not isinstance(hb_in, dict):
        errors.append(err(hfield, "%s must be a mapping" % hfield, "invalid"))
        return disc
    hb = disc["heartbeat"]
    hb["enabled"] = _bool(hb_in, "enabled", hfield + ".enabled", True, errors)
    ok = True
    for key in ("interval", "timeout"):
        val = hb_in.get(key, None)
        if val is None:
            continue
        if not is_int(val) or val <= 0:
            errors.append(err("%s.%s" % (hfield, key),
                              "%s.%s must be a positive integer, got %r" % (hfield, key, val),
                              "invalid"))
            ok = False
        else:
            hb[key] = val
    if ok and hb["interval"] >= hb["timeout"]:
        errors.append(err(hfield, "%s.interval (%d) must be less than %s.timeout (%d)"
                          % (hfield, hb["interval"], hfield, hb["timeout"]), "invalid"))
    return disc


PLACEMENT_TYPES = ("preferred", "required")
PLACEMENT_SCOPES = ("node", "zone")


def default_placement():
    return {"affinity": {"type": "preferred", "scope": "node"}}


def validate_placement(p_in, errors):
    out = default_placement()
    if p_in is None:
        return out
    if not isinstance(p_in, dict):
        errors.append(err("spec.placement", "spec.placement must be a mapping", "invalid"))
        return out
    a_in = p_in.get("affinity", None)
    if a_in is None:
        return out
    afield = "spec.placement.affinity"
    if not isinstance(a_in, dict):
        errors.append(err(afield, "%s must be a mapping" % afield, "invalid"))
        return out
    for key, allowed in (("type", PLACEMENT_TYPES), ("scope", PLACEMENT_SCOPES)):
        val = a_in.get(key, None)
        if val is None:
            continue
        if val not in allowed:
            errors.append(err("%s.%s" % (afield, key), "%s.%s must be one of %s, got %r"
                              % (afield, key, ", ".join(allowed), val), "invalid"))
        else:
            out["affinity"][key] = val
    return out


EXT_MSG = "exactly one of 'url' or 'artifact' must be set"


def validate_extensions(ext_in, errors):
    if not isinstance(ext_in, list):
        errors.append(err("spec.extensions", "spec.extensions must be an array", "invalid"))
        return None
    out = []
    for i, e in enumerate(ext_in):
        f = "spec.extensions[%d]" % i
        if not isinstance(e, dict):
            errors.append(err(f, "%s must be an object" % f, "invalid"))
            continue
        present = [k for k in ("url", "artifact") if e.get(k, None) is not None]
        if len(present) != 1:
            errors.append(err(f, EXT_MSG, "invalid"))
            continue
        key = present[0]
        if not isinstance(e[key], str):
            errors.append(err("%s.%s" % (f, key), "%s.%s must be a string" % (f, key), "invalid"))
            continue
        entry = {key: e[key]}
        integ = e.get("integrity", None)
        if integ is not None:
            if not isinstance(integ, str):
                errors.append(err(f + ".integrity", "%s.integrity must be a string" % f, "invalid"))
                continue
            entry["integrity"] = integ
        out.append(entry)
    return out


def telemetry_probe(metadata):
    tags = (metadata or {}).get("tags") or {}
    if not isinstance(tags, dict):
        tags = {}
    if str(tags.get("mesh.io/telemetry", "true")).strip().lower() == "false":
        return {"enabled": False}
    probe = {"enabled": True}
    labels = {}
    for cat in ("targetLabels", "probeTargetLabels", "instanceLabels"):
        raw = tags.get("mesh.io/" + cat, None)
        if raw is None:
            continue
        labels[cat] = [p.strip() for p in str(raw).split(",") if p.strip() != ""]
    if labels:
        probe["labels"] = labels
    return probe


REGION_CONDITIONS = ("DiscoveryRelayReady", "RegionViewFormed")


def sync_region_conditions(spec, status):
    conds = list(status.get("conditions", []))
    if spec.get("regions") is not None:
        for ctype in REGION_CONDITIONS:
            if not any(c.get("type") == ctype for c in conds):
                conds.append({"type": ctype, "status": "False", "message": ""})
    else:
        conds = [c for c in conds if c.get("type") not in REGION_CONDITIONS]
    status["conditions"] = sorted(conds, key=lambda c: c["type"])


DIGEST_ALGORITHMS = ("SHA-256", "SHA-384", "SHA-512")
ENCRYPTION_SOURCES = ("None", "Secret", "Service")
CLIENT_MODES = ("None", "Authenticate", "Validate")


def _mapping(value, field, errors):
    if value is None:
        return {}
    if not isinstance(value, dict):
        errors.append(err(field, "%s must be a mapping" % field, "invalid"))
        return {}
    return value


def _bool(obj, key, field, default, errors):
    val = obj.get(key, None)
    if val is None:
        return default
    if not isinstance(val, bool):
        errors.append(err(field, "%s must be a boolean" % field, "invalid"))
        return default
    return val


def validate_access(access_in, errors):
    base = "spec.access"
    access = {}
    access_in = _mapping(access_in, base, errors)

    # authentication
    auth_in = _mapping(access_in.get("authentication"), base + ".authentication", errors)
    enabled = _bool(auth_in, "enabled", base + ".authentication.enabled", True, errors)
    auth = {"enabled": enabled}
    digest = auth_in.get("digestAlgorithm", None)
    dfield = base + ".authentication.digestAlgorithm"
    if not enabled:
        if digest is not None:
            errors.append(err(dfield, "%s must be absent when authentication is disabled" % dfield,
                              "forbidden"))
    elif digest is None:
        auth["digestAlgorithm"] = "SHA-256"
    elif digest not in DIGEST_ALGORITHMS:
        errors.append(err(dfield, "%s must be one of %s, got %r"
                          % (dfield, ", ".join(DIGEST_ALGORITHMS), digest), "invalid"))
    else:
        auth["digestAlgorithm"] = digest
    access["authentication"] = auth

    cred = access_in.get("credentialRef", None)
    cfield = base + ".credentialRef"
    if cred is not None:
        if not enabled:
            errors.append(err(cfield, "%s must be absent when authentication is disabled" % cfield,
                              "forbidden"))
        elif not isinstance(cred, str):
            errors.append(err(cfield, "%s must be a string" % cfield, "invalid"))
        else:
            access["credentialRef"] = cred

    # encryption
    efield = base + ".encryption"
    enc_in = _mapping(access_in.get("encryption"), efield, errors)
    enc = {}
    source = enc_in.get("source", None)
    source_ok = True
    if source is None:
        source = "None"
    elif source not in ENCRYPTION_SOURCES:
        errors.append(err(efield + ".source", "%s.source must be one of %s, got %r"
                          % (efield, ", ".join(ENCRYPTION_SOURCES), source), "invalid"))
        source_ok = False
    enc["source"] = source
    needed = {"Secret": "certRef", "Service": "certServiceRef"}.get(source)
    for key in ("certRef", "certServiceRef"):
        val = enc_in.get(key, None)
        f = "%s.%s" % (efield, key)
        if source_ok and key != needed:
            if val is not None:
                errors.append(err(f, "%s is forbidden when source is %r" % (f, source), "forbidden"))
            continue
        if is_blank(val):
            if source_ok:
                errors.append(err(f, "%s is required when source is %r" % (f, source), "required"))
        elif not isinstance(val, str):
            errors.append(err(f, "%s must be a string" % f, "invalid"))
        else:
            enc[key] = val
    mode = enc_in.get("clientMode", None)
    mfield = efield + ".clientMode"
    if mode is None:
        mode = "None"
    elif mode not in CLIENT_MODES:
        errors.append(err(mfield, "%s must be one of %s, got %r"
                          % (mfield, ", ".join(CLIENT_MODES), mode), "invalid"))
    elif source == "None" and mode != "None":
        errors.append(err(mfield, "%s %r requires an encryption source other than 'None'"
                          % (mfield, mode), "invalid"))
    enc["clientMode"] = mode
    access["encryption"] = enc

    # permissions
    pfield = base + ".permissions"
    perm_in = _mapping(access_in.get("permissions"), pfield, errors)
    p_enabled = _bool(perm_in, "enabled", pfield + ".enabled", False, errors)
    perms = {"enabled": p_enabled}
    if p_enabled:
        rfield = pfield + ".roles"
        roles_in = perm_in.get("roles", None)
        if roles_in is None or roles_in == []:
            errors.append(err(rfield, "%s is required and must contain at least one role "
                              "when permissions are enabled" % rfield, "required"))
        elif not isinstance(roles_in, list):
            errors.append(err(rfield, "%s must be an array" % rfield, "invalid"))
        else:
            roles = []
            seen = set()
            dup = []
            for i, role in enumerate(roles_in):
                rf = "%s[%d]" % (rfield, i)
                if not isinstance(role, dict):
                    errors.append(err(rf, "%s must be an object" % rf, "invalid"))
                    continue
                rname = role.get("name", None)
                if is_blank(rname):
                    errors.append(err(rf + ".name", "%s.name is required" % rf, "required"))
                elif not isinstance(rname, str):
                    errors.append(err(rf + ".name", "%s.name must be a string" % rf, "invalid"))
                else:
                    if rname in seen and rname not in dup:
                        dup.append(rname)
                    seen.add(rname)
                rperms = role.get("permissions", None)
                if rperms is None or rperms == []:
                    errors.append(err(rf + ".permissions",
                                      "%s.permissions is required and must be non-empty" % rf,
                                      "required"))
                elif not isinstance(rperms, list) or not all(
                        isinstance(p, str) and p.strip() != "" for p in rperms):
                    errors.append(err(rf + ".permissions",
                                      "%s.permissions must be an array of non-empty strings" % rf,
                                      "invalid"))
                roles.append({"name": rname, "permissions": rperms})
            for d in dup:
                errors.append(err(rfield, "duplicate role name %r" % d, "duplicate"))
            perms["roles"] = roles
    access["permissions"] = perms
    return access


EXPOSURE_FIELDS = {
    "Gateway": ("hostname", "annotations"),
    "DirectPort": ("port", "directPort"),
    "Balancer": ("port",),
}
DEFAULT_EXPOSURE_PORT = 11222
GATEWAY_PORT = 443
MANAGEMENT_PORT = 9990


def _port(val, field, errors):
    if not is_int(val) or val < 1 or val > 65535:
        errors.append(err(field, "%s must be an integer between 1 and 65535, got %r" % (field, val),
                          "invalid"))
        return None
    return val


def validate_exposure(exp_in, errors):
    base = "spec.exposure"
    if exp_in is None:
        return None
    if not isinstance(exp_in, dict):
        errors.append(err(base, "%s must be a mapping" % base, "invalid"))
        return None
    etype = exp_in.get("type", None)
    tfield = base + ".type"
    if is_blank(etype):
        errors.append(err(tfield, "%s is required" % tfield, "required"))
        return None
    if etype not in EXPOSURE_FIELDS:
        errors.append(err(tfield, "%s must be one of %s, got %r"
                          % (tfield, ", ".join(EXPOSURE_FIELDS), etype), "invalid"))
        return None
    allowed = EXPOSURE_FIELDS[etype]
    out = {"type": etype}
    for key, val in exp_in.items():
        if key == "type" or val is None:
            continue
        f = "%s.%s" % (base, key)
        if key not in allowed:
            errors.append(err(f, "field '%s' is forbidden when %s is '%s'" % (f, tfield, etype),
                              "forbidden"))
            continue
        if key == "hostname":
            if not isinstance(val, str) or val.strip() == "":
                errors.append(err(f, "%s must be a non-empty string" % f, "invalid"))
            else:
                out[key] = val
        elif key == "annotations":
            if not isinstance(val, dict) or not all(
                    isinstance(k, str) and isinstance(v, str) for k, v in val.items()):
                errors.append(err(f, "%s must be a mapping of string to string" % f, "invalid"))
            else:
                out[key] = dict(val)
        else:
            p = _port(val, f, errors)
            if p is not None:
                out[key] = p
    if "port" in allowed and exp_in.get("port") is None:
        out["port"] = DEFAULT_EXPOSURE_PORT
    return out


def connection_details(name, spec):
    exp = spec.get("exposure")
    if not isinstance(exp, dict):
        return None
    etype = exp.get("type")
    if etype == "Gateway":
        host, port = exp.get("hostname") or "%s-gateway" % name, GATEWAY_PORT
    elif etype == "DirectPort":
        host, port = name, exp.get("directPort") or DEFAULT_EXPOSURE_PORT
    elif etype == "Balancer":
        host, port = "%s-external" % name, exp.get("port") or DEFAULT_EXPOSURE_PORT
    else:
        return None
    return {"host": host, "port": port, "protocol": "https"}


def default_replication(instances):
    base = instances if is_int(instances) and instances > 0 else 1
    return min(2, base)


def validate_network(net_in, spec, errors):
    if net_in is None:
        net_in = {}
    if not isinstance(net_in, dict):
        errors.append(err("spec.network", "spec.network must be a mapping", "invalid"))
        net_in = {}
    network = {}

    storage_in = net_in.get("storage", None)
    if storage_in is None:
        storage_in = {}
    storage = {"size": "1Gi", "ephemeral": False}
    if not isinstance(storage_in, dict):
        errors.append(err("spec.network.storage", "spec.network.storage must be a mapping", "invalid"))
        storage_in = {}
    size = storage_in.get("size", None)
    if size is not None:
        if parse_memory(size) is None:
            errors.append(err("spec.network.storage.size",
                              "invalid memory quantity for spec.network.storage.size: %r" % (size,),
                              "invalid"))
        else:
            storage["size"] = str(size)
    eph = storage_in.get("ephemeral", None)
    if eph is not None:
        if not isinstance(eph, bool):
            errors.append(err("spec.network.storage.ephemeral",
                              "spec.network.storage.ephemeral must be a boolean", "invalid"))
        else:
            storage["ephemeral"] = eph
    cls = storage_in.get("className", None)
    if cls is not None:
        if not isinstance(cls, str) or cls.strip() == "":
            errors.append(err("spec.network.storage.className",
                              "spec.network.storage.className must be a non-empty string", "invalid"))
        else:
            storage["className"] = cls
    network["storage"] = storage

    instances = spec.get("instances")
    rf = net_in.get("replicationFactor", None)
    if rf is None:
        network["replicationFactor"] = default_replication(instances)
    elif not is_int(rf):
        errors.append(err("spec.network.replicationFactor",
                          "spec.network.replicationFactor must be a positive integer, got %r" % (rf,),
                          "invalid"))
    elif rf < 1:
        errors.append(err("spec.network.replicationFactor",
                          "spec.network.replicationFactor is %d but must be at least 1" % rf,
                          "invalid"))
    elif is_int(instances) and instances > 0 and rf > instances:
        errors.append(err("spec.network.replicationFactor",
                          "spec.network.replicationFactor is %d but must not exceed spec.instances (%d)"
                          % (rf, instances), "invalid"))
    else:
        network["replicationFactor"] = rf
    spec["network"] = network


# --------------------------------------------------------------------------
# Status / lifecycle
# --------------------------------------------------------------------------

def cond(ctype, message=""):
    return {"type": ctype, "status": "True", "message": message}


def set_condition(status, ctype, message=""):
    conds = [c for c in status.get("conditions", []) if c.get("type") != ctype]
    conds.append(cond(ctype, message))
    status["conditions"] = sorted(conds, key=lambda c: c["type"])


def clear_condition(status, ctype):
    status["conditions"] = sorted([c for c in status.get("conditions", []) if c.get("type") != ctype],
                                  key=lambda c: c["type"])


def has_condition(status, ctype):
    return any(c.get("type") == ctype for c in status.get("conditions", []))


def cond_status(status, ctype):
    for c in status.get("conditions", []):
        if c.get("type") == ctype:
            return c.get("status")
    return None


def compute_stable(status):
    return (cond_status(status, "Healthy") == "True"
            and cond_status(status, "PrechecksPassed") == "True"
            and cond_status(status, "GracefulShutdown") in (None, "False")
            and cond_status(status, "Scaling") in (None, "False")
            and cond_status(status, "Migration") in (None, "False"))


def migration_active(status):
    return cond_status(status, "Migration") == "True" and isinstance(status.get("migration"), dict)


def initial_status(instances):
    return {
        "conditions": [cond("Healthy"), cond("PrechecksPassed")],
        "instances": {"ready": instances, "starting": 0, "stopped": 0},
        "stable": True,
        "state": "Running" if instances > 0 else "Stopped",
    }


def upgrade_record(res):
    """Fill in fields missing from records created by older versions."""
    spec = res.setdefault("spec", {})
    inst = spec.get("instances", 1)
    if not isinstance(spec.get("network"), dict):
        spec["network"] = {}
    net = spec["network"]
    st = net.setdefault("storage", {})
    st.setdefault("size", "1Gi")
    st.setdefault("ephemeral", False)
    net.setdefault("replicationFactor", default_replication(inst))
    spec["access"] = validate_access(spec.get("access"), [])
    if not isinstance(spec.get("management"), dict):
        spec["management"] = {"enabled": False}
    if not isinstance(spec.get("placement"), dict):
        spec["placement"] = default_placement()
    status = res.get("status") or {}
    if "conditions" not in status or "instances" not in status:
        status = initial_status(inst)
    res["status"] = status
    return res


def settle(res):
    """Resolve transient states. Return True if changed."""
    if not res.get("_transient"):
        return False
    status = res["status"]
    inst = res["spec"].get("instances", 0)
    clear_condition(status, "Scaling")
    if not has_condition(status, "GracefulShutdown"):
        status["instances"] = {"ready": inst, "starting": 0, "stopped": 0}
    status["stable"] = compute_stable(status)
    del res["_transient"]
    return True


def render(res):
    out = json.loads(json.dumps({k: v for k, v in res.items() if not k.startswith("_")}))
    spec = out.get("spec", {})
    name = (out.get("metadata") or {}).get("name")
    status = out.setdefault("status", {})
    status.pop("connectionDetails", None)
    status.pop("managementConnectionDetails", None)
    details = connection_details(name, spec)
    if details is not None:
        status["connectionDetails"] = details
    if (spec.get("management") or {}).get("enabled") is True:
        status["managementConnectionDetails"] = {
            "host": "%s-admin" % name, "port": MANAGEMENT_PORT, "protocol": "https"}
    status["telemetryProbe"] = telemetry_probe(out.get("metadata"))
    sync_region_conditions(spec, status)
    if "placement" not in spec:
        spec["placement"] = default_placement()
    out["status"] = dict(sorted(status.items()))
    storage = out.get("spec", {}).get("network", {}).get("storage")
    if isinstance(storage, dict) and storage.get("ephemeral"):
        out["spec"]["network"]["storage"] = {"ephemeral": True}
    return out


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------

def read_yaml(path):
    try:
        import yaml
    except ImportError:  # pragma: no cover
        return None, [err("", "PyYAML is not installed", "parse")]
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        return None, [err("", "cannot read file %s: %s" % (path, exc), "parse")]
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        return None, [err("", "cannot parse YAML: %s" % str(exc).replace("\n", " "), "parse")]
    except Exception as exc:  # defensive
        return None, [err("", "cannot parse YAML: %s" % exc, "parse")]
    if not isinstance(doc, dict):
        return None, [err("", "YAML document must be a mapping", "parse")]
    return doc, None


def get_path_arg(args):
    path = None
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-f", "--file", "--filename"):
            if i + 1 < len(args):
                path = args[i + 1]
            i += 2
            continue
        if a.startswith("--file=") or a.startswith("--filename="):
            path = a.split("=", 1)[1]
        elif a.startswith("-f") and len(a) > 2:
            path = a[2:]
        i += 1
    return path


def cmd_create(args):
    path = get_path_arg(args)
    if not path:
        return fail([err("", "missing required -f <path>", "parse")])

    doc, errors = read_yaml(path)
    if errors:
        return fail(errors)

    warnings = []
    resource, errors = validate(doc, warnings=warnings)
    state = load_state()
    name = resource["metadata"]["name"]
    if name is not None and name in state["meshes"]:
        errors.append(err("metadata.name", "mesh '%s' already exists" % name, "duplicate"))
    if errors:
        return fail(errors)

    resource["status"] = initial_status(resource["spec"]["instances"])
    sync_region_conditions(resource["spec"], resource["status"])
    state["meshes"][name] = resource
    save_state(state)
    emit(with_warnings(render(resource), warnings))
    return 0


def with_warnings(out, warnings):
    if warnings:
        uniq = []
        for w in warnings:
            if w not in uniq:
                uniq.append(w)
        out["warnings"] = sorted(uniq, key=lambda w: (w["field"], w["message"]))
    return out


def load_settled():
    state = load_state()
    changed = False
    for name, res in state["meshes"].items():
        upgrade_record(res)
        if settle(res):
            changed = True
    if changed:
        save_state(state)
    return state


def cmd_list(args):
    state = load_settled()
    out = []
    for name in sorted(state["meshes"].keys()):
        res = state["meshes"][name]
        out.append({"name": name, "status": render(res)["status"]})
    emit(out)
    return 0


def get_name_arg(args):
    for a in args:
        if not a.startswith("-"):
            return a
    return None


def cmd_describe(args):
    name = get_name_arg(args)
    if not name:
        return fail([err("metadata.name", "mesh name is required", "required")])
    state = load_settled()
    res = state["meshes"].get(name)
    if res is None:
        return fail([err("metadata.name", "mesh '%s' not found" % name, "not_found")])
    emit(render(res))
    return 0


def cmd_delete(args):
    name = get_name_arg(args)
    if not name:
        return fail([err("metadata.name", "mesh name is required", "required")])
    state = load_state()
    if name not in state["meshes"]:
        return fail([err("metadata.name", "mesh '%s' not found" % name, "not_found")])
    deps = sorted(vn for vn, v in state.get("vaults", {}).items()
                  if v.get("spec", {}).get("meshRef") == name)
    if deps:
        return fail([err("metadata.name",
                         "mesh '%s' cannot be deleted: referenced by vault(s) %s"
                         % (name, ", ".join("'%s'" % d for d in deps)),
                         "conflict")])
    del state["meshes"][name]
    save_state(state)
    emit({"message": "mesh '%s' deleted" % name, "metadata": {"name": name}})
    return 0


def strip_nulls(node):
    if isinstance(node, dict):
        return {k: strip_nulls(v) for k, v in node.items() if v is not None}
    return node


def deep_merge(base, patch):
    if not isinstance(base, dict) or not isinstance(patch, dict):
        return json.loads(json.dumps(patch))
    out = json.loads(json.dumps(base))
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = json.loads(json.dumps(v))
    return out


def cmd_update(args):
    path = get_path_arg(args)
    if not path:
        return fail([err("", "missing required -f <path>", "parse")])
    doc, errors = read_yaml(path)
    if errors:
        return fail(errors)

    errors = []
    metadata = doc.get("metadata")
    name = metadata.get("name") if isinstance(metadata, dict) else None
    if is_blank(name):
        return fail([err("metadata.name", "metadata.name is required", "required")])
    if not isinstance(name, str):
        return fail([err("metadata.name", "metadata.name must be a string", "invalid")])
    state = load_settled()
    stored = state["meshes"].get(name)
    if stored is None:
        return fail([err("metadata.name", "mesh '%s' not found" % name, "not_found")])

    spec_in = doc.get("spec")
    if spec_in is None:
        spec_in = {}
    if not isinstance(spec_in, dict):
        return fail([err("spec", "spec must be a mapping", "invalid")])
    find_forbidden(spec_in, "spec", errors)
    patch = strip_nulls(spec_in)
    clear_bundle = "configBundleRef" in spec_in and spec_in["configBundleRef"] is None
    reg_in = spec_in.get("regions")
    loc_in = reg_in.get("local") if isinstance(reg_in, dict) else None
    if isinstance(loc_in, dict) and "maxRelayNodes" in loc_in and loc_in["maxRelayNodes"] is None:
        errors.append(err("spec.regions.local.maxRelayNodes",
                          "spec.regions.local.maxRelayNodes must be an integer greater than 0, "
                          "got None", "invalid"))

    old_status = stored["status"]
    old_spec = stored["spec"]
    old_count = old_spec.get("instances", 0)
    stopped = has_condition(old_status, "GracefulShutdown")

    merged = deep_merge(old_spec, patch)
    if clear_bundle:
        merged.pop("configBundleRef", None)
    # Switching exposure type replaces the exposure block rather than merging it.
    p_exp = patch.get("exposure")
    o_exp = old_spec.get("exposure")
    if isinstance(p_exp, dict) and isinstance(o_exp, dict):
        if "type" in p_exp and p_exp.get("type") != o_exp.get("type"):
            merged["exposure"] = json.loads(json.dumps(p_exp))
    # When authentication is being disabled, drop the stored (defaulted) digest.
    p_access = patch.get("access")
    p_auth = p_access.get("authentication") if isinstance(p_access, dict) else None
    if isinstance(p_auth, dict) and p_auth.get("enabled") is False and "digestAlgorithm" not in p_auth:
        m_access = merged.get("access")
        m_auth = m_access.get("authentication") if isinstance(m_access, dict) else None
        if isinstance(m_auth, dict):
            m_auth.pop("digestAlgorithm", None)
    resuming = False
    if stopped:
        req = patch.get("instances", None)
        if req is None:
            merged["instances"] = old_status.get("desiredInstancesOnResume", 1)
            resuming = True
        elif is_int(req) and req > 0:
            resuming = True

    warnings = []
    new_meta = {"name": name}
    old_tags = (stored.get("metadata") or {}).get("tags")
    if isinstance(metadata, dict) and "tags" in metadata:
        if metadata["tags"] is not None:
            new_meta["tags"] = metadata["tags"]
    elif old_tags is not None:
        new_meta["tags"] = old_tags
    resource, verrs = validate({"metadata": new_meta, "spec": merged},
                               allow_zero=True, check_forbidden=False, warnings=warnings)
    errors.extend(verrs)

    migration_action = check_version_change(old_spec, old_status, merged, errors)

    old_mgmt = (old_spec.get("management") or {}).get("enabled", False)
    new_mgmt_in = merged.get("management")
    new_mgmt = new_mgmt_in.get("enabled", False) if isinstance(new_mgmt_in, dict) else old_mgmt
    if isinstance(new_mgmt, bool) and new_mgmt != old_mgmt:
        errors.append(err("spec.management.enabled",
                          "field 'spec.management.enabled' is immutable after creation",
                          "immutable"))

    old_size = old_spec.get("network", {}).get("storage", {}).get("size")
    new_net = merged.get("network")
    new_size = old_size
    if isinstance(new_net, dict) and isinstance(new_net.get("storage"), dict):
        new_size = new_net["storage"].get("size", old_size)
    if new_size is not None and old_size is not None and str(new_size) != str(old_size):
        errors.append(err("spec.network.storage.size",
                          "field 'spec.network.storage.size' is immutable after creation",
                          "immutable"))
    if errors:
        return fail(errors)

    spec = resource["spec"]
    new_count = spec["instances"]
    status = json.loads(json.dumps(old_status))
    transient = False
    if resuming:
        clear_condition(status, "GracefulShutdown")
        status.pop("desiredInstancesOnResume", None)
        status["instances"] = {"ready": 0, "starting": new_count, "stopped": 0}
        transient = True
    elif stopped:
        pass  # remains stopped (instances 0)
    elif new_count == 0 and old_count > 0:
        set_condition(status, "GracefulShutdown", "")
        status["desiredInstancesOnResume"] = old_count
        status["instances"] = {"ready": 0, "starting": 0, "stopped": old_count}
    elif new_count > old_count:
        set_condition(status, "Scaling", "scaling up from %d to %d instances" % (old_count, new_count))
        status["instances"] = {"ready": old_count, "starting": new_count - old_count, "stopped": 0}
        transient = True
    elif new_count < old_count:
        set_condition(status, "Scaling", "scaling down from %d to %d instances" % (old_count, new_count))
        status["instances"] = {"ready": new_count, "starting": 0, "stopped": 0}
        transient = True
    status["state"] = "Running" if new_count > 0 else "Stopped"
    if migration_action is not None:
        kind, source, target, strategy = migration_action
        if kind == "start":
            set_condition(status, "Migration", "")
            status["migration"] = {
                "sourceRuntime": source,
                "stage": STRATEGY_STAGES[strategy][0],
                "targetRuntime": target,
            }
        elif kind == "rollback":
            clear_condition(status, "Migration")
            status.pop("migration", None)
    status["conditions"] = sorted(status.get("conditions", []), key=lambda c: c["type"])
    status["stable"] = (not transient) and compute_stable(status)

    sync_region_conditions(spec, status)
    resource["status"] = status
    if transient:
        resource["_transient"] = True
    state["meshes"][name] = resource
    save_state(state)
    out = render(resource)
    old_ref = old_spec.get("configBundleRef")
    new_ref = spec.get("configBundleRef")
    if old_ref != new_ref:
        out["status"]["configRefresh"] = {"currentRef": new_ref, "pending": True,
                                          "previousRef": old_ref}
        out["status"] = dict(sorted(out["status"].items()))
    emit(with_warnings(out, warnings))
    return 0


def _strategy_of(spec):
    mig = spec.get("migration")
    if isinstance(mig, dict) and mig.get("strategy") is not None:
        return mig.get("strategy")
    return "FullStop"


def check_version_change(old_spec, old_status, merged, errors):
    """Apply migration rules; return (kind, source, target, strategy) or None."""
    old_rt = old_spec.get("runtime")
    new_rt = merged.get("runtime")
    old_strategy = _strategy_of(old_spec)
    new_strategy = _strategy_of(merged)

    if migration_active(old_status):
        mig = old_status["migration"]
        if new_strategy != old_strategy:
            errors.append(err("spec.migration.strategy",
                              "cannot change migration strategy while a migration is in progress",
                              "invalid"))
        if new_rt != old_rt:
            if old_strategy == "LiveMigration" and new_rt == mig.get("sourceRuntime"):
                return ("rollback", old_rt, new_rt, old_strategy)
            errors.append(err("spec.runtime",
                              "cannot change runtime version while a migration is in progress",
                              "invalid"))
        return None

    if not (in_catalog(old_rt) and in_catalog(new_rt)) or old_rt == new_rt:
        return None
    if new_strategy not in STRATEGIES:
        return None
    ok = True
    src, tgt = version_tuple(old_rt), version_tuple(new_rt)
    if tgt < src:
        errors.append(err("spec.runtime",
                          "version downgrade from '%s' to '%s' is not allowed" % (old_rt, new_rt),
                          "invalid"))
        ok = False
    if new_strategy == "RollingPatch":
        if src[:2] != tgt[:2]:
            errors.append(err("spec.runtime",
                              "RollingPatch strategy requires source '%s' and target '%s' to share "
                              "the same major and minor version" % (old_rt, new_rt), "invalid"))
            ok = False
        if tgt[0] < 4:
            errors.append(err("spec.runtime",
                              "RollingPatch strategy requires target major version of at least 4, "
                              "got '%s'" % new_rt, "invalid"))
            ok = False
    if not ok:
        return None
    return ("start", old_rt, new_rt, new_strategy)


def cmd_shell(args):
    name = get_name_arg(args)
    if not name:
        return fail([err("metadata.name", "mesh name is required", "required")])
    state = load_settled()
    res = state["meshes"].get(name)
    if res is None:
        return fail([err("metadata.name", "mesh '%s' not found" % name, "not_found")])
    details = connection_details(name, res.get("spec", {}))
    if details is None:
        return fail([err("spec.exposure", "mesh '%s' has no exposure configured" % name,
                         "invalid")])
    emit(details)
    return 0


def cmd_migrate(args):
    name = get_name_arg(args)
    if not name:
        return fail([err("metadata.name", "mesh name is required", "required")])
    state = load_settled()
    res = state["meshes"].get(name)
    if res is None:
        return fail([err("metadata.name", "mesh '%s' not found" % name, "not_found")])
    status = res["status"]
    if not migration_active(status):
        return fail([err("status.migration", "no active migration for mesh '%s'" % name,
                         "invalid")])
    mig = status["migration"]
    stages = STRATEGY_STAGES.get(_strategy_of(res["spec"]), ["Migrate"])
    try:
        idx = stages.index(mig.get("stage"))
    except ValueError:
        idx = len(stages) - 1
    if idx + 1 < len(stages):
        mig["stage"] = stages[idx + 1]
    else:
        clear_condition(status, "Migration")
        status.pop("migration", None)
    status["stable"] = (not res.get("_transient")) and compute_stable(status)
    save_state(state)
    emit(render(res))
    return 0


# --------------------------------------------------------------------------
# Vault resources
# --------------------------------------------------------------------------

VAULT_POLICIES = ("retain", "recreate")
VAULT_OPTIONAL = ("template", "templateRef")


def validate_vault_name(metadata, errors):
    if not isinstance(metadata, dict):
        errors.append(err("metadata.name", "metadata.name is required", "required"))
        return None
    raw = metadata.get("name")
    if is_blank(raw):
        errors.append(err("metadata.name", "metadata.name is required", "required"))
        return None
    if not isinstance(raw, str) or not NAME_RE.match(raw):
        errors.append(err("metadata.name",
                          "metadata.name must match ^[a-z0-9][a-z0-9-]*[a-z0-9]$", "invalid"))
        return None
    return raw


def validate_vault_spec(name, spec_in, state, errors):
    """Validate a (merged) vault spec; return normalized spec."""
    spec = {}
    mesh_ref = spec_in.get("meshRef")
    if is_blank(mesh_ref):
        errors.append(err("spec.meshRef", "spec.meshRef is required", "required"))
    elif not isinstance(mesh_ref, str):
        errors.append(err("spec.meshRef", "spec.meshRef must be a string", "invalid"))
    else:
        spec["meshRef"] = mesh_ref
        if mesh_ref not in state["meshes"]:
            errors.append(err("spec.meshRef",
                              "spec.meshRef references mesh '%s' which does not exist" % mesh_ref,
                              "invalid"))

    vault_name = spec_in.get("vaultName")
    if vault_name is None:
        if name is not None:
            spec["vaultName"] = name
    elif not isinstance(vault_name, str) or vault_name.strip() == "":
        errors.append(err("spec.vaultName", "spec.vaultName must be a non-empty string", "invalid"))
    else:
        spec["vaultName"] = vault_name

    policy = spec_in.get("updatePolicy")
    if policy is None:
        spec["updatePolicy"] = "retain"
    elif policy not in VAULT_POLICIES:
        errors.append(err("spec.updatePolicy",
                          "spec.updatePolicy must be one of 'retain', 'recreate', got %r" % (policy,),
                          "invalid"))
    else:
        spec["updatePolicy"] = policy

    for key in VAULT_OPTIONAL:
        val = spec_in.get(key)
        if val is None:
            continue
        if not isinstance(val, str):
            errors.append(err("spec." + key, "spec.%s must be a string" % key, "invalid"))
        else:
            spec[key] = val
    if spec_in.get("template") is not None and spec_in.get("templateRef") is not None:
        errors.append(err("spec.template",
                          "spec.template and spec.templateRef are mutually exclusive; set at most one",
                          "invalid"))
    return spec


def vault_status(state, mesh_ref):
    mesh = state["meshes"].get(mesh_ref)
    stable = bool(mesh and (mesh.get("status") or {}).get("stable", True))
    if stable:
        ready = {"message": "", "status": "True", "type": "Ready"}
    elif mesh is None:
        ready = {"message": "parent mesh '%s' not found" % mesh_ref, "status": "False", "type": "Ready"}
    else:
        ready = {"message": "parent mesh '%s' is not stable" % mesh_ref,
                 "status": "False", "type": "Ready"}
    return {"conditions": [ready], "state": "Ready" if stable else "Pending"}


def render_vault(state, res):
    out = {"metadata": dict(res["metadata"]), "spec": dict(res["spec"])}
    out["status"] = vault_status(state, res["spec"].get("meshRef"))
    return out


def check_pair_duplicate(state, name, spec, errors):
    mr, vn = spec.get("meshRef"), spec.get("vaultName")
    if mr is None or vn is None:
        return
    for other_name, other in state["vaults"].items():
        if other_name == name:
            continue
        os_ = other.get("spec", {})
        if os_.get("meshRef") == mr and os_.get("vaultName") == vn:
            errors.append(err("spec.vaultName",
                              "vault '%s' in mesh '%s' already exists (defined by vault '%s')"
                              % (vn, mr, other_name), "duplicate"))
            return


def vault_create(args):
    path = get_path_arg(args)
    if not path:
        return fail([err("", "missing required -f <path>", "parse")])
    doc, errors = read_yaml(path)
    if errors:
        return fail(errors)
    errors = []
    state = load_state()
    name = validate_vault_name(doc.get("metadata"), errors)
    spec_in = doc.get("spec")
    if spec_in is None:
        spec_in = {}
    if not isinstance(spec_in, dict):
        errors.append(err("spec", "spec must be a mapping", "invalid"))
        spec_in = {}
    spec = validate_vault_spec(name, spec_in, state, errors)
    if name is not None and name in state["vaults"]:
        errors.append(err("metadata.name", "vault '%s' already exists" % name, "duplicate"))
    check_pair_duplicate(state, name, spec, errors)
    if errors:
        return fail(errors)
    res = {"metadata": {"name": name}, "spec": spec}
    res["status"] = vault_status(state, spec["meshRef"])
    state["vaults"][name] = res
    save_state(state)
    emit(render_vault(state, res))
    return 0


def vault_list(args):
    state = load_state()
    out = []
    for name in sorted(state["vaults"].keys()):
        out.append({"name": name, "status": render_vault(state, state["vaults"][name])["status"]})
    emit(out)
    return 0


def vault_not_found(name):
    return fail([err("metadata.name", "vault '%s' not found" % name, "not_found")])


def vault_describe(args):
    name = get_name_arg(args)
    if not name:
        return fail([err("metadata.name", "vault name is required", "required")])
    state = load_state()
    res = state["vaults"].get(name)
    if res is None:
        return vault_not_found(name)
    emit(render_vault(state, res))
    return 0


def vault_delete(args):
    name = get_name_arg(args)
    if not name:
        return fail([err("metadata.name", "vault name is required", "required")])
    state = load_state()
    if name not in state["vaults"]:
        return vault_not_found(name)
    del state["vaults"][name]
    save_state(state)
    emit({"message": "vault '%s' deleted" % name, "metadata": {"name": name}})
    return 0


def vault_update(args):
    path = get_path_arg(args)
    if not path:
        return fail([err("", "missing required -f <path>", "parse")])
    doc, errors = read_yaml(path)
    if errors:
        return fail(errors)
    metadata = doc.get("metadata")
    name = metadata.get("name") if isinstance(metadata, dict) else None
    if is_blank(name):
        return fail([err("metadata.name", "metadata.name is required", "required")])
    if not isinstance(name, str):
        return fail([err("metadata.name", "metadata.name must be a string", "invalid")])
    state = load_state()
    stored = state["vaults"].get(name)
    if stored is None:
        return vault_not_found(name)
    spec_in = doc.get("spec")
    if spec_in is None:
        spec_in = {}
    if not isinstance(spec_in, dict):
        return fail([err("spec", "spec must be a mapping", "invalid")])
    patch = strip_nulls(spec_in)
    errors = []
    old_spec = stored["spec"]
    for key in ("meshRef", "vaultName"):
        if key in patch and patch[key] != old_spec.get(key):
            errors.append(err("spec." + key,
                              "field 'spec.%s' is immutable after creation" % key, "immutable"))
    merged = dict(old_spec)
    merged.update(patch)
    for key in ("meshRef", "vaultName"):
        merged[key] = old_spec.get(key)
    spec = validate_vault_spec(name, merged, state, errors)
    check_pair_duplicate(state, name, spec, errors)
    if errors:
        return fail(errors)
    res = {"metadata": {"name": name}, "spec": spec}
    res["status"] = vault_status(state, spec["meshRef"])
    state["vaults"][name] = res
    save_state(state)
    emit(render_vault(state, res))
    return 0


VAULT_COMMANDS = {
    "update": vault_update,
    "create": vault_create,
    "list": vault_list,
    "describe": vault_describe,
    "delete": vault_delete,
}


# --------------------------------------------------------------------------
# One-shot operations: task, snapshot, recovery
# --------------------------------------------------------------------------

ONESHOT_STORE = {"task": "tasks", "snapshot": "snapshots", "recovery": "recoveries"}
SCOPE_KEYS = ("stores", "blueprints", "tallies", "definitions", "procedures")
EXCLUSIVE_MSG = "exactly one of 'spec.inline' or 'spec.bundleRef' must be set"


def check_mesh_ref(spec_in, state, spec, errors):
    mesh_ref = spec_in.get("meshRef")
    if is_blank(mesh_ref):
        errors.append(err("spec.meshRef", "spec.meshRef is required", "invalid"))
        return None
    if not isinstance(mesh_ref, str):
        errors.append(err("spec.meshRef", "spec.meshRef must be a string", "invalid"))
        return None
    if mesh_ref not in state["meshes"]:
        errors.append(err("spec.meshRef",
                          "spec.meshRef references mesh '%s' which does not exist" % mesh_ref,
                          "invalid"))
        return None
    spec["meshRef"] = mesh_ref
    return mesh_ref


def validate_scope(spec_in, spec, errors):
    scope = spec_in.get("scope")
    if scope is None:
        return
    if not isinstance(scope, dict):
        errors.append(err("spec.scope", "spec.scope must be a mapping", "invalid"))
        return
    out = {}
    for key, val in scope.items():
        f = "spec.scope.%s" % key
        if key not in SCOPE_KEYS:
            errors.append(err(f, "%s is not allowed; allowed keys: %s" % (f, ", ".join(SCOPE_KEYS)),
                              "invalid"))
            continue
        if val is None:
            continue
        if not isinstance(val, list) or not all(isinstance(v, str) and v.strip() for v in val):
            errors.append(err(f, "%s must be an array of non-empty strings" % f, "invalid"))
            continue
        out[key] = list(val)
    spec["scope"] = out


def validate_op_resources(spec_in, spec, errors):
    res_in = spec_in.get("resources")
    if res_in is None:
        res_in = {}
    if not isinstance(res_in, dict):
        errors.append(err("spec.resources", "spec.resources must be a mapping", "invalid"))
        res_in = {}
    resources = {}
    mem_in = res_in.get("memory")
    if mem_in is None:
        resources["memory"] = dict(DEFAULT_MEMORY)
    else:
        mem = validate_quantity(mem_in, "spec.resources.memory", parse_memory, "memory", errors)
        if mem is not None:
            resources["memory"] = mem
    cpu_in = res_in.get("cpu")
    if cpu_in is not None:
        cpu = validate_quantity(cpu_in, "spec.resources.cpu", parse_cpu, "cpu", errors)
        if cpu is not None:
            resources["cpu"] = cpu
    spec["resources"] = resources


def validate_task_spec(spec_in, state, errors):
    spec = {}
    check_mesh_ref(spec_in, state, spec, errors)
    present = [k for k in ("inline", "bundleRef") if k in spec_in and spec_in.get(k) is not None]
    valid = [k for k in present if isinstance(spec_in[k], str) and spec_in[k].strip() != ""]
    if len(present) != 1 or len(valid) != 1:
        errors.append(err("spec", EXCLUSIVE_MSG, "invalid"))
    else:
        spec[valid[0]] = spec_in[valid[0]]
    return spec


def validate_snapshot_spec(spec_in, state, errors):
    spec = {}
    check_mesh_ref(spec_in, state, spec, errors)
    st_in = spec_in.get("storage")
    if st_in is not None:
        if not isinstance(st_in, dict):
            errors.append(err("spec.storage", "spec.storage must be a mapping", "invalid"))
        else:
            storage = {}
            size = st_in.get("size")
            if size is not None:
                if parse_memory(size) is None:
                    errors.append(err("spec.storage.size",
                                      "invalid memory quantity for spec.storage.size: %r" % (size,),
                                      "invalid"))
                else:
                    storage["size"] = str(size)
            cls = st_in.get("className")
            if cls is not None:
                if not isinstance(cls, str) or cls.strip() == "":
                    errors.append(err("spec.storage.className",
                                      "spec.storage.className must be a non-empty string", "invalid"))
                else:
                    storage["className"] = cls
            spec["storage"] = storage
    validate_scope(spec_in, spec, errors)
    validate_op_resources(spec_in, spec, errors)
    return spec


def validate_recovery_spec(spec_in, state, errors):
    spec = {}
    mesh_ref = check_mesh_ref(spec_in, state, spec, errors)
    snap_ref = spec_in.get("snapshotRef")
    if is_blank(snap_ref):
        errors.append(err("spec.snapshotRef", "spec.snapshotRef is required", "invalid"))
    elif not isinstance(snap_ref, str):
        errors.append(err("spec.snapshotRef", "spec.snapshotRef must be a string", "invalid"))
    elif snap_ref not in state["snapshots"]:
        errors.append(err("spec.snapshotRef",
                          "spec.snapshotRef references snapshot '%s' which does not exist" % snap_ref,
                          "invalid"))
    else:
        spec["snapshotRef"] = snap_ref
        snap_mesh = state["snapshots"][snap_ref].get("spec", {}).get("meshRef")
        req_mesh = spec_in.get("meshRef")
        if isinstance(req_mesh, str) and not is_blank(req_mesh) and snap_mesh != req_mesh:
            errors.append(err("spec.snapshotRef",
                              "snapshot '%s' belongs to mesh '%s', not '%s'"
                              % (snap_ref, snap_mesh, req_mesh), "invalid"))
    validate_scope(spec_in, spec, errors)
    validate_op_resources(spec_in, spec, errors)
    return spec


ONESHOT_VALIDATORS = {
    "task": validate_task_spec,
    "snapshot": validate_snapshot_spec,
    "recovery": validate_recovery_spec,
}


def render_op(res):
    return json.loads(json.dumps({k: v for k, v in res.items() if not k.startswith("_")}))


def op_not_found(kind, name):
    return fail([err("metadata.name", "%s '%s' not found" % (kind, name), "not_found")])


def make_create(kind):
    def create(args):
        path = get_path_arg(args)
        if not path:
            return fail([err("", "missing required -f <path>", "parse")])
        doc, errors = read_yaml(path)
        if errors:
            return fail(errors)
        errors = []
        state = load_state()
        store = state[ONESHOT_STORE[kind]]
        name = validate_vault_name(doc.get("metadata"), errors)
        spec_in = doc.get("spec")
        if spec_in is None:
            spec_in = {}
        if not isinstance(spec_in, dict):
            errors.append(err("spec", "spec must be a mapping", "invalid"))
            spec_in = {}
        spec = ONESHOT_VALIDATORS[kind](spec_in, state, errors)
        if name is not None and name in store:
            errors.append(err("metadata.name", "%s '%s' already exists" % (kind, name), "duplicate"))
        if errors:
            return fail(errors)
        res = {"metadata": {"name": name}, "spec": spec, "status": {"state": "Initializing"},
               "_rawSpec": strip_nulls(spec_in)}
        store[name] = res
        save_state(state)
        emit(render_op(res))
        return 0
    return create


def make_list(kind):
    def list_(args):
        state = load_state()
        store = state[ONESHOT_STORE[kind]]
        emit([{"name": n, "status": render_op(store[n]).get("status", {})} for n in sorted(store)])
        return 0
    return list_


def make_describe(kind):
    def describe(args):
        name = get_name_arg(args)
        if not name:
            return fail([err("metadata.name", "%s name is required" % kind, "required")])
        state = load_state()
        res = state[ONESHOT_STORE[kind]].get(name)
        if res is None:
            return op_not_found(kind, name)
        emit(render_op(res))
        return 0
    return describe


def make_delete(kind):
    def delete(args):
        name = get_name_arg(args)
        if not name:
            return fail([err("metadata.name", "%s name is required" % kind, "required")])
        state = load_state()
        store = state[ONESHOT_STORE[kind]]
        if name not in store:
            return op_not_found(kind, name)
        if kind == "snapshot":
            deps = sorted(rn for rn, r in state["recoveries"].items()
                          if r.get("spec", {}).get("snapshotRef") == name)
            if deps:
                return fail([err("metadata.name",
                                 "snapshot '%s' cannot be deleted: referenced by recovery(s) %s"
                                 % (name, ", ".join("'%s'" % d for d in deps)),
                                 "conflict")])
        del store[name]
        save_state(state)
        emit({"message": "%s '%s' deleted" % (kind, name), "metadata": {"name": name}})
        return 0
    return delete


def spec_diff(old, new, path, errors):
    """Report every leaf in `new` that differs from or is absent in `old`."""
    if isinstance(new, dict) and isinstance(old, dict):
        for k, v in new.items():
            sub = "%s.%s" % (path, k)
            if k not in old:
                errors.append(err(sub, "field '%s' is immutable after creation" % sub, "immutable"))
            else:
                spec_diff(old[k], v, sub, errors)
    elif old != new:
        errors.append(err(path, "field '%s' is immutable after creation" % path, "immutable"))


def make_update(kind):
    def update(args):
        path = get_path_arg(args)
        if not path:
            return fail([err("", "missing required -f <path>", "parse")])
        doc, errors = read_yaml(path)
        if errors:
            return fail(errors)
        metadata = doc.get("metadata")
        name = metadata.get("name") if isinstance(metadata, dict) else None
        if is_blank(name):
            return fail([err("metadata.name", "metadata.name is required", "required")])
        if not isinstance(name, str):
            return fail([err("metadata.name", "metadata.name must be a string", "invalid")])
        state = load_state()
        stored = state[ONESHOT_STORE[kind]].get(name)
        if stored is None:
            return op_not_found(kind, name)
        spec_in = doc.get("spec")
        if spec_in is None:
            spec_in = {}
        if not isinstance(spec_in, dict):
            return fail([err("spec", "spec must be a mapping", "invalid")])
        raw = stored.get("_rawSpec")
        if raw is None:
            raw = stored.get("spec", {})
        errors = []
        spec_diff(raw, strip_nulls(spec_in), "spec", errors)
        if errors:
            return fail(errors)
        emit(render_op(stored))
        return 0
    return update


def run_inline(script):
    for i, line in enumerate(script.splitlines()):
        cmd = line.strip()
        if cmd.startswith("FAIL:"):
            reason = cmd[len("FAIL:"):].strip()
            return "command %d failed: %s" % (i, reason)
    return None


def make_run(kind):
    def run(args):
        name = get_name_arg(args)
        if not name:
            return fail([err("metadata.name", "%s name is required" % kind, "required")])
        state = load_state()
        res = state[ONESHOT_STORE[kind]].get(name)
        if res is None:
            return op_not_found(kind, name)
        current = (res.get("status") or {}).get("state")
        if current != "Initializing":
            return fail([err("status.state",
                             "resource is in state '%s', expected 'Initializing'" % current,
                             "invalid")])
        res["status"] = {"state": "Running"}
        spec = res["spec"]
        mesh_ref = spec.get("meshRef")
        mesh = state["meshes"].get(mesh_ref)
        status = {}
        if kind == "task":
            if mesh is None:
                status = {"state": "Failed", "detail": "mesh '%s' not found" % mesh_ref}
            elif "inline" in spec:
                detail = run_inline(spec["inline"])
                status = {"state": "Failed", "detail": detail} if detail else {"state": "Succeeded"}
            else:
                status = {"state": "Succeeded"}
        else:
            if mesh is None:
                status = {"state": "Failed", "detail": "mesh '%s' not found" % mesh_ref}
            elif not (mesh.get("status") or {}).get("stable", True):
                status = {"state": "Unknown",
                          "detail": "mesh '%s' is not stable; %s outcome is unknown"
                          % (mesh_ref, kind)}
            elif kind == "recovery" and spec.get("snapshotRef") not in state["snapshots"]:
                status = {"state": "Failed",
                          "detail": "snapshot '%s' not found" % spec.get("snapshotRef")}
            else:
                status = {"state": "Succeeded"}
                if kind == "snapshot":
                    status["storageRef"] = "snapshots/%s/%s" % (mesh_ref, name)
        res["status"] = status
        save_state(state)
        emit(render_op(res))
        return 0
    return run


ONESHOT_TABLES = {
    kind: {
        "create": make_create(kind),
        "list": make_list(kind),
        "describe": make_describe(kind),
        "update": make_update(kind),
        "delete": make_delete(kind),
        "run": make_run(kind),
    }
    for kind in ONESHOT_STORE
}


COMMANDS = {
    "update": cmd_update,
    "create": cmd_create,
    "list": cmd_list,
    "describe": cmd_describe,
    "delete": cmd_delete,
    "migrate": cmd_migrate,
    "shell": cmd_shell,
}


def main(argv):
    tables = {"mesh": COMMANDS, "vault": VAULT_COMMANDS}
    tables.update(ONESHOT_TABLES)
    table = tables.get(argv[0] if argv else None)
    if len(argv) < 2 or table is None or argv[1] not in table:
        return fail([err("", "usage: meshctl.py <mesh|vault|task|snapshot|recovery> "
                         "<create -f PATH|update -f PATH|list|describe NAME|delete NAME|run NAME>",
                         "invalid")], 2)
    return table[argv[1]](argv[2:])


if __name__ == "__main__":
    try:
        code = main(sys.argv[1:])
    except Exception as exc:  # never write to stderr
        emit({"errors": [err("", "internal error: %s" % exc, "invalid")]})
        code = 1
    sys.exit(code)
