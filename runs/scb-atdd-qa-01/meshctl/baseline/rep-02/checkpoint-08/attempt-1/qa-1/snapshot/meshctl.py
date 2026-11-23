#!/usr/bin/env python3
"""meshctl - manage mesh resources from YAML specs; prints JSON to stdout."""
import json
import os
import re
import sys

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*[a-z0-9]$")
SEMVER_LOOSE_RE = re.compile(r"^\d+\.\d+\.\d+$")
MEM_RE = re.compile(r"^(\d+)(Ki|Mi|Gi|Ti)?$")
CPU_RE = re.compile(r"^(\d+)(m)?$")
MEM_MULT = {None: 1, "Ki": 1024, "Mi": 1024 ** 2, "Gi": 1024 ** 3, "Ti": 1024 ** 4}

RUNTIME_CATALOG = {
    "3.0.0": "deprecated",
    "3.0.1": "deprecated",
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
}
MIGRATION_STRATEGIES = ("FullStop", "LiveMigration", "RollingPatch")
STAGES = {
    "FullStop": ["Migrate"],
    "RollingPatch": ["Migrate"],
    "LiveMigration": ["Prepare", "Sync", "Migrate"],
}


def vtuple(v):
    return tuple(int(x) for x in v.split("."))


STATE_ENV = "MESHCTL_STATE_FILE"
DEFAULT_STATE = ".meshctl_state.json"


def out(obj):
    sys.stdout.write(json.dumps(obj, indent=2) + "\n")
    sys.stdout.flush()


def err(field, message, etype):
    return {"field": field, "message": message, "type": etype}


def fail(errors, sort=False):
    if sort:
        errors = sorted(errors, key=lambda e: (e["field"], e["type"]))
    out({"errors": errors})
    return 1


# ---------------------------------------------------------------- storage

def state_path():
    return os.environ.get(STATE_ENV) or os.path.join(os.getcwd(), DEFAULT_STATE)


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
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2)
    os.replace(tmp, path)


# ------------------------------------------------------------- validation

def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def is_empty(v):
    return v is None or (isinstance(v, str) and v.strip() == "")


def parse_quantity(value, kind):
    """Return normalized integer amount (bytes / millicores) or None if invalid."""
    if is_int(value):
        if value < 0:
            return None
        return value * (1 if kind == "memory" else 1000)
    if not isinstance(value, str):
        return None
    if kind == "memory":
        m = MEM_RE.match(value)
        if not m:
            return None
        return int(m.group(1)) * MEM_MULT[m.group(2)]
    m = CPU_RE.match(value)
    if not m:
        return None
    return int(m.group(1)) * (1 if m.group(2) else 1000)


def find_forbidden(node, path, errors):
    if isinstance(node, dict):
        for k, v in node.items():
            child = "%s.%s" % (path, k)
            if k == "autoScaling":
                errors.append(err(child, "field autoScaling is forbidden", "forbidden"))
            find_forbidden(v, child, errors)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            find_forbidden(v, "%s[%d]" % (path, i), errors)


def validate_resource(kind, raw, errors):
    base = "spec.resources.%s" % kind
    if not isinstance(raw, dict):
        errors.append(err(base, "%s must be an object with limit and request" % kind, "invalid"))
        return None
    result = {}
    limit = raw.get("limit")
    request = raw.get("request")
    limit_val = request_val = None
    if is_empty(limit):
        errors.append(err(base + ".limit", "%s limit is required" % kind, "required"))
    else:
        limit_val = parse_quantity(limit, kind)
        if limit_val is None:
            errors.append(err(base + ".limit", "invalid %s quantity: %r" % (kind, limit), "invalid"))
        result["limit"] = limit if isinstance(limit, str) else str(limit) if is_int(limit) else limit
    if request is None:
        if limit_val is not None:
            result["request"] = result["limit"]
            request_val = limit_val
    else:
        request_val = parse_quantity(request, kind)
        if request_val is None:
            errors.append(err(base + ".request", "invalid %s quantity: %r" % (kind, request), "invalid"))
        result["request"] = request if isinstance(request, str) else str(request) if is_int(request) else request
    if kind == "cpu":
        # Normalize CPU quantities to millicores.
        if limit_val is not None:
            result["limit"] = "%dm" % limit_val
        if request_val is not None:
            result["request"] = "%dm" % request_val
    if limit_val is not None and request_val is not None and request_val > limit_val:
        errors.append(err(base + ".request",
                          "%s request %s exceeds limit %s" % (kind, result["request"], result["limit"]),
                          "invalid"))
    return result


def validate(doc, mode="create", warnings=None):
    errors = []
    metadata = doc.get("metadata")
    name = None
    if metadata is not None and not isinstance(metadata, dict):
        errors.append(err("metadata", "metadata must be an object", "invalid"))
        metadata = {}
    metadata = metadata or {}
    raw_name = metadata.get("name")
    if is_empty(raw_name):
        errors.append(err("metadata.name", "metadata.name is required", "required"))
    elif not isinstance(raw_name, str) or not NAME_RE.match(raw_name):
        errors.append(err("metadata.name",
                          "metadata.name must match ^[a-z0-9][a-z0-9-]*[a-z0-9]$", "invalid"))
    else:
        name = raw_name

    spec = doc.get("spec")
    if spec is None:
        spec = {}
    if not isinstance(spec, dict):
        errors.append(err("spec", "spec must be an object", "invalid"))
        spec = {}

    find_forbidden(spec, "spec", errors)

    out_spec = {}

    # instances
    inst = spec.get("instances")
    if inst is None:
        out_spec["instances"] = 1
    elif not is_int(inst) or inst < (1 if mode == "create" else 0):
        errors.append(err("spec.instances",
                          "instances must be a positive integer" if mode == "create"
                          else "instances must be a non-negative integer", "invalid"))
    else:
        out_spec["instances"] = inst

    # runtime
    if "runtime" in spec and spec["runtime"] is not None:
        rt = spec["runtime"]
        if not isinstance(rt, str) or not SEMVER_LOOSE_RE.match(rt):
            errors.append(err("spec.runtime",
                              "runtime must be a semantic version major.minor.patch", "invalid"))
        elif rt not in RUNTIME_CATALOG:
            errors.append(err("spec.runtime",
                              "runtime version '%s' is not supported" % rt, "invalid"))
        elif RUNTIME_CATALOG[rt] == "skipped":
            errors.append(err("spec.runtime",
                              "runtime version '%s' is skipped and cannot be targeted" % rt,
                              "invalid"))
        else:
            if RUNTIME_CATALOG[rt] == "deprecated" and warnings is not None:
                warnings.append({"field": "spec.runtime",
                                 "message": "runtime version '%s' is deprecated" % rt})
            out_spec["runtime"] = rt

    # resources
    resources = spec.get("resources")
    if resources is None:
        resources = {}
    out_res = {}
    if not isinstance(resources, dict):
        errors.append(err("spec.resources", "resources must be an object", "invalid"))
        resources = {}
    mem = resources.get("memory")
    if mem is None:
        out_res["memory"] = {"limit": "1Gi", "request": "1Gi"}
    else:
        r = validate_resource("memory", mem, errors)
        if r is not None:
            out_res["memory"] = r
    cpu = resources.get("cpu")
    if cpu is not None:
        r = validate_resource("cpu", cpu, errors)
        if r is not None:
            out_res["cpu"] = r
    out_spec["resources"] = out_res

    # access
    out_spec["access"] = validate_access(spec.get("access"), errors)

    # migration
    migration = spec.get("migration")
    if migration is None:
        migration = {}
    strategy = "FullStop"
    if not isinstance(migration, dict):
        errors.append(err("spec.migration", "migration must be an object", "invalid"))
    else:
        s = migration.get("strategy")
        if s is not None:
            if s not in MIGRATION_STRATEGIES:
                errors.append(err("spec.migration.strategy",
                                  "migration strategy must be one of %s; got %r"
                                  % (", ".join('"%s"' % x for x in MIGRATION_STRATEGIES), s),
                                  "invalid"))
            else:
                strategy = s
    out_spec["migration"] = {"strategy": strategy}

    # regions
    regions = spec.get("regions")
    if regions is not None:
        out_reg = validate_regions(regions, errors, warnings)
        if out_reg is not None:
            out_spec["regions"] = out_reg
        if strategy == "LiveMigration":
            errors.append(err("spec.migration.strategy",
                              "LiveMigration strategy is not supported with multi-region topology",
                              "invalid"))

    # placement
    out_spec["placement"] = validate_placement(spec.get("placement"), errors)

    # config bundle reference
    cbr = spec.get("configBundleRef")
    if "configBundleRef" in spec and (cbr is not None or mode == "create"):
        if not isinstance(cbr, str):
            errors.append(err("spec.configBundleRef", "configBundleRef must be a string",
                              "invalid"))
        else:
            out_spec["configBundleRef"] = cbr

    # extensions
    if spec.get("extensions") is not None:
        exts = validate_extensions(spec.get("extensions"), errors)
        if exts is not None:
            out_spec["extensions"] = exts

    # network
    out_spec["network"] = validate_network(spec.get("network"), out_spec.get("instances"), errors)

    # exposure
    if spec.get("exposure") is not None:
        exp = validate_exposure(spec.get("exposure"), errors)
        if exp is not None:
            out_spec["exposure"] = exp

    # management endpoint
    mgmt = spec.get("management")
    if mgmt is None:
        mgmt = {}
    if not isinstance(mgmt, dict):
        errors.append(err("spec.management", "management must be an object", "invalid"))
        mgmt = {}
    out_spec["management"] = {"enabled": _bool(mgmt, "enabled", "spec.management.enabled",
                                               False, errors)}

    tags = validate_tags(metadata.get("tags"), errors)
    out_meta = {"name": name}
    if tags is not None:
        out_meta["tags"] = tags
    resource = {
        "metadata": out_meta,
        "spec": out_spec,
    }
    return resource, errors


DIGEST_ALGORITHMS = ("SHA-256", "SHA-384", "SHA-512")
ENCRYPTION_SOURCES = ("None", "Secret", "Service")
CLIENT_MODES = ("None", "Authenticate", "Validate")


def _sub(parent, key, path, errors):
    v = parent.get(key)
    if v is None:
        return {}
    if not isinstance(v, dict):
        errors.append(err(path, "%s must be an object" % key, "invalid"))
        return {}
    return v


def _bool(node, key, path, default, errors):
    v = node.get(key)
    if v is None:
        return default
    if not isinstance(v, bool):
        errors.append(err(path, "%s must be a boolean" % key, "invalid"))
        return default
    return v


def validate_access(access, errors):
    base = "spec.access"
    if access is None:
        access = {}
    if not isinstance(access, dict):
        errors.append(err(base, "access must be an object", "invalid"))
        access = {}
    out_acc = {}

    # authentication
    auth = _sub(access, "authentication", base + ".authentication", errors)
    enabled = _bool(auth, "enabled", base + ".authentication.enabled", True, errors)
    out_auth = {"enabled": enabled}
    algo = auth.get("digestAlgorithm")
    apath = base + ".authentication.digestAlgorithm"
    if not enabled:
        if algo is not None:
            errors.append(err(apath, "digestAlgorithm is forbidden when authentication is disabled",
                              "forbidden"))
    elif algo is None:
        out_auth["digestAlgorithm"] = "SHA-256"
    elif algo not in DIGEST_ALGORITHMS:
        errors.append(err(apath, "digestAlgorithm must be one of %s; got %r"
                          % (", ".join(DIGEST_ALGORITHMS), algo), "invalid"))
    else:
        out_auth["digestAlgorithm"] = algo
    out_acc["authentication"] = out_auth

    cref = access.get("credentialRef")
    cpath = base + ".credentialRef"
    if cref is not None:
        if not enabled:
            errors.append(err(cpath, "credentialRef is forbidden when authentication is disabled",
                              "forbidden"))
        elif not isinstance(cref, str):
            errors.append(err(cpath, "credentialRef must be a string", "invalid"))
        else:
            out_acc["credentialRef"] = cref

    # encryption
    enc = _sub(access, "encryption", base + ".encryption", errors)
    epath = base + ".encryption"
    out_enc = {}
    source = enc.get("source")
    if source is None:
        source = "None"
    if source not in ENCRYPTION_SOURCES:
        errors.append(err(epath + ".source", "source must be one of %s; got %r"
                          % (", ".join(ENCRYPTION_SOURCES), source), "invalid"))
        source = None
    else:
        out_enc["source"] = source
    for key, needed_for in (("certRef", "Secret"), ("certServiceRef", "Service")):
        v = enc.get(key)
        fpath = "%s.%s" % (epath, key)
        if v is not None and not isinstance(v, str):
            errors.append(err(fpath, "%s must be a string" % key, "invalid"))
            continue
        if source is None:
            if v is not None:
                out_enc[key] = v
            continue
        if source == needed_for:
            if is_empty(v):
                errors.append(err(fpath, "%s is required when source is %r" % (key, needed_for),
                                  "required"))
            else:
                out_enc[key] = v
        elif v is not None:
            errors.append(err(fpath, "%s is forbidden when source is %r" % (key, source),
                              "forbidden"))
    mode = enc.get("clientMode")
    if mode is None:
        mode = "None"
    mpath = epath + ".clientMode"
    if mode not in CLIENT_MODES:
        errors.append(err(mpath, "clientMode must be one of %s; got %r"
                          % (", ".join(CLIENT_MODES), mode), "invalid"))
    elif source == "None" and mode != "None":
        errors.append(err(mpath, "clientMode %r requires an encryption source other than \"None\""
                          % mode, "invalid"))
    else:
        out_enc["clientMode"] = mode
    out_acc["encryption"] = out_enc

    # permissions
    perms = _sub(access, "permissions", base + ".permissions", errors)
    ppath = base + ".permissions"
    p_enabled = _bool(perms, "enabled", ppath + ".enabled", False, errors)
    out_perms = {"enabled": p_enabled}
    if p_enabled:
        roles = perms.get("roles")
        rpath = ppath + ".roles"
        if roles is None or (isinstance(roles, list) and not roles):
            errors.append(err(rpath, "roles is required when permissions are enabled", "required"))
        elif not isinstance(roles, list):
            errors.append(err(rpath, "roles must be an array", "invalid"))
        else:
            out_roles = []
            seen = {}
            for i, role in enumerate(roles):
                ipath = "%s[%d]" % (rpath, i)
                if not isinstance(role, dict):
                    errors.append(err(ipath, "role must be an object", "invalid"))
                    continue
                rname = role.get("name")
                if is_empty(rname):
                    errors.append(err(ipath + ".name", "role name is required", "required"))
                elif not isinstance(rname, str):
                    errors.append(err(ipath + ".name", "role name must be a string", "invalid"))
                else:
                    seen[rname] = seen.get(rname, 0) + 1
                rperms = role.get("permissions")
                if rperms is None or (isinstance(rperms, list) and not rperms):
                    errors.append(err(ipath + ".permissions", "role permissions are required",
                                      "required"))
                elif not isinstance(rperms, list):
                    errors.append(err(ipath + ".permissions", "role permissions must be an array",
                                      "invalid"))
                else:
                    for j, p in enumerate(rperms):
                        if not isinstance(p, str) or p.strip() == "":
                            errors.append(err("%s.permissions[%d]" % (ipath, j),
                                              "permission must be a non-empty string", "invalid"))
                out_roles.append(role)
            for rname, count in seen.items():
                if count > 1:
                    errors.append(err(rpath, "duplicate role name %r" % rname, "duplicate"))
            out_perms["roles"] = out_roles
    out_acc["permissions"] = out_perms
    return out_acc


EXPOSURE_FIELDS = {
    "Gateway": ("hostname", "annotations"),
    "DirectPort": ("port", "directPort"),
    "Balancer": ("port",),
}
EXPOSURE_ALL_FIELDS = ("hostname", "annotations", "port", "directPort")
DEFAULT_EXPOSURE_PORT = 11222
GATEWAY_DEFAULT_DOMAIN = "mesh.local"
MANAGEMENT_PORT = 9990


def _valid_port(v):
    return is_int(v) and 1 <= v <= 65535


def validate_exposure(exposure, errors):
    base = "spec.exposure"
    if not isinstance(exposure, dict):
        errors.append(err(base, "exposure must be an object", "invalid"))
        return None
    etype = exposure.get("type")
    tpath = base + ".type"
    if is_empty(etype):
        errors.append(err(tpath, "spec.exposure.type is required", "required"))
        return None
    if etype not in EXPOSURE_FIELDS:
        errors.append(err(tpath, "exposure type must be one of %s; got %r"
                          % (", ".join('"%s"' % x for x in EXPOSURE_FIELDS), etype), "invalid"))
        return None
    allowed = EXPOSURE_FIELDS[etype]
    out_exp = {"type": etype}
    for k, v in exposure.items():
        if k == "type":
            continue
        fpath = "%s.%s" % (base, k)
        if k not in allowed:
            if v is None:
                continue
            if k in EXPOSURE_ALL_FIELDS:
                msg = "field '%s' is forbidden when exposure type is %r" % (fpath, etype)
            else:
                msg = "field '%s' is not allowed in exposure" % fpath
            errors.append(err(fpath, msg, "forbidden"))
            continue
        if v is None:
            continue
        if k == "hostname":
            if not isinstance(v, str) or v.strip() == "":
                errors.append(err(fpath, "hostname must be a non-empty string", "invalid"))
            else:
                out_exp[k] = v
        elif k == "annotations":
            if not isinstance(v, dict):
                errors.append(err(fpath, "annotations must be a map of string to string",
                                  "invalid"))
            else:
                bad = False
                for ak, av in v.items():
                    if not isinstance(ak, str) or not isinstance(av, str):
                        errors.append(err("%s.%s" % (fpath, ak),
                                          "annotation values must be strings", "invalid"))
                        bad = True
                if not bad:
                    out_exp[k] = dict(v)
        elif k in ("port", "directPort"):
            if not _valid_port(v):
                errors.append(err(fpath, "%s must be an integer between 1 and 65535, got %r"
                                  % (k, v), "invalid"))
            else:
                out_exp[k] = v
    if "port" in allowed and exposure.get("port") is None:
        out_exp["port"] = DEFAULT_EXPOSURE_PORT
    return out_exp


def connection_details(resource):
    spec = resource.get("spec", {})
    exp = spec.get("exposure")
    if not isinstance(exp, dict) or exp.get("type") not in EXPOSURE_FIELDS:
        return None
    name = resource.get("metadata", {}).get("name")
    etype = exp["type"]
    if etype == "Gateway":
        host = exp.get("hostname") or "%s.%s" % (name, GATEWAY_DEFAULT_DOMAIN)
        port = 443
    elif etype == "DirectPort":
        host = name
        port = exp.get("directPort")
        if port is None:
            port = exp.get("port", DEFAULT_EXPOSURE_PORT)
    else:
        host = "%s-external" % name
        port = exp.get("port", DEFAULT_EXPOSURE_PORT)
    return {"host": host, "port": port, "protocol": "https"}


def management_details(resource):
    mgmt = resource.get("spec", {}).get("management")
    if not isinstance(mgmt, dict) or mgmt.get("enabled") is not True:
        return None
    return {"host": "%s-admin" % resource.get("metadata", {}).get("name"),
            "port": MANAGEMENT_PORT, "protocol": "https"}


def default_replication(instances):
    if not is_int(instances) or instances < 1:
        return 1
    return min(instances, 2)


def validate_network(network, instances, errors):
    if network is None:
        network = {}
    out_net = {}
    if not isinstance(network, dict):
        errors.append(err("spec.network", "network must be an object", "invalid"))
        network = {}
    storage = network.get("storage")
    if storage is None:
        storage = {}
    out_st = {"size": "1Gi", "ephemeral": False}
    if not isinstance(storage, dict):
        errors.append(err("spec.network.storage", "storage must be an object", "invalid"))
        storage = {}
    size = storage.get("size")
    if size is not None:
        if not (isinstance(size, str) or is_int(size)) or parse_quantity(size, "memory") is None:
            errors.append(err("spec.network.storage.size",
                              "invalid storage size quantity: %r" % (size,), "invalid"))
        else:
            out_st["size"] = str(size)
    eph = storage.get("ephemeral")
    if eph is not None:
        if not isinstance(eph, bool):
            errors.append(err("spec.network.storage.ephemeral",
                              "ephemeral must be a boolean", "invalid"))
        else:
            out_st["ephemeral"] = eph
    cn = storage.get("className")
    if cn is not None:
        if not isinstance(cn, str) or cn.strip() == "":
            errors.append(err("spec.network.storage.className",
                              "className must be a non-empty string", "invalid"))
        else:
            out_st["className"] = cn
    out_net["storage"] = out_st

    rf = network.get("replicationFactor")
    if rf is None:
        out_net["replicationFactor"] = default_replication(instances)
    elif not is_int(rf):
        errors.append(err("spec.network.replicationFactor",
                          "replicationFactor must be a positive integer, got %r" % (rf,), "invalid"))
    elif rf < 1:
        errors.append(err("spec.network.replicationFactor",
                          "replicationFactor %d is less than minimum 1" % rf, "invalid"))
    elif is_int(instances) and instances > 0 and rf > instances:
        errors.append(err("spec.network.replicationFactor",
                          "replicationFactor %d exceeds spec.instances %d" % (rf, instances),
                          "invalid"))
    else:
        out_net["replicationFactor"] = rf
    return out_net


# --------------------------------------------- regions / placement / misc

REGION_EXPOSE_TYPES = ("Internal", "DirectPort", "Balancer", "Gateway")
REGION_PROTOCOLS = ("TLSv1.2", "TLSv1.3")
KEY_STORES = ("transportKeyStore", "relayKeyStore", "trustStore")
KEY_STORE_FIELDS = ("secretRef", "alias", "filename")
AFFINITY_TYPES = ("preferred", "required")
AFFINITY_SCOPES = ("node", "zone")
REMOTE_FIELDS = ("name", "url", "credentialRef", "namespace", "clusterRef")
DEFAULT_HEARTBEAT = {"enabled": True, "interval": 10000, "timeout": 30000}


def validate_tags(tags, errors):
    if tags is None:
        return None
    if not isinstance(tags, dict):
        errors.append(err("metadata.tags", "tags must be a map of string to string", "invalid"))
        return None
    out_tags = {}
    for k, v in tags.items():
        if not isinstance(k, str) or not isinstance(v, str):
            errors.append(err("metadata.tags.%s" % k, "tag values must be strings", "invalid"))
            continue
        out_tags[k] = v
    return out_tags


def validate_key_store(store, path, errors):
    if not isinstance(store, dict):
        errors.append(err(path, "%s must be an object" % path.rsplit(".", 1)[1], "invalid"))
        return None
    out_ks = {}
    for f in KEY_STORE_FIELDS:
        v = store.get(f)
        fpath = "%s.%s" % (path, f)
        if is_empty(v):
            errors.append(err(fpath, "%s is required" % fpath, "required"))
        elif not isinstance(v, str):
            errors.append(err(fpath, "%s must be a string" % f, "invalid"))
        else:
            out_ks[f] = v
    return out_ks


def validate_regions(regions, errors, warnings):
    base = "spec.regions"
    if not isinstance(regions, dict):
        errors.append(err(base, "regions must be an object", "invalid"))
        return None
    out_reg = {}
    local = regions.get("local")
    lpath = base + ".local"
    expose_type = None
    if local is None:
        errors.append(err(lpath, "spec.regions.local is required", "required"))
    elif not isinstance(local, dict):
        errors.append(err(lpath, "local must be an object", "invalid"))
    else:
        out_local = {}
        lname = local.get("name")
        if is_empty(lname):
            errors.append(err(lpath + ".name", "spec.regions.local.name is required", "required"))
        elif not isinstance(lname, str):
            errors.append(err(lpath + ".name", "local name must be a non-empty string",
                              "invalid"))
        else:
            out_local["name"] = lname
        expose = local.get("expose")
        tpath = lpath + ".expose.type"
        if expose is not None and not isinstance(expose, dict):
            errors.append(err(lpath + ".expose", "expose must be an object", "invalid"))
        else:
            et = (expose or {}).get("type")
            if is_empty(et):
                errors.append(err(tpath, "spec.regions.local.expose.type is required",
                                  "required"))
            elif et not in REGION_EXPOSE_TYPES:
                errors.append(err(tpath, "expose type must be one of %s; got %r"
                                  % (", ".join('"%s"' % x for x in REGION_EXPOSE_TYPES), et),
                                  "invalid"))
            else:
                expose_type = et
                out_expose = dict(expose)
                out_expose["type"] = et
                out_local["expose"] = out_expose
        if "maxRelayNodes" in local:
            mrn = local["maxRelayNodes"]
            if not is_int(mrn) or mrn <= 0:
                errors.append(err(lpath + ".maxRelayNodes",
                                  "maxRelayNodes must be an integer greater than 0, got %r"
                                  % (mrn,), "invalid"))
            else:
                out_local["maxRelayNodes"] = mrn

        # encryption
        enc = local.get("encryption")
        epath = lpath + ".encryption"
        if enc is not None:
            if not isinstance(enc, dict):
                errors.append(err(epath, "encryption must be an object", "invalid"))
            else:
                out_enc = {}
                proto = enc.get("protocol")
                if proto is None:
                    out_enc["protocol"] = "TLSv1.3"
                elif proto not in REGION_PROTOCOLS:
                    errors.append(err(epath + ".protocol", "protocol must be one of %s; got %r"
                                      % (", ".join('"%s"' % x for x in REGION_PROTOCOLS), proto),
                                      "invalid"))
                else:
                    out_enc["protocol"] = proto
                for store in KEY_STORES:
                    sv = enc.get(store)
                    spath = "%s.%s" % (epath, store)
                    if sv is None:
                        if store == "transportKeyStore" and expose_type == "Gateway":
                            errors.append(err(spath, "transportKeyStore is required when "
                                              "expose type is \"Gateway\"", "required"))
                        elif store == "trustStore" and warnings is not None:
                            warnings.append({"field": spath,
                                             "message": "trustStore is not set; remote region "
                                                        "certificates will not be verified"})
                        continue
                    ks = validate_key_store(sv, spath, errors)
                    if ks is not None:
                        out_enc[store] = ks
                out_local["encryption"] = out_enc
        elif expose_type == "Gateway":
            errors.append(err(epath + ".transportKeyStore",
                              "transportKeyStore is required when expose type is \"Gateway\"",
                              "required"))

        # discovery
        disc = local.get("discovery")
        dpath = lpath + ".discovery"
        out_disc = {"type": "relay", "heartbeat": dict(DEFAULT_HEARTBEAT)}
        if disc is not None:
            if not isinstance(disc, dict):
                errors.append(err(dpath, "discovery must be an object", "invalid"))
            else:
                dt = disc.get("type")
                if dt is not None and dt != "relay":
                    errors.append(err(dpath + ".type", "discovery type must be \"relay\"; got %r"
                                      % (dt,), "invalid"))
                hb = disc.get("heartbeat")
                hpath = dpath + ".heartbeat"
                if hb is not None:
                    if not isinstance(hb, dict):
                        errors.append(err(hpath, "heartbeat must be an object", "invalid"))
                    else:
                        out_hb = out_disc["heartbeat"]
                        ok = True
                        en = hb.get("enabled")
                        if en is not None:
                            if not isinstance(en, bool):
                                errors.append(err(hpath + ".enabled", "enabled must be a boolean",
                                                  "invalid"))
                            else:
                                out_hb["enabled"] = en
                        for f in ("interval", "timeout"):
                            v = hb.get(f)
                            if v is None:
                                continue
                            if not is_int(v) or v <= 0:
                                errors.append(err("%s.%s" % (hpath, f),
                                                  "%s must be a positive integer" % f, "invalid"))
                                ok = False
                            else:
                                out_hb[f] = v
                        if ok and out_hb["interval"] >= out_hb["timeout"]:
                            errors.append(err(hpath, "heartbeat interval (%d) must be less than "
                                              "timeout (%d)" % (out_hb["interval"],
                                                                out_hb["timeout"]), "invalid"))
        out_local["discovery"] = out_disc
        out_reg["local"] = out_local

    remotes = regions.get("remotes")
    rpath = base + ".remotes"
    if remotes is not None:
        if not isinstance(remotes, list):
            errors.append(err(rpath, "remotes must be an array", "invalid"))
        else:
            out_remotes = []
            seen = set()
            for i, rem in enumerate(remotes):
                ipath = "%s[%d]" % (rpath, i)
                if not isinstance(rem, dict):
                    errors.append(err(ipath, "remote must be an object", "invalid"))
                    continue
                out_rem = {}
                for f in REMOTE_FIELDS:
                    v = rem.get(f)
                    fpath = "%s.%s" % (ipath, f)
                    if f in ("name", "url") and is_empty(v):
                        errors.append(err(fpath, "%s is required" % fpath, "required"))
                        continue
                    if v is None:
                        continue
                    if not isinstance(v, str):
                        errors.append(err(fpath, "%s must be a string" % f, "invalid"))
                        continue
                    out_rem[f] = v
                rname = out_rem.get("name")
                if rname is not None:
                    if rname in seen:
                        errors.append(err(ipath + ".name", "duplicate remote name %r" % rname,
                                          "duplicate"))
                    seen.add(rname)
                out_remotes.append(out_rem)
            out_reg["remotes"] = out_remotes
    return out_reg


def validate_placement(placement, errors):
    out_aff = {"type": "preferred", "scope": "node"}
    if placement is not None and not isinstance(placement, dict):
        errors.append(err("spec.placement", "placement must be an object", "invalid"))
        placement = None
    aff = (placement or {}).get("affinity")
    if aff is not None and not isinstance(aff, dict):
        errors.append(err("spec.placement.affinity", "affinity must be an object", "invalid"))
        aff = None
    aff = aff or {}
    for f, allowed in (("type", AFFINITY_TYPES), ("scope", AFFINITY_SCOPES)):
        v = aff.get(f)
        if v is None:
            continue
        if v not in allowed:
            errors.append(err("spec.placement.affinity.%s" % f, "affinity %s must be one of %s; "
                              "got %r" % (f, ", ".join('"%s"' % x for x in allowed), v),
                              "invalid"))
        else:
            out_aff[f] = v
    return {"affinity": out_aff}


def validate_extensions(exts, errors):
    if not isinstance(exts, list):
        errors.append(err("spec.extensions", "extensions must be an array", "invalid"))
        return None
    out_exts = []
    for i, e in enumerate(exts):
        ipath = "spec.extensions[%d]" % i
        if not isinstance(e, dict):
            errors.append(err(ipath, "extension must be an object", "invalid"))
            continue
        has_url = e.get("url") is not None
        has_art = e.get("artifact") is not None
        if has_url == has_art:
            errors.append(err(ipath, "exactly one of 'url' or 'artifact' must be set", "invalid"))
            continue
        out_e = {}
        ok = True
        for f in ("url", "artifact", "integrity"):
            v = e.get(f)
            if v is None:
                continue
            if not isinstance(v, str):
                errors.append(err("%s.%s" % (ipath, f), "%s must be a string" % f, "invalid"))
                ok = False
            else:
                out_e[f] = v
        if ok:
            out_exts.append(out_e)
    return out_exts


def _label_list(value):
    return [x.strip() for x in value.split(",") if x.strip() != ""]


def telemetry_probe(resource):
    tags = resource.get("metadata", {}).get("tags") or {}
    if tags.get("mesh.io/telemetry") == "false":
        return {"enabled": False}
    probe = {"enabled": True}
    labels = {}
    for cat in ("targetLabels", "probeTargetLabels", "instanceLabels"):
        v = tags.get("mesh.io/" + cat)
        if isinstance(v, str):
            labels[cat] = _label_list(v)
    if labels:
        probe["labels"] = labels
    return probe


REGION_CONDITIONS = ("DiscoveryRelayReady", "RegionViewFormed")


def sync_region_conditions(resource):
    status = resource.setdefault("status", {})
    if resource.get("spec", {}).get("regions") is not None:
        for ctype in REGION_CONDITIONS:
            if not has_condition(status, ctype):
                set_condition(status, cond(ctype, False, ""))
    else:
        for ctype in REGION_CONDITIONS:
            clear_condition(status, ctype)
    status["conditions"] = sorted(status.get("conditions", []), key=lambda x: x["type"])


# ----------------------------------------------------------------- status

def cond(ctype, status=True, message=""):
    return {"type": ctype, "status": "True" if status else "False", "message": message}


def set_condition(status, c):
    conds = [x for x in status.get("conditions", []) if x.get("type") != c["type"]]
    conds.append(c)
    status["conditions"] = sorted(conds, key=lambda x: x["type"])


def clear_condition(status, ctype):
    status["conditions"] = [x for x in status.get("conditions", []) if x.get("type") != ctype]


def has_condition(status, ctype):
    return any(c.get("type") == ctype for c in status.get("conditions", []))


def initial_status(instances):
    return {
        "conditions": [cond("Healthy"), cond("PrechecksPassed")],
        "instances": {"ready": instances, "starting": 0, "stopped": 0},
        "stable": True,
        "state": "Running" if instances > 0 else "Stopped",
    }


def settle(resource):
    """Complete transient transitions. Returns True if anything changed."""
    status = resource.setdefault("status", {})
    changed = False
    inst = status.setdefault("instances", {"ready": 0, "starting": 0, "stopped": 0})
    if has_condition(status, "Scaling"):
        clear_condition(status, "Scaling")
        changed = True
    if inst.get("starting", 0):
        inst["ready"] = inst.get("ready", 0) + inst["starting"]
        inst["starting"] = 0
        changed = True
    stable = compute_stable(status)
    if status.get("stable") != stable:
        status["stable"] = stable
        changed = True
    return changed


def cond_status(status, ctype):
    for c in status.get("conditions", []):
        if c.get("type") == ctype:
            return c.get("status")
    return None


def compute_stable(status):
    if cond_status(status, "Healthy") != "True":
        return False
    if cond_status(status, "PrechecksPassed") != "True":
        return False
    for ctype in ("GracefulShutdown", "Scaling", "Migration"):
        if cond_status(status, ctype) not in (None, "False"):
            return False
    if status.get("instances", {}).get("starting", 0):
        return False
    return True


def sorted_warnings(warnings):
    return sorted(warnings, key=lambda w: (w["field"], w["message"]))


def out_resource(rendered, warnings=None):
    if warnings:
        rendered["warnings"] = sorted_warnings(warnings)
    out(rendered)


def render(resource):
    r = json.loads(json.dumps(resource))
    st = r.get("spec", {}).get("network", {}).get("storage")
    if isinstance(st, dict) and st.get("ephemeral"):
        r["spec"]["network"]["storage"] = {"ephemeral": True}
    status = dict(r.get("status", {}))
    status.pop("connectionDetails", None)
    status.pop("managementConnectionDetails", None)
    cd = connection_details(r)
    if cd is not None:
        status["connectionDetails"] = cd
    md = management_details(r)
    if md is not None:
        status["managementConnectionDetails"] = md
    status["telemetryProbe"] = telemetry_probe(r)
    spec = r.setdefault("spec", {})
    if "placement" not in spec:
        spec["placement"] = validate_placement(None, [])
    order = ["conditions", "configRefresh", "connectionDetails", "desiredInstancesOnResume",
             "instances", "managementConnectionDetails", "migration", "stable", "state",
             "telemetryProbe"]
    r["status"] = {k: status[k] for k in order if k in status}
    mig = r["status"].get("migration")
    if isinstance(mig, dict):
        r["status"]["migration"] = {k: mig[k] for k in ("sourceRuntime", "stage", "targetRuntime")
                                    if k in mig}
    return r


def deep_merge(base, patch):
    if not isinstance(base, dict) or not isinstance(patch, dict):
        return patch
    result = dict(base)
    for k, v in patch.items():
        if v is None:
            continue
        if isinstance(v, dict) and isinstance(result.get(k), dict):
            result[k] = deep_merge(result[k], v)
        else:
            result[k] = v
    return result


def merge_keep_nulls(base, patch):
    """Deep merge where an explicit null in the patch is kept (validators decide)."""
    result = dict(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(result.get(k), dict):
            result[k] = merge_keep_nulls(result[k], v)
        else:
            result[k] = v
    return result


def merge_nulls_delete(base, patch):
    """Deep merge where an explicit null in the patch removes the stored key."""
    result = dict(base)
    for k, v in patch.items():
        if v is None:
            result.pop(k, None)
        elif isinstance(v, dict) and isinstance(result.get(k), dict):
            result[k] = merge_nulls_delete(result[k], v)
        else:
            result[k] = v
    return result


# --------------------------------------------------------------- commands

def read_doc(args, verb):
    """Return (doc, None) or (None, exit_code)."""
    path = None
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-f", "--filename", "--file"):
            if i + 1 >= len(args):
                return None, fail([err("", "flag %s requires a file path" % a, "parse")])
            path = args[i + 1]
            i += 2
            continue
        if a.startswith("--filename=") or a.startswith("--file="):
            path = a.split("=", 1)[1]
        elif a.startswith("-f") and len(a) > 2:
            path = a[2:]
        i += 1
    if not path:
        return None, fail([err("", "%s requires -f <path>" % verb, "parse")])
    try:
        import yaml
    except ImportError:
        return None, fail([err("", "PyYAML is not installed", "parse")])
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as e:
        return None, fail([err("", "cannot read file %s: %s" % (path, e), "parse")])
    try:
        doc = yaml.safe_load(text)
    except Exception as e:  # yaml.YAMLError and friends
        return None, fail([err("", "cannot parse YAML: %s" % str(e).replace("\n", " "), "parse")])
    if not isinstance(doc, dict):
        return None, fail([err("", "YAML document must be a mapping", "parse")])
    return doc, None


def cmd_create(args):
    doc, code = read_doc(args, "create")
    if doc is None:
        return code
    warnings = []
    resource, errors = validate(doc, warnings=warnings)
    if errors:
        return fail(errors, sort=True)
    state = load_state()
    name = resource["metadata"]["name"]
    if name in state["meshes"]:
        return fail([err("metadata.name", "mesh %r already exists" % name, "duplicate")])
    resource["status"] = initial_status(resource["spec"]["instances"])
    sync_region_conditions(resource)
    state["meshes"][name] = resource
    save_state(state)
    out_resource(render(resource), warnings)
    return 0


def cmd_update(args):
    doc, code = read_doc(args, "update")
    if doc is None:
        return code
    metadata = doc.get("metadata")
    name = metadata.get("name") if isinstance(metadata, dict) else None
    if not isinstance(name, str) or is_empty(name):
        return fail([err("metadata.name", "metadata.name is required", "required")])
    state = load_state()
    stored = state["meshes"].get(name)
    if stored is None:
        return fail([err("metadata.name", "mesh %r not found" % name, "not_found")])

    patch = doc.get("spec")
    if patch is None:
        patch = {}
    if not isinstance(patch, dict):
        return fail([err("spec", "spec must be an object", "invalid")])
    patch = json.loads(json.dumps(patch))

    # Complete any pending transient transition before applying the update.
    stored = json.loads(json.dumps(stored))
    if "status" not in stored:
        stored["status"] = initial_status(stored["spec"].get("instances", 1))
    settle(stored)

    errors = []
    old_spec = stored["spec"]
    old_status = stored["status"]
    old_count = old_spec.get("instances", 1)
    stopped = old_count == 0 and has_condition(old_status, "GracefulShutdown")

    # Resume: when stopped, an omitted (or null) spec.instances means "resume
    # with the stored desiredInstancesOnResume". An explicit 0 keeps the mesh
    # stopped (graceful shutdown persists).
    if stopped and patch.get("instances") is None:
        target = old_status.get("desiredInstancesOnResume")
        patch["instances"] = target if is_int(target) and target > 0 else 1

    # Immutable storage size
    old_size = old_spec.get("network", {}).get("storage", {}).get("size")
    p_net = patch.get("network")
    if isinstance(p_net, dict) and isinstance(p_net.get("storage"), dict):
        new_size = p_net["storage"].get("size")
        if new_size is not None and old_size is not None:
            nv = parse_quantity(new_size, "memory")
            if nv is None or nv != parse_quantity(old_size, "memory"):
                errors.append(err("spec.network.storage.size",
                                  "field 'spec.network.storage.size' is immutable after creation",
                                  "immutable"))
            # Keep the stored value; avoid a duplicate format error on the same field.
            del p_net["storage"]["size"]

    # Immutable management endpoint flag
    p_mgmt = patch.get("management")
    if isinstance(p_mgmt, dict) and p_mgmt.get("enabled") is not None:
        old_enabled = (old_spec.get("management") or {}).get("enabled", False)
        if p_mgmt["enabled"] != old_enabled:
            errors.append(err("spec.management.enabled",
                              "field 'spec.management.enabled' is immutable after creation",
                              "immutable"))
            del p_mgmt["enabled"]

    p_acc = patch.get("access")
    has_exp = "exposure" in patch
    p_exp = patch.get("exposure")
    merged_spec = deep_merge(old_spec, patch)
    if has_exp:
        old_exp = old_spec.get("exposure")
        if p_exp is None:
            merged_spec.pop("exposure", None)
        elif isinstance(p_exp, dict) and isinstance(old_exp, dict):
            base_exp = dict(old_exp)
            if (p_exp.get("type") not in (None, old_exp.get("type"))
                    and base_exp.get("port") == DEFAULT_EXPOSURE_PORT):
                # A defaulted port is not user-set state; don't carry it over.
                base_exp.pop("port", None)
            merged_spec["exposure"] = merge_nulls_delete(base_exp, p_exp)
        else:
            merged_spec["exposure"] = p_exp
    if isinstance(p_acc, dict) and isinstance(old_spec.get("access"), dict):
        merged_spec["access"] = merge_nulls_delete(old_spec["access"], p_acc)
    p_reg = patch.get("regions")
    if isinstance(p_reg, dict) and isinstance(old_spec.get("regions"), dict):
        merged_spec["regions"] = merge_keep_nulls(old_spec["regions"], p_reg)
    for key in ("regions", "configBundleRef", "extensions"):
        if key in patch and patch[key] is None:
            merged_spec.pop(key, None)
    p_place = patch.get("placement")
    if isinstance(p_place, dict) and isinstance(old_spec.get("placement"), dict):
        merged_spec["placement"] = merge_nulls_delete(old_spec["placement"], p_place)

    meta = {"name": name}
    old_tags = (stored.get("metadata") or {}).get("tags")
    new_tags = old_tags
    if isinstance(metadata, dict) and "tags" in metadata:
        p_tags = metadata["tags"]
        if p_tags is None:
            new_tags = None
        elif isinstance(p_tags, dict) and isinstance(old_tags, dict):
            new_tags = merge_nulls_delete(old_tags, p_tags)
        else:
            new_tags = p_tags
    if new_tags is not None:
        meta["tags"] = new_tags
    warnings = []
    resource, verrs = validate({"metadata": meta, "spec": merged_spec}, mode="update",
                               warnings=warnings)
    errors.extend(verrs)
    old_cbr = old_spec.get("configBundleRef")
    new_cbr = resource["spec"].get("configBundleRef")
    config_refresh = None
    if old_cbr != new_cbr:
        config_refresh = {"currentRef": new_cbr, "pending": True, "previousRef": old_cbr}

    # Runtime version changes / migrations
    old_rt = old_spec.get("runtime")
    old_strategy = (old_spec.get("migration") or {}).get("strategy", "FullStop")
    raw_rt = merged_spec.get("runtime")
    raw_mig = merged_spec.get("migration")
    raw_strategy = raw_mig.get("strategy") if isinstance(raw_mig, dict) else None
    if raw_strategy is None:
        raw_strategy = "FullStop"
    new_rt = resource["spec"].get("runtime")
    new_strategy = resource["spec"].get("migration", {}).get("strategy", "FullStop")
    active = old_status.get("migration") if has_condition(old_status, "Migration") else None
    start_migration = False
    rollback = False
    if active:
        if raw_strategy != old_strategy:
            errors.append(err("spec.migration.strategy",
                              "cannot change migration strategy while a migration is in progress",
                              "invalid"))
        if raw_rt != old_rt:
            if (old_strategy == "LiveMigration" and raw_strategy == old_strategy
                    and raw_rt == active.get("sourceRuntime")):
                rollback = True
            else:
                errors.append(err("spec.runtime",
                                  "cannot change runtime version while a migration is in progress",
                                  "invalid"))
    elif old_rt is not None and new_rt is not None and new_rt != old_rt \
            and old_rt in RUNTIME_CATALOG:
        cur, tgt = vtuple(old_rt), vtuple(new_rt)
        if tgt < cur:
            errors.append(err("spec.runtime", "version downgrade from '%s' to '%s' is not allowed"
                              % (old_rt, new_rt), "invalid"))
        if new_strategy == "RollingPatch":
            if cur[:2] != tgt[:2]:
                errors.append(err("spec.runtime",
                                  "RollingPatch strategy requires source and target to share the "
                                  "same major and minor version; got '%s' to '%s'"
                                  % (old_rt, new_rt), "invalid"))
            if tgt[0] < 4:
                errors.append(err("spec.runtime",
                                  "RollingPatch strategy requires target major version 4 or "
                                  "higher; got '%s'" % new_rt, "invalid"))
        start_migration = True
    if errors:
        return fail(errors, sort=True)

    new_spec = resource["spec"]
    status = old_status
    if rollback:
        clear_condition(status, "Migration")
        status.pop("migration", None)
    elif start_migration:
        set_condition(status, cond("Migration", True, ""))
        status["migration"] = {"sourceRuntime": old_rt, "stage": STAGES[new_strategy][0],
                               "targetRuntime": new_rt}
    new_count = new_spec["instances"]
    if old_count != new_count:
        if stopped and new_count > 0:
            clear_condition(status, "GracefulShutdown")
            status.pop("desiredInstancesOnResume", None)
            status["instances"] = {"ready": 0, "starting": new_count, "stopped": 0}
            status["stable"] = False
        elif new_count == 0:
            set_condition(status, cond("GracefulShutdown"))
            status["desiredInstancesOnResume"] = old_count
            status["instances"] = {"ready": 0, "starting": 0, "stopped": old_count}
            status["stable"] = False
        elif new_count > old_count:
            set_condition(status, cond("Scaling", True,
                                       "scaling up from %d to %d instances" % (old_count, new_count)))
            status["instances"] = {"ready": old_count, "starting": new_count - old_count,
                                   "stopped": 0}
            status["stable"] = False
        else:
            set_condition(status, cond("Scaling", True,
                                       "scaling down from %d to %d instances" % (old_count, new_count)))
            status["instances"] = {"ready": new_count, "starting": 0, "stopped": 0}
            status["stable"] = False
    status["state"] = "Running" if new_count > 0 else "Stopped"
    status["stable"] = compute_stable(status)
    resource["status"] = status
    sync_region_conditions(resource)
    status["stable"] = compute_stable(status)
    state["meshes"][name] = resource
    save_state(state)
    rendered = render(resource)
    if config_refresh is not None:
        rendered["status"]["configRefresh"] = config_refresh
        rendered["status"] = dict(sorted(rendered["status"].items()))
    out_resource(rendered, warnings)
    return 0


def cmd_migrate(args):
    name = _need_name(args)
    if name is None:
        return fail([err("metadata.name", "mesh name is required", "required")])
    state = load_state()
    r = state["meshes"].get(name)
    if r is None:
        return fail([err("metadata.name", "mesh %r not found" % name, "not_found")])
    if "status" not in r:
        r["status"] = initial_status(r.get("spec", {}).get("instances", 1))
    settle(r)
    status = r["status"]
    mig = status.get("migration")
    if not has_condition(status, "Migration") or not isinstance(mig, dict):
        return fail([err("status.migration", "no active migration for mesh '%s'" % name,
                         "invalid")])
    strategy = r.get("spec", {}).get("migration", {}).get("strategy", "FullStop")
    stages = STAGES.get(strategy, ["Migrate"])
    stage = mig.get("stage")
    idx = stages.index(stage) if stage in stages else len(stages) - 1
    if idx >= len(stages) - 1:
        clear_condition(status, "Migration")
        status.pop("migration", None)
    else:
        mig["stage"] = stages[idx + 1]
    status["stable"] = compute_stable(status)
    save_state(state)
    out(render(r))
    return 0


def cmd_list(args):
    state = load_state()
    items = [
        {"name": n, "status": {"state": r.get("status", {}).get("state", "Running")}}
        for n, r in sorted(state["meshes"].items(), key=lambda kv: kv[0])
    ]
    out(items)
    return 0


def _need_name(args):
    if not args or args[0] == "":
        return None
    return args[0]


def cmd_describe(args):
    name = _need_name(args)
    if name is None:
        return fail([err("metadata.name", "mesh name is required", "required")])
    state = load_state()
    r = state["meshes"].get(name)
    if r is None:
        return fail([err("metadata.name", "mesh %r not found" % name, "not_found")])
    changed = False
    if "status" not in r:
        r["status"] = initial_status(r.get("spec", {}).get("instances", 1))
        changed = True
    if settle(r) or changed:
        save_state(state)
    out(render(r))
    return 0


def cmd_shell(args):
    name = _need_name(args)
    if name is None:
        return fail([err("metadata.name", "mesh name is required", "required")])
    state = load_state()
    r = state["meshes"].get(name)
    if r is None:
        return fail([err("metadata.name", "mesh %r not found" % name, "not_found")])
    cd = connection_details(r)
    if cd is None:
        return fail([err("spec.exposure", "mesh '%s' has no exposure configured" % name,
                         "invalid")])
    out(cd)
    return 0


def cmd_delete(args):
    name = _need_name(args)
    if name is None:
        return fail([err("metadata.name", "mesh name is required", "required")])
    state = load_state()
    if name not in state["meshes"]:
        return fail([err("metadata.name", "mesh %r not found" % name, "not_found")])
    deps = sorted(v for v, r in state.get("vaults", {}).items()
                  if r.get("spec", {}).get("meshRef") == name)
    if deps:
        return fail([err("metadata.name",
                         "mesh %r cannot be deleted: referenced by vault(s) %s"
                         % (name, ", ".join(repr(d) for d in deps)), "conflict")])
    del state["meshes"][name]
    save_state(state)
    out({"message": "mesh %r deleted" % name, "metadata": {"name": name}})
    return 0


COMMANDS = {
    "create": cmd_create,
    "list": cmd_list,
    "describe": cmd_describe,
    "delete": cmd_delete,
    "update": cmd_update,
    "migrate": cmd_migrate,
    "shell": cmd_shell,
}


# ------------------------------------------------------------------ vaults

UPDATE_POLICIES = ("retain", "recreate")


def validate_vault(doc):
    """Validate a vault document. Returns (resource, errors)."""
    errors = []
    metadata = doc.get("metadata")
    if metadata is not None and not isinstance(metadata, dict):
        errors.append(err("metadata", "metadata must be an object", "invalid"))
        metadata = {}
    metadata = metadata or {}
    name = None
    raw_name = metadata.get("name")
    if is_empty(raw_name):
        errors.append(err("metadata.name", "metadata.name is required", "required"))
    elif not isinstance(raw_name, str) or not NAME_RE.match(raw_name):
        errors.append(err("metadata.name",
                          "metadata.name must match ^[a-z0-9][a-z0-9-]*[a-z0-9]$", "invalid"))
    else:
        name = raw_name

    spec = doc.get("spec")
    if spec is None:
        spec = {}
    if not isinstance(spec, dict):
        errors.append(err("spec", "spec must be an object", "invalid"))
        spec = {}
    out_spec = {}

    mesh_ref = spec.get("meshRef")
    if is_empty(mesh_ref):
        errors.append(err("spec.meshRef", "spec.meshRef is required", "required"))
    elif not isinstance(mesh_ref, str):
        errors.append(err("spec.meshRef", "spec.meshRef must be a string", "invalid"))
    else:
        out_spec["meshRef"] = mesh_ref

    vname = spec.get("vaultName")
    if vname is None:
        if name is not None:
            out_spec["vaultName"] = name
    elif not isinstance(vname, str) or vname.strip() == "":
        errors.append(err("spec.vaultName", "spec.vaultName must be a non-empty string", "invalid"))
    else:
        out_spec["vaultName"] = vname

    policy = spec.get("updatePolicy")
    if policy is None:
        out_spec["updatePolicy"] = "retain"
    elif policy not in UPDATE_POLICIES:
        errors.append(err("spec.updatePolicy",
                          "updatePolicy must be one of \"retain\", \"recreate\"; got %r" % (policy,),
                          "invalid"))
    else:
        out_spec["updatePolicy"] = policy

    tmpl = spec.get("template")
    tref = spec.get("templateRef")
    if tmpl is not None:
        if not isinstance(tmpl, str):
            errors.append(err("spec.template", "spec.template must be a string", "invalid"))
        else:
            out_spec["template"] = tmpl
    if tref is not None:
        if not isinstance(tref, str):
            errors.append(err("spec.templateRef", "spec.templateRef must be a string", "invalid"))
        else:
            out_spec["templateRef"] = tref
    if tmpl is not None and tref is not None:
        errors.append(err("spec.template",
                          "spec.template and spec.templateRef are mutually exclusive; set at most one",
                          "invalid"))

    return {"metadata": {"name": name}, "spec": out_spec}, errors


def vault_cross_checks(state, resource, self_name=None):
    errors = []
    spec = resource["spec"]
    mesh_ref = spec.get("meshRef")
    if mesh_ref is not None and mesh_ref not in state["meshes"]:
        errors.append(err("spec.meshRef", "mesh %r referenced by spec.meshRef does not exist"
                          % mesh_ref, "invalid"))
    vname = spec.get("vaultName")
    if mesh_ref is not None and vname is not None:
        for other, r in state["vaults"].items():
            if other == self_name:
                continue
            ospec = r.get("spec", {})
            if ospec.get("meshRef") == mesh_ref and ospec.get("vaultName") == vname:
                errors.append(err("spec.vaultName",
                                  "vault %r already exists in mesh %r (defined by vault %r)"
                                  % (vname, mesh_ref, other), "duplicate"))
                break
    return errors


def vault_status(state, resource):
    mesh = state["meshes"].get(resource.get("spec", {}).get("meshRef"))
    mst = mesh.get("status", {}) if mesh else {}
    ready = (bool(mesh) and not has_condition(mst, "GracefulShutdown")
             and not has_condition(mst, "Scaling"))
    return {
        "conditions": [{"message": "", "status": "True" if ready else "False", "type": "Ready"}],
        "state": "Ready" if ready else "Pending",
    }


def render_vault(resource):
    r = json.loads(json.dumps(resource))
    spec = r.get("spec", {})
    order = ["meshRef", "vaultName", "updatePolicy", "template", "templateRef"]
    r["spec"] = {k: spec[k] for k in order if k in spec}
    return {"metadata": r.get("metadata", {}), "spec": r["spec"], "status": r.get("status", {})}


def vault_create(args):
    doc, code = read_doc(args, "vault create")
    if doc is None:
        return code
    resource, errors = validate_vault(doc)
    state = load_state()
    name = resource["metadata"]["name"]
    if name is not None and name in state["vaults"]:
        errors.append(err("metadata.name", "vault %r already exists" % name, "duplicate"))
    errors.extend(vault_cross_checks(state, resource))
    if errors:
        return fail(errors, sort=True)
    resource["status"] = vault_status(state, resource)
    state["vaults"][name] = resource
    save_state(state)
    out(render_vault(resource))
    return 0


def vault_update(args):
    doc, code = read_doc(args, "vault update")
    if doc is None:
        return code
    metadata = doc.get("metadata")
    name = metadata.get("name") if isinstance(metadata, dict) else None
    if not isinstance(name, str) or is_empty(name):
        return fail([err("metadata.name", "metadata.name is required", "required")])
    state = load_state()
    stored = state["vaults"].get(name)
    if stored is None:
        return fail([err("metadata.name", "vault %r not found" % name, "not_found")])
    patch = doc.get("spec")
    if patch is None:
        patch = {}
    if not isinstance(patch, dict):
        return fail([err("spec", "spec must be an object", "invalid")])

    errors = []
    old_spec = stored.get("spec", {})
    for field in ("meshRef", "vaultName"):
        if field in patch and patch[field] is not None and patch[field] != old_spec.get(field):
            errors.append(err("spec." + field,
                              "field 'spec.%s' is immutable after creation" % field, "immutable"))
    merged = dict(old_spec)
    for k, v in patch.items():
        if k in ("meshRef", "vaultName"):
            # Immutable: keep the stored value (a change is reported above).
            if v is not None and k not in old_spec:
                merged[k] = v
            continue
        if v is None:
            merged.pop(k, None)
        else:
            merged[k] = v
    resource, verrs = validate_vault({"metadata": {"name": name}, "spec": merged})
    errors.extend(verrs)
    errors.extend(vault_cross_checks(state, resource, self_name=name))
    req_ref = patch.get("meshRef")
    if (isinstance(req_ref, str) and not is_empty(req_ref)
            and req_ref != old_spec.get("meshRef") and req_ref not in state["meshes"]):
        errors.append(err("spec.meshRef", "mesh %r referenced by spec.meshRef does not exist"
                          % req_ref, "invalid"))
    if errors:
        return fail(errors, sort=True)
    resource["status"] = vault_status(state, resource)
    state["vaults"][name] = resource
    save_state(state)
    out(render_vault(resource))
    return 0


def vault_list(args):
    state = load_state()
    changed = False
    for r in state["vaults"].values():
        st = vault_status(state, r)
        if r.get("status") != st:
            r["status"] = st
            changed = True
    if changed:
        save_state(state)
    items = [
        {"name": n, "status": {"state": vault_status(state, r)["state"]}}
        for n, r in sorted(state["vaults"].items(), key=lambda kv: kv[0])
    ]
    out(items)
    return 0


def vault_describe(args):
    name = _need_name(args)
    if name is None:
        return fail([err("metadata.name", "vault name is required", "required")])
    state = load_state()
    r = state["vaults"].get(name)
    if r is None:
        return fail([err("metadata.name", "vault %r not found" % name, "not_found")])
    changed = False
    status = vault_status(state, r)
    if r.get("status") != status:
        r["status"] = status
        changed = True
    if changed:
        save_state(state)
    out(render_vault(r))
    return 0


def vault_delete(args):
    name = _need_name(args)
    if name is None:
        return fail([err("metadata.name", "vault name is required", "required")])
    state = load_state()
    if name not in state["vaults"]:
        return fail([err("metadata.name", "vault %r not found" % name, "not_found")])
    del state["vaults"][name]
    save_state(state)
    out({"message": "vault %r deleted" % name, "metadata": {"name": name}})
    return 0


VAULT_COMMANDS = {
    "create": vault_create,
    "list": vault_list,
    "describe": vault_describe,
    "delete": vault_delete,
    "update": vault_update,
}


# ------------------------------------------------------ one-shot operations

SCOPE_KEYS = ("stores", "blueprints", "tallies", "definitions", "procedures")
ONESHOT_STORE = {"task": "tasks", "snapshot": "snapshots", "recovery": "recoveries"}
MISSING = object()


def validate_name(doc, errors):
    metadata = doc.get("metadata")
    if metadata is not None and not isinstance(metadata, dict):
        errors.append(err("metadata", "metadata must be an object", "invalid"))
        metadata = {}
    metadata = metadata or {}
    raw_name = metadata.get("name")
    if is_empty(raw_name):
        errors.append(err("metadata.name", "metadata.name is required", "required"))
    elif not isinstance(raw_name, str) or not NAME_RE.match(raw_name):
        errors.append(err("metadata.name",
                          "metadata.name must match ^[a-z0-9][a-z0-9-]*[a-z0-9]$", "invalid"))
    else:
        return raw_name
    return None


def check_mesh_ref(state, spec, out_spec, errors):
    ref = spec.get("meshRef")
    if is_empty(ref) or not isinstance(ref, str):
        errors.append(err("spec.meshRef", "spec.meshRef is required and must reference an "
                          "existing mesh", "invalid"))
    elif ref not in state["meshes"]:
        errors.append(err("spec.meshRef", "mesh %r referenced by spec.meshRef does not exist"
                          % ref, "invalid"))
    else:
        out_spec["meshRef"] = ref
    return out_spec.get("meshRef")


def validate_scope(spec, out_spec, errors):
    scope = spec.get("scope")
    if scope is None:
        return
    if not isinstance(scope, dict):
        errors.append(err("spec.scope", "scope must be an object", "invalid"))
        return
    out_scope = {}
    for k, v in scope.items():
        path = "spec.scope.%s" % k
        if k not in SCOPE_KEYS:
            errors.append(err(path, "unknown scope key %r; allowed keys: %s"
                              % (k, ", ".join(SCOPE_KEYS)), "invalid"))
            continue
        if v is None:
            continue
        if not isinstance(v, list):
            errors.append(err(path, "%s must be an array of names" % k, "invalid"))
            continue
        ok = True
        for i, item in enumerate(v):
            if not isinstance(item, str) or item.strip() == "":
                errors.append(err("%s[%d]" % (path, i), "item must be a non-empty string",
                                  "invalid"))
                ok = False
        if ok:
            out_scope[k] = list(v)
    out_spec["scope"] = out_scope


def validate_op_resources(spec, out_spec, errors):
    resources = spec.get("resources")
    if resources is None:
        resources = {}
    if not isinstance(resources, dict):
        errors.append(err("spec.resources", "resources must be an object", "invalid"))
        resources = {}
    out_res = {}
    mem = resources.get("memory")
    if mem is None:
        out_res["memory"] = {"limit": "1Gi", "request": "1Gi"}
    else:
        r = validate_resource("memory", mem, errors)
        if r is not None:
            out_res["memory"] = r
    cpu = resources.get("cpu")
    if cpu is not None:
        r = validate_resource("cpu", cpu, errors)
        if r is not None:
            out_res["cpu"] = r
    out_spec["resources"] = out_res


def get_spec(doc, errors):
    spec = doc.get("spec")
    if spec is None:
        spec = {}
    if not isinstance(spec, dict):
        errors.append(err("spec", "spec must be an object", "invalid"))
        spec = {}
    return spec


def validate_task(state, doc):
    errors = []
    name = validate_name(doc, errors)
    spec = get_spec(doc, errors)
    out_spec = {}
    check_mesh_ref(state, spec, out_spec, errors)
    inline = spec.get("inline")
    bref = spec.get("bundleRef")
    present = [(k, v) for k, v in (("inline", inline), ("bundleRef", bref)) if v is not None]
    valid = (len(present) == 1 and isinstance(present[0][1], str)
             and present[0][1].strip() != "")
    if not valid:
        errors.append(err("spec", "exactly one of 'spec.inline' or 'spec.bundleRef' must be set",
                          "invalid"))
    else:
        out_spec[present[0][0]] = present[0][1]
    return {"metadata": {"name": name}, "spec": out_spec}, errors


def validate_snapshot(state, doc):
    errors = []
    name = validate_name(doc, errors)
    spec = get_spec(doc, errors)
    out_spec = {}
    check_mesh_ref(state, spec, out_spec, errors)
    storage = spec.get("storage")
    if storage is not None:
        if not isinstance(storage, dict):
            errors.append(err("spec.storage", "storage must be an object", "invalid"))
        else:
            out_st = {}
            size = storage.get("size")
            if size is not None:
                if not (isinstance(size, str) or is_int(size)) or \
                        parse_quantity(size, "memory") is None:
                    errors.append(err("spec.storage.size",
                                      "invalid storage size quantity: %r" % (size,), "invalid"))
                else:
                    out_st["size"] = str(size)
            cn = storage.get("className")
            if cn is not None:
                if not isinstance(cn, str) or cn.strip() == "":
                    errors.append(err("spec.storage.className",
                                      "className must be a non-empty string", "invalid"))
                else:
                    out_st["className"] = cn
            out_spec["storage"] = out_st
    validate_scope(spec, out_spec, errors)
    validate_op_resources(spec, out_spec, errors)
    return {"metadata": {"name": name}, "spec": out_spec}, errors


def validate_recovery(state, doc):
    errors = []
    name = validate_name(doc, errors)
    spec = get_spec(doc, errors)
    out_spec = {}
    mesh_ref = check_mesh_ref(state, spec, out_spec, errors)
    sref = spec.get("snapshotRef")
    if is_empty(sref) or not isinstance(sref, str):
        errors.append(err("spec.snapshotRef", "spec.snapshotRef is required and must reference "
                          "an existing snapshot", "invalid"))
    elif sref not in state["snapshots"]:
        errors.append(err("spec.snapshotRef", "snapshot %r referenced by spec.snapshotRef does "
                          "not exist" % sref, "invalid"))
    else:
        snap_mesh = state["snapshots"][sref].get("spec", {}).get("meshRef")
        req_mesh = spec.get("meshRef")
        if isinstance(req_mesh, str) and not is_empty(req_mesh) and snap_mesh != req_mesh:
            errors.append(err("spec.snapshotRef", "snapshot '%s' belongs to mesh '%s', not '%s'"
                              % (sref, snap_mesh, req_mesh), "invalid"))
        else:
            out_spec["snapshotRef"] = sref
    validate_scope(spec, out_spec, errors)
    validate_op_resources(spec, out_spec, errors)
    return {"metadata": {"name": name}, "spec": out_spec}, errors


ONESHOT_VALIDATORS = {"task": validate_task, "snapshot": validate_snapshot,
                      "recovery": validate_recovery}


def render_op(resource):
    r = json.loads(json.dumps(resource))
    status = r.get("status", {})
    out_status = {"state": status.get("state", "Initializing")}
    if out_status["state"] in ("Failed", "Unknown") and status.get("detail"):
        out_status["detail"] = status["detail"]
    if out_status["state"] == "Succeeded" and status.get("storageRef"):
        out_status["storageRef"] = status["storageRef"]
    return {"metadata": r.get("metadata", {}), "spec": r.get("spec", {}), "status": out_status}


def op_create(kind, args):
    doc, code = read_doc(args, "%s create" % kind)
    if doc is None:
        return code
    state = load_state()
    resource, errors = ONESHOT_VALIDATORS[kind](state, doc)
    store = state[ONESHOT_STORE[kind]]
    name = resource["metadata"]["name"]
    if name is not None and name in store:
        errors.append(err("metadata.name", "%s %r already exists" % (kind, name), "duplicate"))
    if errors:
        return fail(errors, sort=True)
    raw_spec = doc.get("spec") if isinstance(doc.get("spec"), dict) else {}
    resource["rawSpec"] = json.loads(json.dumps(raw_spec))
    resource["status"] = {"state": "Initializing"}
    store[name] = resource
    save_state(state)
    out(render_op(resource))
    return 0


def _lookup(node, path):
    for p in path:
        if not isinstance(node, dict) or p not in node:
            return MISSING
        node = node[p]
    return node


def _norm_equal(a, b):
    if a is MISSING or b is MISSING:
        return False
    if a == b:
        return True
    # Tolerate scalar formatting differences (e.g. 2 vs "2").
    if isinstance(a, (str, int)) and isinstance(b, (str, int)) and \
            not isinstance(a, bool) and not isinstance(b, bool):
        return str(a) == str(b)
    return False


def immutability_errors(patch, raw, norm, path, errors):
    for k, v in patch.items():
        p = path + [k]
        fpath = ".".join(["spec"] + p)
        rv = _lookup(raw, p)
        nv = _lookup(norm, p)
        if v is None:
            if rv is not MISSING and rv is not None:
                errors.append(err(fpath, "field '%s' is immutable after creation" % fpath,
                                  "immutable"))
            continue
        if isinstance(v, dict) and (isinstance(rv, dict) or isinstance(nv, dict)):
            immutability_errors(v, raw, norm, p, errors)
            continue
        if _norm_equal(v, rv) or _norm_equal(v, nv):
            continue
        if rv is MISSING and nv is MISSING:
            msg = "field '%s' cannot be added after creation; spec is immutable" % fpath
        else:
            msg = "field '%s' is immutable after creation" % fpath
        errors.append(err(fpath, msg, "immutable"))


def op_update(kind, args):
    doc, code = read_doc(args, "%s update" % kind)
    if doc is None:
        return code
    metadata = doc.get("metadata")
    name = metadata.get("name") if isinstance(metadata, dict) else None
    if not isinstance(name, str) or is_empty(name):
        return fail([err("metadata.name", "metadata.name is required", "required")])
    state = load_state()
    stored = state[ONESHOT_STORE[kind]].get(name)
    if stored is None:
        return fail([err("metadata.name", "%s %r not found" % (kind, name), "not_found")])
    patch = doc.get("spec")
    if patch is None:
        patch = {}
    if not isinstance(patch, dict):
        return fail([err("spec", "spec is immutable after creation", "immutable")])
    errors = []
    immutability_errors(patch, stored.get("rawSpec", {}), stored.get("spec", {}), [], errors)
    if errors:
        return fail(errors, sort=True)
    out(render_op(stored))
    return 0


def op_list(kind, args):
    state = load_state()
    items = [
        {"name": n, "status": {"state": r.get("status", {}).get("state", "Initializing")}}
        for n, r in sorted(state[ONESHOT_STORE[kind]].items(), key=lambda kv: kv[0])
    ]
    out(items)
    return 0


def op_describe(kind, args):
    name = _need_name(args)
    if name is None:
        return fail([err("metadata.name", "%s name is required" % kind, "required")])
    state = load_state()
    r = state[ONESHOT_STORE[kind]].get(name)
    if r is None:
        return fail([err("metadata.name", "%s %r not found" % (kind, name), "not_found")])
    out(render_op(r))
    return 0


def op_delete(kind, args):
    name = _need_name(args)
    if name is None:
        return fail([err("metadata.name", "%s name is required" % kind, "required")])
    state = load_state()
    store = state[ONESHOT_STORE[kind]]
    if name not in store:
        return fail([err("metadata.name", "%s %r not found" % (kind, name), "not_found")])
    if kind == "snapshot":
        deps = sorted(n for n, r in state["recoveries"].items()
                      if r.get("spec", {}).get("snapshotRef") == name)
        if deps:
            return fail([err("metadata.name",
                             "snapshot %r cannot be deleted: referenced by recovery(s) %s"
                             % (name, ", ".join(repr(d) for d in deps)), "conflict")])
    del store[name]
    save_state(state)
    out({"message": "%s %r deleted" % (kind, name), "metadata": {"name": name}})
    return 0


def run_task(state, r):
    spec = r.get("spec", {})
    if spec.get("meshRef") not in state["meshes"]:
        return "Failed", "mesh %r no longer exists" % spec.get("meshRef"), None
    inline = spec.get("inline")
    if inline is not None:
        for idx, line in enumerate(str(inline).splitlines()):
            cmd = line.strip()
            if cmd.startswith("FAIL:"):
                reason = cmd[len("FAIL:"):].strip()
                return "Failed", "command %d failed: %s" % (idx, reason), None
    return "Succeeded", None, None


def _mesh_unstable(state, mesh_ref):
    mesh = state["meshes"].get(mesh_ref)
    if mesh is None:
        return None
    return mesh.get("status", {}).get("stable", True) is False


def run_snapshot(state, r):
    name = r["metadata"]["name"]
    mesh_ref = r.get("spec", {}).get("meshRef")
    unstable = _mesh_unstable(state, mesh_ref)
    if unstable is None:
        return "Failed", "mesh %r no longer exists" % mesh_ref, None
    if unstable:
        return "Unknown", "mesh %r is not stable; snapshot outcome is unknown" % mesh_ref, None
    return "Succeeded", None, "snapshots/%s/%s" % (mesh_ref, name)


def run_recovery(state, r):
    spec = r.get("spec", {})
    mesh_ref = spec.get("meshRef")
    unstable = _mesh_unstable(state, mesh_ref)
    if unstable is None:
        return "Failed", "mesh %r no longer exists" % mesh_ref, None
    if spec.get("snapshotRef") not in state["snapshots"]:
        return "Failed", "snapshot %r no longer exists" % spec.get("snapshotRef"), None
    if unstable:
        return "Unknown", "mesh %r is not stable; recovery outcome is unknown" % mesh_ref, None
    return "Succeeded", None, None


ONESHOT_RUNNERS = {"task": run_task, "snapshot": run_snapshot, "recovery": run_recovery}


def op_run(kind, args):
    name = _need_name(args)
    if name is None:
        return fail([err("metadata.name", "%s name is required" % kind, "required")])
    state = load_state()
    r = state[ONESHOT_STORE[kind]].get(name)
    if r is None:
        return fail([err("metadata.name", "%s %r not found" % (kind, name), "not_found")])
    current = r.get("status", {}).get("state", "Initializing")
    if current != "Initializing":
        return fail([err("status.state", "resource is in state '%s', expected 'Initializing'"
                         % current, "invalid")])
    r["status"] = {"state": "Running"}
    phase, detail, storage_ref = ONESHOT_RUNNERS[kind](state, r)
    status = {"state": phase}
    if detail:
        status["detail"] = detail
    if storage_ref:
        status["storageRef"] = storage_ref
    r["status"] = status
    save_state(state)
    out(render_op(r))
    return 0


ONESHOT_COMMANDS = {
    "create": op_create,
    "list": op_list,
    "describe": op_describe,
    "delete": op_delete,
    "update": op_update,
    "run": op_run,
}


def main(argv):
    if len(argv) >= 2 and argv[0] in ONESHOT_STORE and argv[1] in ONESHOT_COMMANDS:
        return ONESHOT_COMMANDS[argv[1]](argv[0], argv[2:])
    if len(argv) >= 2 and argv[0] == "vault" and argv[1] in VAULT_COMMANDS:
        return VAULT_COMMANDS[argv[1]](argv[2:])
    if len(argv) < 2 or argv[0] != "mesh" or argv[1] not in COMMANDS:
        return fail([err("", "usage: meshctl.py {mesh|vault} {create -f <path>|update -f <path>|list|describe <name>|delete <name>}",
                         "invalid")])
    return COMMANDS[argv[1]](argv[2:])


if __name__ == "__main__":
    try:
        code = main(sys.argv[1:])
    except Exception as e:  # never write to stderr
        out({"errors": [err("", "internal error: %s" % e, "invalid")]})
        code = 1
    sys.exit(code)
