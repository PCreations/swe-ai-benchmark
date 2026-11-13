#!/usr/bin/env python3
"""meshctl: manage mesh resources from YAML specs, printing JSON to stdout."""

import json
import os
import re
import sys

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*[a-z0-9]$")
SEMVER_RE = re.compile(r"^(0|[0-9]+)\.([0-9]+)\.([0-9]+)$")
MEM_RE = re.compile(r"^([0-9]+)(Ki|Mi|Gi|Ti)?$")
CPU_RE = re.compile(r"^([0-9]+)(m)?$")
MEM_UNITS = {None: 1, "Ki": 1024, "Mi": 1024 ** 2, "Gi": 1024 ** 3, "Ti": 1024 ** 4}

STATE_ENV = "MESHCTL_STATE_FILE"
DEFAULT_STATE = ".meshctl_state.json"


# ---------------------------------------------------------------- output

def emit(obj, code=0):
    sys.stdout.write(json.dumps(obj, indent=2) + "\n")
    sys.stdout.flush()
    sys.exit(code)


def err(field, message, etype):
    return {"field": field, "message": message, "type": etype}


def fail(errors):
    errors = sorted(errors, key=lambda e: (str(e.get("field", "")), str(e.get("type", ""))))
    emit({"errors": errors}, 1)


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
        json.dump(state, fh, indent=2, sort_keys=True)
    os.replace(tmp, path)


# ---------------------------------------------------------------- quantities

def quantity_str(value):
    """Return the quantity as a string, or None if it is not a valid scalar."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value) if value >= 0 else None
    if isinstance(value, str):
        return value
    return None


def parse_memory(value):
    s = quantity_str(value)
    if s is None:
        return None, None
    m = MEM_RE.match(s)
    if not m:
        return None, None
    return s, int(m.group(1)) * MEM_UNITS[m.group(2)]


def parse_cpu(value):
    s = quantity_str(value)
    if s is None:
        return None, None
    m = CPU_RE.match(s)
    if not m:
        return None, None
    n = int(m.group(1))
    return s, (n if m.group(2) else n * 1000)


# ---------------------------------------------------------------- validation

def find_forbidden(node, path, errors):
    if isinstance(node, dict):
        for key, val in node.items():
            sub = "%s.%s" % (path, key)
            if sub == "spec.exposure.annotations":
                continue
            if key == "autoScaling":
                errors.append(err(sub, "field autoScaling is forbidden", "forbidden"))
            find_forbidden(val, sub, errors)
    elif isinstance(node, list):
        for i, val in enumerate(node):
            find_forbidden(val, "%s[%d]" % (path, i), errors)


def validate_resource(spec_res, kind, parser, default, errors):
    """Validate spec.resources.<kind>; return normalized dict or None."""
    base = "spec.resources.%s" % kind
    if spec_res is None:
        return dict(default) if default else None
    if not isinstance(spec_res, dict):
        errors.append(err(base, "%s must be an object" % kind, "invalid"))
        return None
    limit = spec_res.get("limit")
    request = spec_res.get("request")
    out = {}
    limit_val = None
    if limit is None or (isinstance(limit, str) and limit == ""):
        errors.append(err(base + ".limit", "%s limit is required" % kind, "required"))
    else:
        s, limit_val = parser(limit)
        if s is None:
            errors.append(err(base + ".limit", "invalid %s quantity: %r" % (kind, limit), "invalid"))
        else:
            out["limit"] = s
    if request is None:
        if "limit" in out:
            out["request"] = out["limit"]
    else:
        s, req_val = parser(request)
        if s is None:
            errors.append(err(base + ".request", "invalid %s quantity: %r" % (kind, request), "invalid"))
        else:
            out["request"] = s
            if limit_val is not None and req_val > limit_val:
                errors.append(err(base + ".request",
                                  "%s request must not exceed limit" % kind, "invalid"))
    return out


def validate(doc, update=False, warnings=None):
    errors = []
    result_meta = {}
    result_spec = {}

    metadata = doc.get("metadata")
    name = metadata.get("name") if isinstance(metadata, dict) else None
    if name is None or (isinstance(name, str) and name == ""):
        errors.append(err("metadata.name", "metadata.name is required", "required"))
    elif not isinstance(name, str) or not NAME_RE.match(name):
        errors.append(err("metadata.name",
                          "metadata.name must match ^[a-z0-9][a-z0-9-]*[a-z0-9]$", "invalid"))
    else:
        result_meta["name"] = name

    tags = metadata.get("tags") if isinstance(metadata, dict) else None
    if tags is not None:
        if not isinstance(tags, dict):
            errors.append(err("metadata.tags", "tags must be a map of string to string",
                              "invalid"))
        else:
            t_out = {}
            for k, v in tags.items():
                if v is None:
                    continue
                if isinstance(v, bool):
                    v = "true" if v else "false"
                elif isinstance(v, (int, float)):
                    v = str(v)
                if not isinstance(v, str):
                    errors.append(err("metadata.tags.%s" % k,
                                      "tag values must be strings", "invalid"))
                    continue
                t_out[str(k)] = v
            result_meta["tags"] = t_out

    spec = doc.get("spec")
    if spec is None:
        spec = {}
    if not isinstance(spec, dict):
        errors.append(err("spec", "spec must be an object", "invalid"))
        spec = {}

    find_forbidden(spec, "spec", errors)

    # instances
    instances = spec.get("instances")
    if instances is None:
        result_spec["instances"] = 1
    elif isinstance(instances, bool) or not isinstance(instances, int) or \
            instances < (0 if update else 1):
        errors.append(err("spec.instances",
                          "instances must be a %s integer" % ("non-negative" if update else "positive"),
                          "invalid"))
    else:
        result_spec["instances"] = instances

    # runtime
    if "runtime" in spec and spec.get("runtime") is not None:
        runtime = spec["runtime"]
        if not isinstance(runtime, str) or not SEMVER_RE.match(runtime):
            errors.append(err("spec.runtime",
                              "runtime must be a semantic version major.minor.patch", "invalid"))
        else:
            status = RUNTIME_CATALOG.get(runtime)
            if status is None:
                errors.append(err("spec.runtime",
                                  "runtime version '%s' is not in the runtime catalog" % runtime,
                                  "invalid"))
            elif status == "skipped":
                errors.append(err("spec.runtime",
                                  "runtime version '%s' is skipped and cannot be targeted"
                                  % runtime, "invalid"))
            else:
                if status == "deprecated" and warnings is not None:
                    warnings.append({"field": "spec.runtime",
                                     "message": "runtime version '%s' is deprecated" % runtime})
                result_spec["runtime"] = runtime

    # resources
    resources = spec.get("resources")
    if resources is None:
        resources = {}
    if not isinstance(resources, dict):
        errors.append(err("spec.resources", "resources must be an object", "invalid"))
        resources = {}
    res_out = {}
    mem = validate_resource(resources.get("memory"), "memory", parse_memory,
                            {"limit": "1Gi", "request": "1Gi"}, errors)
    if mem is not None:
        res_out["memory"] = mem
    cpu = validate_resource(resources.get("cpu"), "cpu", parse_cpu, None, errors)
    if cpu is not None:
        res_out["cpu"] = cpu
    result_spec["resources"] = res_out

    # access
    result_spec["access"] = validate_access(spec.get("access"), errors)

    # migration
    migration = spec.get("migration")
    if migration is None:
        migration = {}
    strategy = "FullStop"
    if not isinstance(migration, dict):
        errors.append(err("spec.migration", "migration must be an object", "invalid"))
    else:
        val = migration.get("strategy")
        if val is not None:
            if not isinstance(val, str) or val not in MIGRATION_STRATEGIES:
                errors.append(err("spec.migration.strategy",
                                  "migration strategy must be one of %s; got %r"
                                  % (", ".join(MIGRATION_STRATEGIES), val), "invalid"))
            else:
                strategy = val
    result_spec["migration"] = {"strategy": strategy}

    # regions
    regions = spec.get("regions")
    if regions is not None:
        reg_out = validate_regions(regions, errors, warnings)
        if reg_out is not None:
            result_spec["regions"] = reg_out
    if strategy == "LiveMigration" and regions_configured(regions):
        errors.append(err("spec.migration.strategy",
                          "LiveMigration strategy is not supported with multi-region topology",
                          "invalid"))

    result_spec["placement"] = validate_placement(spec.get("placement"), errors)

    cbr = spec.get("configBundleRef")
    if cbr is not None:
        if not isinstance(cbr, str):
            errors.append(err("spec.configBundleRef", "configBundleRef must be a string",
                              "invalid"))
        else:
            result_spec["configBundleRef"] = cbr

    exts = validate_extensions(spec.get("extensions"), errors)
    if exts is not None:
        result_spec["extensions"] = exts

    result_spec["network"] = validate_network(spec.get("network"),
                                              result_spec.get("instances"), errors)

    exposure = validate_exposure(spec.get("exposure"), errors)
    if exposure is not None:
        result_spec["exposure"] = exposure
    result_spec["management"] = validate_management(spec.get("management"), errors)

    resource = {
        "metadata": result_meta,
        "spec": result_spec,
    }
    return resource, errors


RUNTIME_CATALOG = {
    "3.0.0": "deprecated",
    "3.0.1": "deprecated",
    "3.1.0": "skipped",
    "3.1.1": "supported",
    "3.1.2": "supported",
    "3.1.3": "supported",
    "4.0.0": "supported",
    "4.0.1": "supported",
    "4.0.2": "supported",
    "4.0.3": "supported",
    "4.1.0": "supported",
    "4.1.1": "supported",
    "4.1.2": "supported",
    "4.2.0": "supported",
    "5.0.0": "supported",
}
MIGRATION_STRATEGIES = ("FullStop", "LiveMigration", "RollingPatch")
STAGES = {
    "FullStop": ["Migrate"],
    "RollingPatch": ["Migrate"],
    "LiveMigration": ["Prepare", "Migrate", "Finalize"],
}


def regions_configured(regions):
    return regions is not None


REGION_EXPOSE_TYPES = ("Internal", "DirectPort", "Balancer", "Gateway")
REGION_PROTOCOLS = ("TLSv1.2", "TLSv1.3")
KEY_STORES = ("transportKeyStore", "relayKeyStore", "trustStore")
KEY_STORE_FIELDS = ("secretRef", "alias", "filename")
REMOTE_OPTIONAL = ("credentialRef", "namespace", "clusterRef")


def _int(val):
    return isinstance(val, int) and not isinstance(val, bool)


def validate_regions(regions, errors, warnings):
    base = "spec.regions"
    if not isinstance(regions, dict):
        errors.append(err(base, "regions must be an object", "invalid"))
        return None
    out = {}
    local = regions.get("local")
    lb = base + ".local"
    if local is None:
        errors.append(err(lb, "spec.regions.local is required", "required"))
    elif not isinstance(local, dict):
        errors.append(err(lb, "spec.regions.local must be an object", "invalid"))
    else:
        l_out = {}
        name = local.get("name")
        if name is None or (isinstance(name, str) and name == ""):
            errors.append(err(lb + ".name", "spec.regions.local.name is required", "required"))
        elif not isinstance(name, str):
            errors.append(err(lb + ".name", "spec.regions.local.name must be a string",
                              "invalid"))
        else:
            l_out["name"] = name

        expose = local.get("expose")
        etype = None
        if expose is not None and not isinstance(expose, dict):
            errors.append(err(lb + ".expose", "spec.regions.local.expose must be an object",
                              "invalid"))
        else:
            etype = (expose or {}).get("type")
            if etype is None or (isinstance(etype, str) and etype == ""):
                errors.append(err(lb + ".expose.type",
                                  "spec.regions.local.expose.type is required", "required"))
                etype = None
            elif not isinstance(etype, str) or etype not in REGION_EXPOSE_TYPES:
                errors.append(err(lb + ".expose.type",
                                  "expose type must be one of %s; got %r"
                                  % (", ".join(REGION_EXPOSE_TYPES), etype), "invalid"))
                etype = None
            else:
                l_out["expose"] = {"type": etype}

        if "maxRelayNodes" in local:
            mrn = local.get("maxRelayNodes")
            if not _int(mrn) or mrn <= 0:
                errors.append(err(lb + ".maxRelayNodes",
                                  "maxRelayNodes must be an integer greater than 0, got %r"
                                  % (mrn,), "invalid"))
            else:
                l_out["maxRelayNodes"] = mrn

        enc = local.get("encryption")
        eb = lb + ".encryption"
        if "encryption" in local and not isinstance(enc, dict):
            errors.append(err(eb, "spec.regions.local.encryption must be an object",
                              "invalid"))
        elif isinstance(enc, dict):
            e_out = {}
            proto = enc.get("protocol")
            if proto is None:
                e_out["protocol"] = "TLSv1.3"
            elif not isinstance(proto, str) or proto not in REGION_PROTOCOLS:
                errors.append(err(eb + ".protocol", "protocol must be one of %s; got %r"
                                  % (", ".join(REGION_PROTOCOLS), proto), "invalid"))
            else:
                e_out["protocol"] = proto
            for store in KEY_STORES:
                sb = "%s.%s" % (eb, store)
                ks = enc.get(store)
                if ks is None:
                    if store == "transportKeyStore" and etype == "Gateway":
                        errors.append(err(sb, "transportKeyStore is required when expose "
                                              "type is Gateway", "required"))
                    elif store == "trustStore" and warnings is not None:
                        warnings.append({"field": sb,
                                         "message": "trustStore is not configured for "
                                                    "inter-region encryption"})
                    continue
                if not isinstance(ks, dict):
                    errors.append(err(sb, "%s must be an object" % store, "invalid"))
                    continue
                ks_out = {}
                for f in KEY_STORE_FIELDS:
                    v = ks.get(f)
                    if v is None or (isinstance(v, str) and v == ""):
                        errors.append(err("%s.%s" % (sb, f), "%s.%s is required" % (store, f),
                                          "required"))
                    elif not isinstance(v, str):
                        errors.append(err("%s.%s" % (sb, f), "%s must be a string" % f,
                                          "invalid"))
                    else:
                        ks_out[f] = v
                e_out[store] = ks_out
            l_out["encryption"] = e_out
        elif "encryption" not in local and etype == "Gateway":
            errors.append(err(eb + ".transportKeyStore",
                              "transportKeyStore is required when expose type is Gateway",
                              "required"))

        l_out["discovery"] = validate_discovery(local, lb + ".discovery", errors)
        out["local"] = l_out

    remotes = regions.get("remotes")
    rb = base + ".remotes"
    if remotes is not None:
        if not isinstance(remotes, list):
            errors.append(err(rb, "remotes must be an array", "invalid"))
        else:
            r_list = []
            seen = set()
            for i, rem in enumerate(remotes):
                ib = "%s[%d]" % (rb, i)
                if not isinstance(rem, dict):
                    errors.append(err(ib, "remote must be an object", "invalid"))
                    continue
                r_out = {}
                for f in ("name", "url"):
                    v = rem.get(f)
                    if v is None or (isinstance(v, str) and v == ""):
                        errors.append(err("%s.%s" % (ib, f), "remote %s is required" % f,
                                          "required"))
                    elif not isinstance(v, str):
                        errors.append(err("%s.%s" % (ib, f), "remote %s must be a string" % f,
                                          "invalid"))
                    else:
                        r_out[f] = v
                rname = r_out.get("name")
                if rname is not None:
                    if rname in seen:
                        errors.append(err(ib + ".name", "duplicate remote name %r" % rname,
                                          "duplicate"))
                    seen.add(rname)
                for f in REMOTE_OPTIONAL:
                    v = rem.get(f)
                    if v is None:
                        continue
                    if not isinstance(v, str):
                        errors.append(err("%s.%s" % (ib, f), "remote %s must be a string" % f,
                                          "invalid"))
                    else:
                        r_out[f] = v
                r_list.append(r_out)
            out["remotes"] = r_list
    return out


def validate_discovery(local, db, errors):
    out = {"type": "relay",
           "heartbeat": {"enabled": True, "interval": 10000, "timeout": 30000}}
    disc = local.get("discovery")
    if "discovery" in local and not isinstance(disc, dict):
        errors.append(err(db, "spec.regions.local.discovery must be an object", "invalid"))
        return out
    if disc is None:
        return out
    dtype = disc.get("type")
    if dtype is not None and dtype != "relay":
        errors.append(err(db + ".type", "discovery type must be 'relay'; got %r" % (dtype,),
                          "invalid"))
    hb = disc.get("heartbeat")
    hbb = db + ".heartbeat"
    if hb is None:
        return out
    if not isinstance(hb, dict):
        errors.append(err(hbb, "heartbeat must be an object", "invalid"))
        return out
    h_out = out["heartbeat"]
    ok = True
    en = hb.get("enabled")
    if en is not None:
        if not isinstance(en, bool):
            errors.append(err(hbb + ".enabled", "enabled must be a boolean", "invalid"))
        else:
            h_out["enabled"] = en
    for f in ("interval", "timeout"):
        v = hb.get(f)
        if v is None:
            continue
        if not _int(v) or v <= 0:
            errors.append(err("%s.%s" % (hbb, f), "%s must be a positive integer" % f,
                              "invalid"))
            ok = False
        else:
            h_out[f] = v
    if ok and h_out["interval"] >= h_out["timeout"]:
        errors.append(err(hbb, "heartbeat interval (%d) must be less than timeout (%d)"
                          % (h_out["interval"], h_out["timeout"]), "invalid"))
    return out


PLACEMENT_TYPES = ("preferred", "required")
PLACEMENT_SCOPES = ("node", "zone")


def validate_placement(placement, errors):
    aff_out = {"type": "preferred", "scope": "node"}
    out = {"affinity": aff_out}
    if placement is None:
        return out
    if not isinstance(placement, dict):
        errors.append(err("spec.placement", "spec.placement must be an object", "invalid"))
        return out
    aff = placement.get("affinity")
    if aff is None:
        return out
    if not isinstance(aff, dict):
        errors.append(err("spec.placement.affinity",
                          "spec.placement.affinity must be an object", "invalid"))
        return out
    for key, allowed in (("type", PLACEMENT_TYPES), ("scope", PLACEMENT_SCOPES)):
        v = aff.get(key)
        if v is None:
            continue
        if not isinstance(v, str) or v not in allowed:
            errors.append(err("spec.placement.affinity." + key,
                              "affinity %s must be one of %s; got %r"
                              % (key, ", ".join(allowed), v), "invalid"))
        else:
            aff_out[key] = v
    return out


def validate_extensions(exts, errors):
    if exts is None:
        return None
    if not isinstance(exts, list):
        errors.append(err("spec.extensions", "spec.extensions must be an array", "invalid"))
        return None
    out = []
    for i, ext in enumerate(exts):
        ib = "spec.extensions[%d]" % i
        if not isinstance(ext, dict):
            errors.append(err(ib, "extension must be an object", "invalid"))
            continue
        e_out = {}
        bad = False
        for f in ("url", "artifact", "integrity"):
            v = ext.get(f)
            if v is None:
                continue
            if not isinstance(v, str):
                errors.append(err("%s.%s" % (ib, f), "%s must be a string" % f, "invalid"))
                bad = True
            else:
                e_out[f] = v
        if not bad and (("url" in e_out) == ("artifact" in e_out)):
            errors.append(err(ib, "exactly one of 'url' or 'artifact' must be set", "invalid"))
        out.append(e_out)
    return out


def version_tuple(v):
    m = SEMVER_RE.match(v)
    return tuple(int(x) for x in m.groups())


def version_change_errors(source, target, strategy):
    errors = []
    s, t = version_tuple(source), version_tuple(target)
    if t < s:
        errors.append(err("spec.runtime",
                          "version downgrade from '%s' to '%s' is not allowed" % (source, target),
                          "invalid"))
    if strategy == "RollingPatch":
        if s[:2] != t[:2]:
            errors.append(err("spec.runtime",
                              "RollingPatch strategy requires source and target to share the "
                              "same major and minor version; cannot migrate from '%s' to '%s'"
                              % (source, target), "invalid"))
        if t[0] < 4:
            errors.append(err("spec.runtime",
                              "RollingPatch strategy requires target major version 4 or "
                              "greater; got '%s'" % target, "invalid"))
    return errors


def emit_resource(resource, warnings):
    out = render(resource)
    if warnings:
        out["warnings"] = sorted(warnings, key=lambda w: (w["field"], w["message"]))
    emit(out)


DIGEST_ALGORITHMS = ("SHA-256", "SHA-384", "SHA-512")
ENC_SOURCES = ("None", "Secret", "Service")
CLIENT_MODES = ("None", "Authenticate", "Validate")


def _obj(node, field, errors):
    if node is None:
        return {}
    if not isinstance(node, dict):
        errors.append(err(field, "%s must be an object" % field, "invalid"))
        return {}
    return node


def _bool(node, key, field, default, errors):
    val = node.get(key)
    if val is None:
        return default
    if not isinstance(val, bool):
        errors.append(err(field, "%s must be a boolean" % key, "invalid"))
        return default
    return val


def validate_access(access, errors):
    base = "spec.access"
    access = _obj(access, base, errors)
    out = {}

    # authentication
    auth = _obj(access.get("authentication"), base + ".authentication", errors)
    enabled = _bool(auth, "enabled", base + ".authentication.enabled", True, errors)
    auth_out = {"enabled": enabled}
    algo = auth.get("digestAlgorithm")
    cred = access.get("credentialRef")
    if enabled:
        if algo is None:
            auth_out["digestAlgorithm"] = "SHA-256"
        elif not isinstance(algo, str) or algo not in DIGEST_ALGORITHMS:
            errors.append(err(base + ".authentication.digestAlgorithm",
                              "digestAlgorithm must be one of %s; got %r"
                              % (", ".join(DIGEST_ALGORITHMS), algo), "invalid"))
        else:
            auth_out["digestAlgorithm"] = algo
        if cred is not None:
            if isinstance(cred, str):
                out["credentialRef"] = cred
            else:
                errors.append(err(base + ".credentialRef",
                                  "credentialRef must be a string", "invalid"))
    else:
        if algo is not None:
            errors.append(err(base + ".authentication.digestAlgorithm",
                              "digestAlgorithm is forbidden when authentication is disabled",
                              "forbidden"))
        if cred is not None:
            errors.append(err(base + ".credentialRef",
                              "credentialRef is forbidden when authentication is disabled",
                              "forbidden"))
    out["authentication"] = auth_out

    # encryption
    ebase = base + ".encryption"
    enc = _obj(access.get("encryption"), ebase, errors)
    enc_out = {}
    source = enc.get("source")
    if source is None:
        source = "None"
    if not isinstance(source, str) or source not in ENC_SOURCES:
        errors.append(err(ebase + ".source", "source must be one of %s; got %r"
                          % (", ".join(ENC_SOURCES), source), "invalid"))
        source = None
    else:
        enc_out["source"] = source
    mode = enc.get("clientMode")
    if mode is None:
        mode = "None"
    if not isinstance(mode, str) or mode not in CLIENT_MODES:
        errors.append(err(ebase + ".clientMode", "clientMode must be one of %s; got %r"
                          % (", ".join(CLIENT_MODES), mode), "invalid"))
    elif source == "None" and mode != "None":
        errors.append(err(ebase + ".clientMode",
                          "clientMode %r requires an encryption source other than None" % mode,
                          "invalid"))
    else:
        enc_out["clientMode"] = mode
    for key, needed in (("certRef", "Secret"), ("certServiceRef", "Service")):
        field = ebase + "." + key
        val = enc.get(key)
        if source == needed and (val is None or val == ""):
            errors.append(err(field, "%s is required when source is %s" % (key, needed),
                              "required"))
        elif source is not None and source != needed and val is not None:
            errors.append(err(field, "%s is forbidden when source is %s" % (key, source),
                              "forbidden"))
        elif val is not None:
            if not isinstance(val, str):
                errors.append(err(field, "%s must be a string" % key, "invalid"))
            else:
                enc_out[key] = val
    out["encryption"] = enc_out

    # permissions
    pbase = base + ".permissions"
    perms = _obj(access.get("permissions"), pbase, errors)
    p_enabled = _bool(perms, "enabled", pbase + ".enabled", False, errors)
    perm_out = {"enabled": p_enabled}
    if p_enabled:
        roles = perms.get("roles")
        rbase = pbase + ".roles"
        if roles is None or (isinstance(roles, list) and len(roles) == 0):
            errors.append(err(rbase, "roles are required when permissions are enabled",
                              "required"))
        elif not isinstance(roles, list):
            errors.append(err(rbase, "roles must be an array", "invalid"))
        else:
            roles_out = []
            seen = set()
            dup_reported = False
            for i, role in enumerate(roles):
                ibase = "%s[%d]" % (rbase, i)
                if not isinstance(role, dict):
                    errors.append(err(ibase, "role must be an object", "invalid"))
                    continue
                r_out = {}
                rname = role.get("name")
                if rname is None or rname == "":
                    errors.append(err(ibase + ".name", "role name is required", "required"))
                elif not isinstance(rname, str):
                    errors.append(err(ibase + ".name", "role name must be a string",
                                      "invalid"))
                else:
                    r_out["name"] = rname
                    if rname in seen and not dup_reported:
                        errors.append(err(rbase, "duplicate role name %r" % rname,
                                          "duplicate"))
                        dup_reported = True
                    seen.add(rname)
                rperms = role.get("permissions")
                if rperms is None or (isinstance(rperms, list) and len(rperms) == 0):
                    errors.append(err(ibase + ".permissions", "role permissions are required",
                                      "required"))
                elif not isinstance(rperms, list) or \
                        not all(isinstance(p, str) and p != "" for p in rperms):
                    errors.append(err(ibase + ".permissions",
                                      "role permissions must be an array of non-empty strings",
                                      "invalid"))
                else:
                    r_out["permissions"] = list(rperms)
                roles_out.append(r_out)
            perm_out["roles"] = roles_out
    out["permissions"] = perm_out
    return out


EXPOSURE_FIELDS = {
    "Gateway": ("hostname", "annotations"),
    "DirectPort": ("port", "directPort"),
    "Balancer": ("port",),
}
DEFAULT_EXPOSURE_PORT = 11222
MANAGEMENT_PORT = 9990


def _port(val, field, errors):
    if isinstance(val, bool) or not isinstance(val, int) or not 1 <= val <= 65535:
        errors.append(err(field, "%s must be an integer between 1 and 65535, got %r"
                          % (field, val), "invalid"))
        return None
    return val


def validate_exposure(exposure, errors):
    base = "spec.exposure"
    if exposure is None:
        return None
    if not isinstance(exposure, dict):
        errors.append(err(base, "exposure must be an object", "invalid"))
        return None
    etype = exposure.get("type")
    if etype is None or (isinstance(etype, str) and etype == ""):
        errors.append(err(base + ".type", "spec.exposure.type is required", "required"))
        return None
    if not isinstance(etype, str) or etype not in EXPOSURE_FIELDS:
        errors.append(err(base + ".type", "exposure type must be one of %s; got %r"
                          % (", ".join(EXPOSURE_FIELDS), etype), "invalid"))
        return None
    allowed = EXPOSURE_FIELDS[etype]
    out = {"type": etype}
    for key in sorted(str(k) for k in exposure if k != "type"):
        if exposure.get(key) is None:
            continue
        if key not in allowed:
            errors.append(err("%s.%s" % (base, key),
                              "field '%s.%s' is forbidden for exposure type %s"
                              % (base, key, etype), "forbidden"))
    hostname = exposure.get("hostname")
    if "hostname" in allowed and hostname is not None:
        if not isinstance(hostname, str) or hostname == "":
            errors.append(err(base + ".hostname", "hostname must be a non-empty string",
                              "invalid"))
        else:
            out["hostname"] = hostname
    ann = exposure.get("annotations")
    if "annotations" in allowed and ann is not None:
        if not isinstance(ann, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in ann.items()):
            errors.append(err(base + ".annotations",
                              "annotations must be a map of string to string", "invalid"))
        else:
            out["annotations"] = dict(ann)
    if "port" in allowed:
        val = exposure.get("port")
        if val is None:
            out["port"] = DEFAULT_EXPOSURE_PORT
        else:
            val = _port(val, base + ".port", errors)
            if val is not None:
                out["port"] = val
    if "directPort" in allowed and exposure.get("directPort") is not None:
        val = _port(exposure["directPort"], base + ".directPort", errors)
        if val is not None:
            out["directPort"] = val
    return out


def validate_management(mgmt, errors):
    mgmt = _obj(mgmt, "spec.management", errors)
    return {"enabled": _bool(mgmt, "enabled", "spec.management.enabled", False, errors)}


def connection_details(resource):
    spec = resource.get("spec", {})
    name = resource.get("metadata", {}).get("name")
    exp = spec.get("exposure")
    if not isinstance(exp, dict):
        return None
    etype = exp.get("type")
    if etype == "Gateway":
        host, port = exp.get("hostname") or name, 443
    elif etype == "DirectPort":
        host = name
        port = exp.get("directPort") or exp.get("port") or DEFAULT_EXPOSURE_PORT
    elif etype == "Balancer":
        host, port = "%s-external" % name, exp.get("port") or DEFAULT_EXPOSURE_PORT
    else:
        return None
    return {"host": host, "port": port, "protocol": "https"}


def default_replication(instances):
    if not isinstance(instances, int) or instances < 1:
        return 1
    return min(2, instances)


def validate_network(network, instances, errors):
    out = {}
    if network is None:
        network = {}
    if not isinstance(network, dict):
        errors.append(err("spec.network", "network must be an object", "invalid"))
        network = {}

    storage = network.get("storage")
    if storage is None:
        storage = {}
    st_out = {"size": "1Gi", "ephemeral": False}
    if not isinstance(storage, dict):
        errors.append(err("spec.network.storage", "storage must be an object", "invalid"))
    else:
        size = storage.get("size")
        if size is not None:
            s, _ = parse_memory(size)
            if s is None:
                errors.append(err("spec.network.storage.size",
                                  "invalid storage size quantity: %r" % (size,), "invalid"))
            else:
                st_out["size"] = s
        eph = storage.get("ephemeral")
        if eph is not None:
            if not isinstance(eph, bool):
                errors.append(err("spec.network.storage.ephemeral",
                                  "ephemeral must be a boolean", "invalid"))
            else:
                st_out["ephemeral"] = eph
        cls = storage.get("className")
        if cls is not None:
            if not isinstance(cls, str) or cls == "":
                errors.append(err("spec.network.storage.className",
                                  "className must be a non-empty string", "invalid"))
            else:
                st_out["className"] = cls
    out["storage"] = st_out

    rf = network.get("replicationFactor")
    if rf is None:
        out["replicationFactor"] = default_replication(instances)
    elif isinstance(rf, bool) or not isinstance(rf, int):
        errors.append(err("spec.network.replicationFactor",
                          "replicationFactor must be a positive integer, got %r" % (rf,),
                          "invalid"))
    elif rf < 1:
        errors.append(err("spec.network.replicationFactor",
                          "replicationFactor %d is less than the minimum of 1" % rf, "invalid"))
    else:
        if isinstance(instances, int) and not isinstance(instances, bool) \
                and instances > 0 and rf > instances:
            errors.append(err("spec.network.replicationFactor",
                              "replicationFactor %d exceeds spec.instances %d" % (rf, instances),
                              "invalid"))
        out["replicationFactor"] = rf
    return out


# ---------------------------------------------------------------- status / rendering

def set_condition(status, ctype, value="True", message=""):
    conds = [c for c in status.get("conditions", []) if c.get("type") != ctype]
    conds.append({"type": ctype, "status": value, "message": message})
    status["conditions"] = sorted(conds, key=lambda c: c["type"])


def clear_condition(status, ctype):
    status["conditions"] = sorted(
        [c for c in status.get("conditions", []) if c.get("type") != ctype],
        key=lambda c: c["type"])


def has_condition(status, ctype):
    return any(c.get("type") == ctype for c in status.get("conditions", []))


def cond_value(status, ctype):
    for c in status.get("conditions", []):
        if c.get("type") == ctype:
            return c.get("status")
    return None


def conditions_stable(status):
    return (cond_value(status, "Healthy") == "True"
            and cond_value(status, "PrechecksPassed") == "True"
            and cond_value(status, "GracefulShutdown") in (None, "False")
            and cond_value(status, "Scaling") in (None, "False")
            and cond_value(status, "Migration") in (None, "False"))


def sync_region_conditions(status, spec):
    if spec.get("regions") is not None:
        for ctype in ("DiscoveryRelayReady", "RegionViewFormed"):
            if not has_condition(status, ctype):
                set_condition(status, ctype, "False", "")
    else:
        clear_condition(status, "DiscoveryRelayReady")
        clear_condition(status, "RegionViewFormed")


def _tag_list(val):
    return [x.strip() for x in val.split(",") if x.strip() != ""]


def telemetry_probe(metadata):
    tags = metadata.get("tags") if isinstance(metadata, dict) else None
    if not isinstance(tags, dict):
        tags = {}
    flag = tags.get("mesh.io/telemetry")
    if isinstance(flag, str) and flag.strip().lower() == "false":
        return {"enabled": False}
    out = {"enabled": True}
    labels = {}
    for cat in ("targetLabels", "probeTargetLabels", "instanceLabels"):
        val = tags.get("mesh.io/" + cat)
        if isinstance(val, str):
            labels[cat] = _tag_list(val)
    if labels:
        out["labels"] = labels
    return out


def initial_status(instances, spec=None):
    status = {
        "state": "Running" if instances > 0 else "Stopped",
        "stable": True,
        "instances": {"ready": instances, "starting": 0, "stopped": 0},
        "conditions": [],
    }
    set_condition(status, "Healthy")
    set_condition(status, "PrechecksPassed")
    sync_region_conditions(status, spec or {})
    status["stable"] = conditions_stable(status)
    return status


def settle(resource):
    """Resolve transient states. Returns True if anything changed."""
    status = resource.get("status")
    if not isinstance(status, dict) or "instances" not in status:
        resource["status"] = initial_status(resource["spec"].get("instances", 1),
                                            resource["spec"])
        return True
    changed = False
    inst = resource["spec"].get("instances", 1)
    if has_condition(status, "Scaling"):
        clear_condition(status, "Scaling")
        changed = True
    if inst > 0:
        counts = status.get("instances", {})
        if counts.get("ready") != inst or counts.get("starting") or counts.get("stopped"):
            status["instances"] = {"ready": inst, "starting": 0, "stopped": 0}
            changed = True
    stable = conditions_stable(status)
    if status.get("stable") != stable:
        changed = True
    status["stable"] = stable
    return changed


def render(resource):
    out = json.loads(json.dumps(resource))
    storage = out.get("spec", {}).get("network", {}).get("storage")
    if isinstance(storage, dict) and storage.get("ephemeral"):
        out["spec"]["network"]["storage"] = {"ephemeral": True}
    status = out.get("status", {})
    if isinstance(status.get("conditions"), list):
        status["conditions"] = sorted(
            [{"type": c.get("type"), "status": c.get("status"), "message": c.get("message", "")}
             for c in status["conditions"]], key=lambda c: c["type"])
    order = ["state", "stable", "instances", "desiredInstancesOnResume", "conditions",
             "migration"]
    status.pop("connectionDetails", None)
    status.pop("managementConnectionDetails", None)
    out["status"] = {k: status[k] for k in order if k in status}
    out["status"].update({k: v for k, v in status.items()
                          if k not in order and k not in ("telemetryProbe", "configRefresh")})
    out["status"]["telemetryProbe"] = telemetry_probe(out.get("metadata", {}))
    spec = out.get("spec", {})
    if isinstance(spec, dict) and "placement" not in spec:
        spec["placement"] = {"affinity": {"type": "preferred", "scope": "node"}}
    details = connection_details(out)
    if details is not None:
        out["status"]["connectionDetails"] = details
    if out.get("spec", {}).get("management", {}).get("enabled"):
        out["status"]["managementConnectionDetails"] = {
            "host": "%s-admin" % out.get("metadata", {}).get("name"),
            "port": MANAGEMENT_PORT, "protocol": "https"}
    return out


# ---------------------------------------------------------------- commands

def read_doc(args):
    path = None
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-f", "--filename", "--file") and i + 1 < len(args):
            path = args[i + 1]
            i += 2
            continue
        if a.startswith("--filename=") or a.startswith("--file="):
            path = a.split("=", 1)[1]
        elif a.startswith("-f") and len(a) > 2:
            path = a[2:]
        i += 1
    if not path:
        fail([err("", "missing -f <path>", "parse")])

    try:
        import yaml
    except ImportError:
        fail([err("", "PyYAML is not installed", "parse")])

    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        fail([err("", "cannot read file: %s" % exc, "parse")])

    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        fail([err("", "cannot parse YAML: %s" % str(exc).replace("\n", " "), "parse")])
    except Exception as exc:  # noqa: BLE001
        fail([err("", "cannot parse YAML: %s" % exc, "parse")])

    if not isinstance(doc, dict):
        fail([err("", "YAML document must be a mapping", "parse")])
    return doc


def deep_merge(base, patch):
    if not isinstance(base, dict) or not isinstance(patch, dict):
        return patch
    out = dict(base)
    for k, v in patch.items():
        if v is None:
            continue
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def reconcile_access_patch(patch, merged):
    """Drop stored access values that conflict with what the patch explicitly changes."""
    p_access = patch.get("access")
    m_access = merged.get("access")
    if not isinstance(p_access, dict) or not isinstance(m_access, dict):
        return
    p_auth = p_access.get("authentication")
    m_auth = m_access.get("authentication")
    if isinstance(p_auth, dict) and p_auth.get("enabled") is False:
        if isinstance(m_auth, dict) and p_auth.get("digestAlgorithm") is None:
            m_auth.pop("digestAlgorithm", None)
        if p_access.get("credentialRef") is None:
            m_access.pop("credentialRef", None)
    p_enc = p_access.get("encryption")
    m_enc = m_access.get("encryption")
    if isinstance(p_enc, dict) and isinstance(m_enc, dict) and p_enc.get("source") is not None:
        for key in ("certRef", "certServiceRef"):
            if p_enc.get(key) is None:
                m_enc.pop(key, None)
        if p_enc.get("source") == "None" and p_enc.get("clientMode") is None:
            m_enc.pop("clientMode", None)


def cmd_update(args):
    doc = read_doc(args)
    metadata = doc.get("metadata")
    name = metadata.get("name") if isinstance(metadata, dict) else None
    if name is None or (isinstance(name, str) and name == ""):
        fail([err("metadata.name", "metadata.name is required", "required")])
    state = load_state()
    if not isinstance(name, str) or name not in state["meshes"]:
        fail([err("metadata.name", "mesh %r not found" % (name,), "not_found")])
    stored = state["meshes"][name]
    settle(stored)
    old_status = stored["status"]
    old_spec = stored["spec"]
    old_inst = old_spec.get("instances", 1)

    patch = doc.get("spec")
    if patch is None:
        patch = {}
    if not isinstance(patch, dict):
        fail([err("spec", "spec must be an object", "invalid")])

    stopped = has_condition(old_status, "GracefulShutdown")
    merged_spec = deep_merge(old_spec, patch)
    p_exp = patch.get("exposure")
    o_exp = old_spec.get("exposure")
    if isinstance(p_exp, dict) and isinstance(o_exp, dict) and \
            p_exp.get("type") is not None and p_exp.get("type") != o_exp.get("type"):
        merged_spec["exposure"] = p_exp
    elif isinstance(p_exp, dict) and isinstance(o_exp, dict) and \
            isinstance(p_exp.get("annotations"), dict):
        merged_spec["exposure"]["annotations"] = p_exp["annotations"]
    reconcile_access_patch(patch, merged_spec)
    if isinstance(patch.get("regions"), dict) and \
            isinstance(patch["regions"].get("remotes"), list) and \
            isinstance(merged_spec.get("regions"), dict):
        merged_spec["regions"]["remotes"] = patch["regions"]["remotes"]
    old_cbr = old_spec.get("configBundleRef")
    if "configBundleRef" in patch and patch["configBundleRef"] is None:
        merged_spec.pop("configBundleRef", None)
    old_tags = stored.get("metadata", {}).get("tags")
    p_tags = metadata.get("tags")
    new_meta = {"name": name}
    if isinstance(p_tags, dict) and isinstance(old_tags, dict):
        mt = dict(old_tags)
        for k, v in p_tags.items():
            if v is None:
                mt.pop(str(k), None)
            else:
                mt[k] = v
        new_meta["tags"] = mt
    elif p_tags is not None:
        new_meta["tags"] = p_tags
    elif old_tags is not None:
        new_meta["tags"] = old_tags
    req_inst = patch.get("instances")
    if stopped and req_inst is None:
        merged_spec["instances"] = old_status.get("desiredInstancesOnResume", 1)

    warnings = []
    resource, errors = validate({"metadata": new_meta, "spec": merged_spec}, update=True,
                                warnings=warnings)

    # runtime version changes / migrations
    old_rt = old_spec.get("runtime")
    new_rt = resource["spec"].get("runtime")
    old_strategy = old_spec.get("migration", {}).get("strategy", "FullStop")
    new_strategy = resource["spec"].get("migration", {}).get("strategy")
    active = old_status.get("migration") if has_condition(old_status, "Migration") else None
    migration_action = None
    if active:
        p_mig = patch.get("migration")
        p_strategy = p_mig.get("strategy") if isinstance(p_mig, dict) else None
        if p_strategy is not None and p_strategy != old_strategy:
            errors = [e for e in errors if e["field"] != "spec.migration.strategy"]
            errors.append(err("spec.migration.strategy",
                              "cannot change migration strategy while a migration is in progress",
                              "invalid"))
        p_rt = patch.get("runtime")
        if p_rt is not None and p_rt != old_rt:
            errors = [e for e in errors if e["field"] != "spec.runtime"]
            warnings = [w for w in warnings if w["field"] != "spec.runtime"]
            if old_strategy == "LiveMigration" and p_rt == active.get("sourceRuntime"):
                migration_action = "rollback"
            else:
                errors.append(err("spec.runtime",
                                  "cannot change runtime version while a migration is in progress",
                                  "invalid"))
    elif old_rt is not None and new_rt is not None and old_rt != new_rt \
            and old_rt in RUNTIME_CATALOG and new_strategy is not None:
        errors.extend(version_change_errors(old_rt, new_rt, new_strategy))
        migration_action = "start"

    # immutability of storage size
    new_net = patch.get("network")
    if isinstance(new_net, dict) and isinstance(new_net.get("storage"), dict):
        new_size = new_net["storage"].get("size")
        if new_size is not None:
            _, nb = parse_memory(new_size)
            _, ob = parse_memory(old_spec.get("network", {}).get("storage", {}).get("size", "1Gi"))
            if nb is None or nb != ob:
                errors = [e for e in errors if e["field"] != "spec.network.storage.size"]
                errors.append(err("spec.network.storage.size",
                                  "field 'spec.network.storage.size' is immutable after creation",
                                  "immutable"))
    p_mgmt = patch.get("management")
    if isinstance(p_mgmt, dict) and p_mgmt.get("enabled") is not None:
        old_enabled = bool(old_spec.get("management", {}).get("enabled", False))
        if p_mgmt["enabled"] is not old_enabled:
            errors = [e for e in errors if e["field"] != "spec.management.enabled"]
            errors.append(err("spec.management.enabled",
                              "field 'spec.management.enabled' is immutable after creation",
                              "immutable"))
    if errors:
        fail(errors)

    new_inst = resource["spec"]["instances"]
    status = json.loads(json.dumps(old_status))
    status["stable"] = True  # transients were resolved by settle(); recomputed below
    if new_inst == 0 and old_inst > 0:
        set_condition(status, "GracefulShutdown")
        clear_condition(status, "Scaling")
        status["desiredInstancesOnResume"] = old_inst
        status["instances"] = {"ready": 0, "starting": 0, "stopped": old_inst}
        status["state"] = "Stopped"
        status["stable"] = True
    elif stopped and new_inst > 0:
        clear_condition(status, "GracefulShutdown")
        status.pop("desiredInstancesOnResume", None)
        status["instances"] = {"ready": 0, "starting": new_inst, "stopped": 0}
        status["state"] = "Running"
        status["stable"] = False
    elif new_inst > old_inst:
        set_condition(status, "Scaling", "True",
                      "scaling up from %d to %d instances" % (old_inst, new_inst))
        status["instances"] = {"ready": old_inst, "starting": new_inst - old_inst, "stopped": 0}
        status["state"] = "Running"
        status["stable"] = False
    elif 0 < new_inst < old_inst:
        set_condition(status, "Scaling", "True",
                      "scaling down from %d to %d instances" % (old_inst, new_inst))
        status["instances"] = {"ready": new_inst, "starting": 0, "stopped": 0}
        status["state"] = "Running"
        status["stable"] = False
    else:
        status["state"] = "Running" if new_inst > 0 else "Stopped"
    if migration_action == "start":
        set_condition(status, "Migration", "True", "")
        status["migration"] = {"sourceRuntime": old_rt,
                               "stage": STAGES[new_strategy][0],
                               "targetRuntime": new_rt}
    elif migration_action == "rollback":
        clear_condition(status, "Migration")
        status.pop("migration", None)
    sync_region_conditions(status, resource["spec"])
    status["stable"] = bool(status.get("stable", True)) and conditions_stable(status)
    resource["status"] = status
    state["meshes"][name] = resource
    save_state(state)
    new_cbr = resource["spec"].get("configBundleRef")
    out = render(resource)
    if new_cbr != old_cbr:
        out["status"]["configRefresh"] = {"currentRef": new_cbr, "pending": True,
                                          "previousRef": old_cbr}
    if warnings:
        out["warnings"] = sorted(warnings, key=lambda w: (w["field"], w["message"]))
    emit(out)


def cmd_create(args):
    doc = read_doc(args)
    warnings = []
    resource, errors = validate(doc, warnings=warnings)
    state = load_state()
    name = resource["metadata"].get("name")
    if name is not None and name in state["meshes"]:
        errors.append(err("metadata.name", "mesh %r already exists" % name, "duplicate"))
    if errors:
        fail(errors)

    resource["status"] = initial_status(resource["spec"]["instances"], resource["spec"])
    state["meshes"][name] = resource
    save_state(state)
    emit_resource(resource, warnings)


def cmd_list(args):
    state = load_state()
    items = [
        {"name": n, "status": {"state": state["meshes"][n].get("status", {}).get("state", "Running")}}
        for n in sorted(state["meshes"].keys())
    ]
    emit(items)


def need_name(args):
    if not args or args[0] == "":
        fail([err("metadata.name", "mesh name is required", "required")])
    return args[0]


def cmd_describe(args):
    name = need_name(args)
    state = load_state()
    if name not in state["meshes"]:
        fail([err("metadata.name", "mesh %r not found" % name, "not_found")])
    res = state["meshes"][name]
    if settle(res):
        save_state(state)
    emit(render(res))


def cmd_delete(args):
    name = need_name(args)
    state = load_state()
    if name not in state["meshes"]:
        fail([err("metadata.name", "mesh %r not found" % name, "not_found")])
    deps = sorted(v for v, r in state["vaults"].items()
                  if isinstance(r, dict) and r.get("spec", {}).get("meshRef") == name)
    if deps:
        fail([err("metadata.name",
                  "mesh %r cannot be deleted: referenced by vault(s) %s"
                  % (name, ", ".join(deps)), "conflict")])
    del state["meshes"][name]
    save_state(state)
    emit({"message": "mesh %r deleted" % name, "metadata": {"name": name}})


def cmd_migrate(args):
    name = need_name(args)
    state = load_state()
    if name not in state["meshes"]:
        fail([err("metadata.name", "mesh %r not found" % name, "not_found")])
    res = state["meshes"][name]
    settle(res)
    status = res["status"]
    mig = status.get("migration")
    if not has_condition(status, "Migration") or not isinstance(mig, dict):
        fail([err("status.migration", "no active migration for mesh '%s'" % name, "invalid")])
    strategy = res["spec"].get("migration", {}).get("strategy", "FullStop")
    stages = STAGES.get(strategy, ["Migrate"])
    stage = mig.get("stage")
    idx = stages.index(stage) if stage in stages else len(stages) - 1
    if idx + 1 < len(stages):
        mig["stage"] = stages[idx + 1]
    else:
        clear_condition(status, "Migration")
        status.pop("migration", None)
    status["stable"] = conditions_stable(status)
    save_state(state)
    emit(render(res))


def cmd_shell(args):
    name = need_name(args)
    state = load_state()
    if name not in state["meshes"]:
        fail([err("metadata.name", "mesh %r not found" % name, "not_found")])
    details = connection_details(state["meshes"][name])
    if details is None:
        fail([err("spec.exposure", "mesh '%s' has no exposure configured" % name, "invalid")])
    emit(details)


COMMANDS = {
    "shell": cmd_shell,
    "migrate": cmd_migrate,
    "create": cmd_create,
    "list": cmd_list,
    "describe": cmd_describe,
    "get": cmd_describe,
    "delete": cmd_delete,
    "update": cmd_update,
}


# ---------------------------------------------------------------- vaults

UPDATE_POLICIES = ("retain", "recreate")


def vault_validate(doc, state, existing=None):
    """Validate a vault document. `existing` is the stored vault on update."""
    errors = []
    meta = {}
    spec_out = {}

    metadata = doc.get("metadata")
    name = metadata.get("name") if isinstance(metadata, dict) else None
    if name is None or (isinstance(name, str) and name == ""):
        errors.append(err("metadata.name", "metadata.name is required", "required"))
    elif not isinstance(name, str) or not NAME_RE.match(name):
        errors.append(err("metadata.name",
                          "metadata.name must match ^[a-z0-9][a-z0-9-]*[a-z0-9]$", "invalid"))
    else:
        meta["name"] = name

    spec = doc.get("spec")
    if spec is None:
        spec = {}
    if not isinstance(spec, dict):
        errors.append(err("spec", "spec must be an object", "invalid"))
        spec = {}

    old_spec = existing.get("spec", {}) if existing else {}

    # meshRef
    mesh_ref = spec.get("meshRef")
    if mesh_ref is None or (isinstance(mesh_ref, str) and mesh_ref == ""):
        errors.append(err("spec.meshRef", "spec.meshRef is required", "required"))
    elif not isinstance(mesh_ref, str):
        errors.append(err("spec.meshRef", "spec.meshRef must be a string", "invalid"))
    elif existing is not None and mesh_ref != old_spec.get("meshRef"):
        errors.append(err("spec.meshRef",
                          "field 'spec.meshRef' is immutable after creation", "immutable"))
    elif mesh_ref not in state["meshes"]:
        errors.append(err("spec.meshRef",
                          "referenced mesh %r does not exist" % mesh_ref, "invalid"))
        spec_out["meshRef"] = mesh_ref
    else:
        spec_out["meshRef"] = mesh_ref

    # vaultName
    vname = spec.get("vaultName")
    if vname is None:
        vname = old_spec.get("vaultName") if existing is not None else meta.get("name")
        if vname is not None:
            spec_out["vaultName"] = vname
    elif not isinstance(vname, str) or vname == "":
        errors.append(err("spec.vaultName", "spec.vaultName must be a non-empty string",
                          "invalid"))
        vname = None
    elif existing is not None and vname != old_spec.get("vaultName"):
        errors.append(err("spec.vaultName",
                          "field 'spec.vaultName' is immutable after creation", "immutable"))
        vname = None
    else:
        spec_out["vaultName"] = vname

    # updatePolicy
    policy = spec.get("updatePolicy")
    if policy is None:
        spec_out["updatePolicy"] = "retain"
    elif not isinstance(policy, str) or policy not in UPDATE_POLICIES:
        errors.append(err("spec.updatePolicy",
                          "updatePolicy must be one of retain, recreate; got %r" % (policy,),
                          "invalid"))
    else:
        spec_out["updatePolicy"] = policy

    # templates
    tmpl = spec.get("template")
    tref = spec.get("templateRef")
    if tmpl is not None and not isinstance(tmpl, str):
        errors.append(err("spec.template", "spec.template must be a string", "invalid"))
        tmpl = None
    if tref is not None and not isinstance(tref, str):
        errors.append(err("spec.templateRef", "spec.templateRef must be a string", "invalid"))
        tref = None
    if tmpl is not None and tref is not None:
        errors.append(err("spec.template",
                          "spec.template and spec.templateRef are mutually exclusive",
                          "invalid"))
    else:
        if tmpl is not None:
            spec_out["template"] = tmpl
        if tref is not None:
            spec_out["templateRef"] = tref

    # duplicates
    if existing is None and meta.get("name") in state["vaults"]:
        errors.append(err("metadata.name", "vault %r already exists" % meta["name"],
                          "duplicate"))
    if isinstance(mesh_ref, str) and isinstance(vname, str):
        for other_name, other in sorted(state["vaults"].items()):
            if other_name == meta.get("name") or not isinstance(other, dict):
                continue
            ospec = other.get("spec", {})
            if ospec.get("meshRef") == mesh_ref and ospec.get("vaultName") == vname:
                errors.append(err("spec.vaultName",
                                  "vault %r already exists in mesh %r (vault %r)"
                                  % (vname, mesh_ref, other_name), "duplicate"))
                break

    return {"metadata": meta, "spec": spec_out}, errors


def vault_status(state, vault_res):
    mesh = state["meshes"].get(vault_res.get("spec", {}).get("meshRef"))
    stable = isinstance(mesh, dict) and bool(mesh.get("status", {}).get("stable", True))
    if stable:
        cond = {"message": "", "status": "True", "type": "Ready"}
    elif mesh is None:
        cond = {"message": "parent mesh %r not found" % vault_res["spec"].get("meshRef"),
                "status": "False", "type": "Ready"}
    else:
        cond = {"message": "parent mesh %r is not stable" % vault_res["spec"]["meshRef"],
                "status": "False", "type": "Ready"}
    return {"state": "Ready" if stable else "Pending", "conditions": [cond]}


def vault_render(vault_res):
    out = json.loads(json.dumps(vault_res))
    spec = out.get("spec", {})
    order = ["meshRef", "vaultName", "updatePolicy", "template", "templateRef"]
    out["spec"] = {k: spec[k] for k in order if k in spec}
    return {"metadata": out.get("metadata", {}), "spec": out["spec"],
            "status": out.get("status", {})}


def vault_need_name(args):
    if not args or args[0] == "":
        fail([err("metadata.name", "vault name is required", "required")])
    return args[0]


def vault_not_found(name):
    fail([err("metadata.name", "vault %r not found" % (name,), "not_found")])


def vault_cmd_create(args):
    doc = read_doc(args)
    state = load_state()
    res, errors = vault_validate(doc, state)
    if errors:
        fail(errors)
    res["status"] = vault_status(state, res)
    state["vaults"][res["metadata"]["name"]] = res
    save_state(state)
    emit(vault_render(res))


def vault_cmd_update(args):
    doc = read_doc(args)
    metadata = doc.get("metadata")
    name = metadata.get("name") if isinstance(metadata, dict) else None
    if name is None or (isinstance(name, str) and name == ""):
        fail([err("metadata.name", "metadata.name is required", "required")])
    state = load_state()
    if not isinstance(name, str) or name not in state["vaults"]:
        vault_not_found(name)
    stored = state["vaults"][name]
    patch = doc.get("spec")
    if patch is None:
        patch = {}
    if not isinstance(patch, dict):
        fail([err("spec", "spec must be an object", "invalid")])
    merged = dict(stored.get("spec", {}))
    # A newly provided template source replaces the other one.
    if patch.get("template") is not None and patch.get("templateRef") is None:
        merged.pop("templateRef", None)
    if patch.get("templateRef") is not None and patch.get("template") is None:
        merged.pop("template", None)
    for k, v in patch.items():
        if v is not None:
            merged[k] = v
    res, errors = vault_validate({"metadata": {"name": name}, "spec": merged}, state,
                                 existing=stored)
    if errors:
        fail(errors)
    res["status"] = vault_status(state, res)
    state["vaults"][name] = res
    save_state(state)
    emit(vault_render(res))


def vault_cmd_list(args):
    state = load_state()
    items = []
    for n in sorted(state["vaults"].keys()):
        st = vault_status(state, state["vaults"][n])
        items.append({"name": n, "status": {"state": st["state"]}})
    emit(items)


def vault_cmd_describe(args):
    name = vault_need_name(args)
    state = load_state()
    if name not in state["vaults"]:
        vault_not_found(name)
    res = state["vaults"][name]
    status = vault_status(state, res)
    if status != res.get("status"):
        res["status"] = status
        save_state(state)
    emit(vault_render(res))


def vault_cmd_delete(args):
    name = vault_need_name(args)
    state = load_state()
    if name not in state["vaults"]:
        vault_not_found(name)
    del state["vaults"][name]
    save_state(state)
    emit({"message": "vault %r deleted" % name, "metadata": {"name": name}})


VAULT_COMMANDS = {
    "create": vault_cmd_create,
    "list": vault_cmd_list,
    "describe": vault_cmd_describe,
    "get": vault_cmd_describe,
    "delete": vault_cmd_delete,
    "update": vault_cmd_update,
}

# ---------------------------------------------------------------- one-shot operations

ONESHOT_STORE = {"task": "tasks", "snapshot": "snapshots", "recovery": "recoveries"}
SCOPE_KEYS = ("stores", "blueprints", "tallies", "definitions", "procedures")


def _meta_name(doc, errors):
    metadata = doc.get("metadata")
    name = metadata.get("name") if isinstance(metadata, dict) else None
    if name is None or (isinstance(name, str) and name == ""):
        errors.append(err("metadata.name", "metadata.name is required", "required"))
        return None
    if not isinstance(name, str) or not NAME_RE.match(name):
        errors.append(err("metadata.name",
                          "metadata.name must match ^[a-z0-9][a-z0-9-]*[a-z0-9]$", "invalid"))
        return None
    return name


def _spec_obj(doc, errors):
    spec = doc.get("spec")
    if spec is None:
        return {}
    if not isinstance(spec, dict):
        errors.append(err("spec", "spec must be an object", "invalid"))
        return {}
    return spec


def _check_mesh_ref(spec, state, errors, out):
    ref = spec.get("meshRef")
    if ref is None or (isinstance(ref, str) and ref == ""):
        errors.append(err("spec.meshRef", "spec.meshRef is required", "invalid"))
        return None
    if not isinstance(ref, str):
        errors.append(err("spec.meshRef", "spec.meshRef must be a string", "invalid"))
        return None
    out["meshRef"] = ref
    if ref not in state["meshes"]:
        errors.append(err("spec.meshRef", "referenced mesh %r does not exist" % ref, "invalid"))
    return ref


def _check_scope(spec, errors, out):
    scope = spec.get("scope")
    if scope is None:
        return
    if not isinstance(scope, dict):
        errors.append(err("spec.scope", "scope must be an object", "invalid"))
        return
    sc_out = {}
    for key, val in scope.items():
        field = "spec.scope.%s" % key
        if key not in SCOPE_KEYS:
            errors.append(err(field, "unknown scope key %r; allowed: %s"
                              % (key, ", ".join(SCOPE_KEYS)), "invalid"))
            continue
        if val is None:
            continue
        if not isinstance(val, list) or \
                not all(isinstance(v, str) and v != "" for v in val):
            errors.append(err(field, "%s must be an array of non-empty strings" % key,
                              "invalid"))
            continue
        sc_out[key] = list(val)
    out["scope"] = sc_out


def _check_resources(spec, errors, out):
    resources = spec.get("resources")
    if resources is None:
        resources = {}
    if not isinstance(resources, dict):
        errors.append(err("spec.resources", "resources must be an object", "invalid"))
        resources = {}
    res_out = {}
    mem = validate_resource(resources.get("memory"), "memory", parse_memory,
                            {"limit": "1Gi", "request": "1Gi"}, errors)
    if mem is not None:
        res_out["memory"] = mem
    cpu = validate_resource(resources.get("cpu"), "cpu", parse_cpu, None, errors)
    if cpu is not None:
        res_out["cpu"] = cpu
    out["resources"] = res_out


def task_validate_spec(spec, state, errors):
    out = {}
    _check_mesh_ref(spec, state, errors, out)
    present = []
    empty = []
    for key in ("inline", "bundleRef"):
        val = spec.get(key)
        if val is None:
            continue
        if not isinstance(val, str):
            errors.append(err("spec." + key, "spec.%s must be a string" % key, "invalid"))
            continue
        if val.strip() == "":
            empty.append(key)
            continue
        present.append(key)
        out[key] = val
    if len(present) != 1:
        errors.append(err("spec", "exactly one of 'spec.inline' or 'spec.bundleRef' must be set",
                          "invalid"))
    else:
        for key in empty:
            errors.append(err("spec." + key, "spec.%s must not be empty" % key, "invalid"))
    return out


def snapshot_validate_spec(spec, state, errors):
    out = {}
    _check_mesh_ref(spec, state, errors, out)
    storage = spec.get("storage")
    if storage is not None:
        if not isinstance(storage, dict):
            errors.append(err("spec.storage", "storage must be an object", "invalid"))
        else:
            st_out = {}
            size = storage.get("size")
            if size is not None:
                s, _ = parse_memory(size)
                if s is None:
                    errors.append(err("spec.storage.size",
                                      "invalid storage size quantity: %r" % (size,), "invalid"))
                else:
                    st_out["size"] = s
            cls = storage.get("className")
            if cls is not None:
                if not isinstance(cls, str) or cls == "":
                    errors.append(err("spec.storage.className",
                                      "className must be a non-empty string", "invalid"))
                else:
                    st_out["className"] = cls
            out["storage"] = st_out
    _check_scope(spec, errors, out)
    _check_resources(spec, errors, out)
    return out


def recovery_validate_spec(spec, state, errors):
    out = {}
    mesh_ref = _check_mesh_ref(spec, state, errors, out)
    snap = spec.get("snapshotRef")
    if snap is None or (isinstance(snap, str) and snap == ""):
        errors.append(err("spec.snapshotRef", "spec.snapshotRef is required", "invalid"))
    elif not isinstance(snap, str):
        errors.append(err("spec.snapshotRef", "spec.snapshotRef must be a string", "invalid"))
    else:
        out["snapshotRef"] = snap
        snap_res = state["snapshots"].get(snap)
        if not isinstance(snap_res, dict):
            errors.append(err("spec.snapshotRef",
                              "referenced snapshot %r does not exist" % snap, "invalid"))
        elif mesh_ref is not None:
            owner = snap_res.get("spec", {}).get("meshRef")
            if owner != mesh_ref:
                errors.append(err("spec.snapshotRef",
                                  "snapshot '%s' belongs to mesh '%s', not '%s'"
                                  % (snap, owner, mesh_ref), "invalid"))
    _check_scope(spec, errors, out)
    _check_resources(spec, errors, out)
    return out


ONESHOT_VALIDATORS = {
    "task": task_validate_spec,
    "snapshot": snapshot_validate_spec,
    "recovery": recovery_validate_spec,
}

ONESHOT_SPEC_ORDER = {
    "task": ["meshRef", "inline", "bundleRef"],
    "snapshot": ["meshRef", "storage", "scope", "resources"],
    "recovery": ["meshRef", "snapshotRef", "scope", "resources"],
}


def oneshot_render(kind, res):
    out = json.loads(json.dumps(res))
    spec = out.get("spec", {})
    order = ONESHOT_SPEC_ORDER[kind]
    new_spec = {k: spec[k] for k in order if k in spec}
    new_spec.update({k: v for k, v in spec.items() if k not in new_spec})
    status = out.get("status", {})
    st = {"state": status.get("state", "Initializing")}
    if st["state"] in ("Failed", "Unknown") and status.get("detail"):
        st["detail"] = status["detail"]
    if kind == "snapshot" and st["state"] == "Succeeded" and status.get("storageRef"):
        st["storageRef"] = status["storageRef"]
    return {"metadata": out.get("metadata", {}), "spec": new_spec, "status": st}


def oneshot_need_name(kind, args):
    if not args or args[0] == "":
        fail([err("metadata.name", "%s name is required" % kind, "required")])
    return args[0]


def oneshot_not_found(kind, name):
    fail([err("metadata.name", "%s %r not found" % (kind, name), "not_found")])


def _same_value(new, old):
    if isinstance(new, bool) or isinstance(old, bool):
        return new == old and type(new) is type(old)
    if isinstance(new, int) and isinstance(old, str):
        return str(new) == old
    return new == old


def _diff_immutable(new, old, path, errors):
    """Report every field in `new` that differs from or is absent in `old`."""
    if isinstance(new, dict):
        if not isinstance(old, dict):
            errors.append(err(path, "field '%s' is immutable after creation" % path,
                              "immutable"))
            return
        for k, v in new.items():
            if v is None:
                continue
            sub = "%s.%s" % (path, k)
            if k not in old:
                errors.append(err(sub, "field '%s' is immutable after creation" % sub,
                                  "immutable"))
            else:
                _diff_immutable(v, old[k], sub, errors)
        return
    if not _same_value(new, old):
        errors.append(err(path, "field '%s' is immutable after creation" % path, "immutable"))


def make_oneshot_commands(kind):
    store = ONESHOT_STORE[kind]
    validator = ONESHOT_VALIDATORS[kind]

    def create(args):
        doc = read_doc(args)
        state = load_state()
        errors = []
        name = _meta_name(doc, errors)
        spec = _spec_obj(doc, errors)
        spec_out = validator(spec, state, errors)
        if name is not None and name in state[store]:
            errors.append(err("metadata.name", "%s %r already exists" % (kind, name),
                              "duplicate"))
        if errors:
            fail(errors)
        res = {"metadata": {"name": name}, "spec": spec_out,
               "status": {"state": "Initializing"}}
        state[store][name] = res
        save_state(state)
        emit(oneshot_render(kind, res))

    def update(args):
        doc = read_doc(args)
        metadata = doc.get("metadata")
        name = metadata.get("name") if isinstance(metadata, dict) else None
        if name is None or (isinstance(name, str) and name == ""):
            fail([err("metadata.name", "metadata.name is required", "required")])
        state = load_state()
        if not isinstance(name, str) or name not in state[store]:
            oneshot_not_found(kind, name)
        stored = state[store][name]
        patch = doc.get("spec")
        if patch is None:
            patch = {}
        if not isinstance(patch, dict):
            fail([err("spec", "spec must be an object", "invalid")])
        errors = []
        _diff_immutable(patch, stored.get("spec", {}), "spec", errors)
        if errors:
            fail(errors)
        emit(oneshot_render(kind, stored))

    def list_(args):
        state = load_state()
        emit([{"name": n,
               "status": {"state": state[store][n].get("status", {}).get("state",
                                                                         "Initializing")}}
              for n in sorted(state[store].keys())])

    def describe(args):
        name = oneshot_need_name(kind, args)
        state = load_state()
        if name not in state[store]:
            oneshot_not_found(kind, name)
        emit(oneshot_render(kind, state[store][name]))

    def delete(args):
        name = oneshot_need_name(kind, args)
        state = load_state()
        if name not in state[store]:
            oneshot_not_found(kind, name)
        if kind == "snapshot":
            deps = sorted(r for r, v in state["recoveries"].items()
                          if isinstance(v, dict) and v.get("spec", {}).get("snapshotRef") == name)
            if deps:
                fail([err("metadata.name",
                          "snapshot %r cannot be deleted: referenced by recovery(s) %s"
                          % (name, ", ".join(deps)), "conflict")])
        del state[store][name]
        save_state(state)
        emit({"message": "%s %r deleted" % (kind, name), "metadata": {"name": name}})

    def run(args):
        name = oneshot_need_name(kind, args)
        state = load_state()
        if name not in state[store]:
            oneshot_not_found(kind, name)
        res = state[store][name]
        status = res.setdefault("status", {})
        current = status.get("state", "Initializing")
        if current != "Initializing":
            fail([err("status.state",
                      "resource is in state '%s', expected 'Initializing'" % current,
                      "invalid")])
        status["state"] = "Running"
        final = oneshot_execute(kind, res, state)
        res["status"] = final
        save_state(state)
        emit(oneshot_render(kind, res))

    return {"create": create, "update": update, "list": list_, "describe": describe,
            "get": describe, "delete": delete, "run": run}


def oneshot_execute(kind, res, state):
    spec = res.get("spec", {})
    if kind == "task":
        inline = spec.get("inline")
        if isinstance(inline, str):
            for idx, line in enumerate(inline.splitlines(), start=1):
                cmd = line.strip()
                if cmd.startswith("FAIL:"):
                    reason = cmd[len("FAIL:"):].strip()
                    return {"state": "Failed",
                            "detail": "command %d failed: %s" % (idx, reason)}
        return {"state": "Succeeded"}

    mesh_ref = spec.get("meshRef")
    mesh = state["meshes"].get(mesh_ref)
    if not isinstance(mesh, dict):
        return {"state": "Failed", "detail": "referenced mesh %r does not exist" % mesh_ref}
    if not mesh.get("status", {}).get("stable", True):
        return {"state": "Unknown",
                "detail": "mesh %r is not stable; outcome cannot be determined" % mesh_ref}
    if kind == "recovery":
        snap = spec.get("snapshotRef")
        if snap not in state["snapshots"]:
            return {"state": "Failed", "detail": "referenced snapshot %r does not exist" % snap}
        return {"state": "Succeeded"}
    return {"state": "Succeeded",
            "storageRef": "snapshots/%s/%s" % (mesh_ref, res["metadata"]["name"])}


KINDS = {"mesh": COMMANDS, "vault": VAULT_COMMANDS}
for _kind in ONESHOT_STORE:
    KINDS[_kind] = make_oneshot_commands(_kind)


def main(argv):
    if len(argv) < 2 or argv[0] not in KINDS or argv[1] not in KINDS[argv[0]]:
        fail([err("", "usage: meshctl.py <mesh|vault|task|snapshot|recovery> "
                      "<create|list|describe|delete|update|run|migrate|shell> [args]", "invalid")])
    KINDS[argv[0]][argv[1]](argv[2:])


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 - never write to stderr
        emit({"errors": [err("", "internal error: %s" % exc, "invalid")]}, 1)
