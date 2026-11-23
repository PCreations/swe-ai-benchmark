#!/usr/bin/env python3
"""meshctl - manage mesh resources from YAML specs, printing JSON to stdout."""
import copy
import json
import os
import re
import sys

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*[a-z0-9]$")
SEMVER_RE = re.compile(r"^(0|[0-9]+)\.([0-9]+)\.([0-9]+)$")
MEM_RE = re.compile(r"^([0-9]+)(Ki|Mi|Gi|Ti)?$")
CPU_RE = re.compile(r"^([0-9]+)(m)?$")
MEM_MULT = {None: 1, "Ki": 1024, "Mi": 1024 ** 2, "Gi": 1024 ** 3, "Ti": 1024 ** 4}

STATE_ENV = "MESHCTL_STATE_FILE"
DEFAULT_STATE = ".meshctl_state.json"

DEFAULT_STORAGE_SIZE = "1Gi"
MAX_DEFAULT_REPLICATION = 3

# internal bookkeeping key stored with each mesh, never rendered
INTERNAL = "_internal"


class CliError(Exception):
    def __init__(self, errors):
        super().__init__("cli error")
        self.errors = errors


def err(field, message, etype):
    return {"field": field, "message": message, "type": etype}


def emit(obj):
    sys.stdout.write(json.dumps(obj, indent=2) + "\n")
    sys.stdout.flush()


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


# ---------------------------------------------------------------- parsing

def read_yaml(path):
    import yaml

    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        raise CliError([err("", "cannot read file %r: %s" % (path, exc), "parse")])
    try:
        docs = [d for d in yaml.safe_load_all(text)]
    except yaml.YAMLError as exc:
        raise CliError([err("", "invalid YAML: %s" % exc, "parse")])
    docs = [d for d in docs if d is not None] if len(docs) > 1 else docs
    if len(docs) != 1:
        raise CliError([err("", "expected exactly one YAML document", "parse")])
    doc = docs[0]
    if not isinstance(doc, dict):
        raise CliError([err("", "YAML document must be a mapping", "parse")])
    return doc


def parse_file_arg(args, op):
    path = None
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-f", "--filename", "--file"):
            if i + 1 >= len(args):
                raise CliError([err("", "option %s requires a path" % a, "parse")])
            path = args[i + 1]
            i += 2
            continue
        if a.startswith("--filename=") or a.startswith("--file="):
            path = a.split("=", 1)[1]
        elif a.startswith("-f") and len(a) > 2:
            path = a[2:]
        else:
            raise CliError([err("", "unexpected argument %r" % a, "invalid")])
        i += 1
    if path is None:
        raise CliError([err("", "%s requires -f <path>" % op, "parse")])
    return path


# ---------------------------------------------------------------- validation helpers

def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def parse_quantity(value, kind):
    """Return the numeric value in base units, or None if invalid."""
    if is_int(value):
        if value < 0:
            return None
        return value * (1000 if kind == "cpu" else 1)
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
    n = int(m.group(1))
    return n if m.group(2) else n * 1000


def normalize(raw, val, kind):
    """CPU quantities are normalized to millicores ("<n>m")."""
    if kind == "cpu" and val is not None:
        return "%dm" % val
    return raw


def is_empty(v):
    return v is None or (isinstance(v, str) and v.strip() == "") or v == {} or v == []


def find_forbidden(node, path, errors):
    if isinstance(node, dict):
        for k, v in node.items():
            p = "%s.%s" % (path, k)
            if k == "autoScaling":
                errors.append(err(p, "field 'autoScaling' is forbidden", "forbidden"))
            find_forbidden(v, p, errors)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            find_forbidden(v, "%s[%d]" % (path, i), errors)


def get_mapping(parent, key, path, errors):
    """Return parent[key] as a dict ({} when absent/null); record an error if not a mapping."""
    v = parent.get(key)
    if v is None:
        return {}
    if not isinstance(v, dict):
        errors.append(err(path, "%s must be a mapping" % path, "invalid"))
        return {}
    return v


def validate_name(doc, errors):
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


def default_replication(instances):
    # majority quorum of the instances, capped
    return max(1, min(instances // 2 + 1, MAX_DEFAULT_REPLICATION))


def quantity_in(value, kind, path, errors):
    """Validate a quantity; returns normalized value (or raw when invalid)."""
    val = parse_quantity(value, kind)
    if val is None:
        errors.append(err(path, "invalid %s quantity: %r" % (kind, value), "invalid"))
        return value
    return normalize(value, val, kind)


# ---------------------------------------------------------------- access (security model)

DIGEST_ALGORITHMS = ("SHA-256", "SHA-384", "SHA-512")
ENCRYPTION_SOURCES = ("None", "Secret", "Service")
CLIENT_MODES = ("None", "Authenticate", "Validate")
ACCESS_SECTIONS = ("authentication", "permissions", "encryption")


def deep_merge(base, patch):
    """Merge patch into a copy of base: mappings merge, null deletes, others replace."""
    out = copy.deepcopy(base) if isinstance(base, dict) else {}
    for k, v in patch.items():
        if v is None:
            out.pop(k, None)
        elif isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _has(d, key):
    return isinstance(d, dict) and d.get(key) is not None


def validate_access(raw, errors, explicit=None):
    """Validate the (merged) raw spec.access and return its normalized output form.

    The full merged state is always revalidated: fields that became forbidden
    through a change elsewhere are reported (clear them with null).
    """
    if explicit is None:
        explicit = raw
    P = "spec.access"
    out = {}
    if not isinstance(raw, dict):
        raw = {}
    sections = {}
    for sec in ACCESS_SECTIONS:
        v = raw.get(sec)
        if v is not None and not isinstance(v, dict):
            errors.append(err("%s.%s" % (P, sec), "%s.%s must be a mapping" % (P, sec), "invalid"))
            v = None
        sections[sec] = v or {}

    # authentication
    auth = sections["authentication"]
    enabled = auth.get("enabled")
    if enabled is None:
        enabled = True
    elif not isinstance(enabled, bool):
        errors.append(err(P + ".authentication.enabled",
                          P + ".authentication.enabled must be a boolean", "invalid"))
    auth_out = {"enabled": enabled}
    dpath = P + ".authentication.digestAlgorithm"
    cpath = P + ".credentialRef"
    digest = auth.get("digestAlgorithm")
    cred = raw.get("credentialRef")
    if enabled is False:
        if digest is not None:
            errors.append(err(dpath, "%s must not be set when authentication is disabled"
                              % dpath, "forbidden"))
        if cred is not None:
            errors.append(err(cpath, "%s must not be set when authentication is disabled"
                              % cpath, "forbidden"))
        cred = None
    else:
        if digest is None:
            digest = "SHA-256"
        elif digest not in DIGEST_ALGORITHMS:
            errors.append(err(dpath, "%s must be one of %s, got %r"
                              % (dpath, ", ".join(DIGEST_ALGORITHMS), digest), "invalid"))
        auth_out["digestAlgorithm"] = digest
        if cred is not None and not isinstance(cred, str):
            errors.append(err(cpath, "%s must be a string" % cpath, "invalid"))
    out["authentication"] = auth_out
    if cred is not None:
        out["credentialRef"] = cred

    # encryption
    enc = sections["encryption"]
    epath = P + ".encryption"
    source = enc.get("source")
    if source is None:
        source = "None"
    mode = enc.get("clientMode")
    if mode is None:
        mode = "None"
    enc_out = {"source": source, "clientMode": mode}
    source_ok = source in ENCRYPTION_SOURCES
    if not source_ok:
        errors.append(err(epath + ".source", "%s.source must be one of %s, got %r"
                          % (epath, ", ".join(ENCRYPTION_SOURCES), source), "invalid"))
    if mode not in CLIENT_MODES:
        errors.append(err(epath + ".clientMode", "%s.clientMode must be one of %s, got %r"
                          % (epath, ", ".join(CLIENT_MODES), mode), "invalid"))
    elif source == "None" and mode != "None":
        errors.append(err(epath + ".clientMode",
                          "%s.clientMode %r requires a certificate source; "
                          "with source 'None' it must be 'None'" % (epath, mode), "invalid"))
    needs = {"None": (), "Secret": ("certRef",), "Service": ("certServiceRef",)}
    for key in ("certRef", "certServiceRef"):
        val = enc.get(key)
        fpath = "%s.%s" % (epath, key)
        if not source_ok:
            if val is not None:
                enc_out[key] = val
            continue
        if key in needs[source]:
            if val is None or val == "":
                errors.append(err(fpath, "%s is required when source is %r" % (fpath, source),
                                  "required"))
            else:
                if not isinstance(val, str):
                    errors.append(err(fpath, "%s must be a string" % fpath, "invalid"))
                enc_out[key] = val
        elif val is not None:
            errors.append(err(fpath, "%s must not be set when source is %r" % (fpath, source),
                              "forbidden"))
    out["encryption"] = enc_out

    # permissions
    perm = sections["permissions"]
    ppath = P + ".permissions"
    penabled = perm.get("enabled")
    if penabled is None:
        penabled = False
    elif not isinstance(penabled, bool):
        errors.append(err(ppath + ".enabled", "%s.enabled must be a boolean" % ppath, "invalid"))
    perm_out = {"enabled": penabled}
    if penabled is True:
        rpath = ppath + ".roles"
        roles = perm.get("roles")
        if roles is None or roles == []:
            errors.append(err(rpath, "%s is required when permissions are enabled" % rpath,
                              "required"))
        elif not isinstance(roles, list):
            errors.append(err(rpath, "%s must be an array" % rpath, "invalid"))
        else:
            seen = set()
            dup = []
            for i, role in enumerate(roles):
                base = "%s[%d]" % (rpath, i)
                if not isinstance(role, dict):
                    errors.append(err(base, "%s must be an object" % base, "invalid"))
                    continue
                name = role.get("name")
                if name is None or name == "":
                    errors.append(err(base + ".name", "%s.name is required" % base, "required"))
                elif not isinstance(name, str):
                    errors.append(err(base + ".name", "%s.name must be a string" % base,
                                      "invalid"))
                else:
                    if name in seen and name not in dup:
                        dup.append(name)
                    seen.add(name)
                perms = role.get("permissions")
                if perms is None or perms == []:
                    errors.append(err(base + ".permissions", "%s.permissions is required" % base,
                                      "required"))
                elif not isinstance(perms, list) or not all(
                        isinstance(p, str) and p != "" for p in perms):
                    errors.append(err(base + ".permissions",
                                      "%s.permissions must be an array of non-empty strings"
                                      % base, "invalid"))
            if dup:
                errors.append(err(rpath, "duplicate role name(s): %s" % ", ".join(dup),
                                  "duplicate"))
            perm_out["roles"] = copy.deepcopy(roles)
    out["permissions"] = perm_out
    return out


# ---------------------------------------------------------------- exposure / management

EXPOSURE_TYPES = ("Gateway", "DirectPort", "Balancer")
EXPOSURE_ALLOWED = {
    "Gateway": ("hostname", "annotations"),
    "DirectPort": ("port", "directPort"),
    "Balancer": ("port",),
}
DEFAULT_EXPOSURE_PORT = 11222
GATEWAY_HTTPS_PORT = 443
MANAGEMENT_PORT = 9990


def validate_exposure(raw, errors):
    """Validate a (merged) spec.exposure mapping; returns normalized form."""
    P = "spec.exposure"
    out = {}
    etype = raw.get("type")
    if is_empty(etype):
        errors.append(err(P + ".type", "%s.type is required" % P, "required"))
        etype = None
    elif etype not in EXPOSURE_TYPES:
        errors.append(err(P + ".type", "%s.type must be one of %s, got %r"
                          % (P, ", ".join(EXPOSURE_TYPES), etype), "invalid"))
        out["type"] = etype
        etype = None
    else:
        out["type"] = etype
    if etype is None:
        for k, v in raw.items():
            if k != "type" and v is not None:
                out[k] = copy.deepcopy(v)
        return out
    allowed = EXPOSURE_ALLOWED[etype]
    for k, v in raw.items():
        if k == "type" or v is None:
            continue
        path = "%s.%s" % (P, k)
        if k not in allowed:
            errors.append(err(path, "field '%s' is forbidden when %s.type is '%s'"
                              % (path, P, etype), "forbidden"))
            continue
        if k == "hostname":
            if not isinstance(v, str) or v == "":
                errors.append(err(path, "%s must be a non-empty string" % path, "invalid"))
        elif k == "annotations":
            if not isinstance(v, dict) or not all(
                    isinstance(a, str) and isinstance(b, str) for a, b in v.items()):
                errors.append(err(path, "%s must be a map of string to string" % path,
                                  "invalid"))
        elif k in ("port", "directPort"):
            if not is_int(v) or v < 1 or v > 65535:
                errors.append(err(path, "%s must be an integer between 1 and 65535, got %r"
                                  % (path, v), "invalid"))
        out[k] = copy.deepcopy(v)
    if "port" in allowed and "port" not in out:
        out["port"] = DEFAULT_EXPOSURE_PORT
    return out


def _explicit_exposure(exp):
    """Best-effort explicit fields of a stored exposure (legacy state without raw)."""
    if not isinstance(exp, dict):
        return {}
    out = copy.deepcopy(exp)
    if out.get("port") == DEFAULT_EXPOSURE_PORT:
        out.pop("port")
    return out


def connection_details(name, spec):
    exp = spec.get("exposure")
    if not isinstance(exp, dict):
        return None
    etype = exp.get("type")
    if etype == "Gateway":
        host = exp.get("hostname") or "%s-gateway" % name
        return {"host": host, "port": GATEWAY_HTTPS_PORT, "protocol": "https"}
    if etype == "DirectPort":
        port = exp.get("directPort")
        if port is None:
            port = DEFAULT_EXPOSURE_PORT
        return {"host": name, "port": port, "protocol": "https"}
    if etype == "Balancer":
        port = exp.get("port")
        if port is None:
            port = DEFAULT_EXPOSURE_PORT
        return {"host": "%s-external" % name, "port": port, "protocol": "https"}
    return None


def management_enabled(spec):
    return (spec.get("management") or {}).get("enabled") is True


def validate_management_value(mgmt_in, errors):
    v = mgmt_in.get("enabled")
    if v is not None and not isinstance(v, bool):
        errors.append(err("spec.management.enabled", "spec.management.enabled must be a boolean",
                          "invalid"))
    return v


# ---------------------------------------------------------------- multi-region / policies

REGION_EXPOSE_TYPES = ("Internal", "DirectPort", "Balancer", "Gateway")
REGION_PROTOCOLS = ("TLSv1.2", "TLSv1.3")
KEY_STORES = ("transportKeyStore", "relayKeyStore", "trustStore")
KEY_STORE_FIELDS = ("secretRef", "alias", "filename")
DEFAULT_HEARTBEAT = {"enabled": True, "interval": 10000, "timeout": 30000}
AFFINITY_TYPES = ("preferred", "required")
AFFINITY_SCOPES = ("node", "zone")
TELEMETRY_TAG = "mesh.io/telemetry"
LABEL_TAGS = (("targetLabels", "mesh.io/targetLabels"),
              ("probeTargetLabels", "mesh.io/probeTargetLabels"),
              ("instanceLabels", "mesh.io/instanceLabels"))
REGION_CONDITIONS = ("DiscoveryRelayReady", "RegionViewFormed")


def _req_string(d, key, path, errors):
    v = d.get(key)
    if v is None or (isinstance(v, str) and v.strip() == ""):
        errors.append(err(path, "%s is required" % path, "required"))
        return None
    if not isinstance(v, str):
        errors.append(err(path, "%s must be a string" % path, "invalid"))
        return None
    return v


def validate_regions(raw, errors, warnings):
    """Validate spec.regions (already known to be non-null); return normalized form."""
    P = "spec.regions"
    if not isinstance(raw, dict):
        errors.append(err(P, "%s must be a mapping" % P, "invalid"))
        return {}
    out = {}
    local = raw.get("local")
    LP = P + ".local"
    if local is None:
        errors.append(err(LP, "%s is required" % LP, "required"))
    elif not isinstance(local, dict):
        errors.append(err(LP, "%s must be a mapping" % LP, "invalid"))
    else:
        lout = {}
        name = _req_string(local, "name", LP + ".name", errors)
        if name is not None:
            lout["name"] = name
        expose = local.get("expose")
        etype = None
        if expose is not None and not isinstance(expose, dict):
            errors.append(err(LP + ".expose", "%s.expose must be a mapping" % LP, "invalid"))
        else:
            etype = (expose or {}).get("type")
            tpath = LP + ".expose.type"
            if is_empty(etype):
                errors.append(err(tpath, "%s is required" % tpath, "required"))
                etype = None
            elif etype not in REGION_EXPOSE_TYPES:
                errors.append(err(tpath, "%s must be one of %s, got %r"
                                  % (tpath, ", ".join(REGION_EXPOSE_TYPES), etype), "invalid"))
                etype = None
            else:
                lout["expose"] = {"type": etype}
        if "maxRelayNodes" in local:
            mrn = local["maxRelayNodes"]
            mpath = LP + ".maxRelayNodes"
            if not is_int(mrn) or mrn <= 0:
                errors.append(err(mpath, "%s must be an integer greater than 0, got %r"
                                  % (mpath, mrn), "invalid"))
            else:
                lout["maxRelayNodes"] = mrn

        # encryption
        EP = LP + ".encryption"
        enc_present = "encryption" in local
        enc = local.get("encryption")
        if enc_present and not isinstance(enc, dict):
            errors.append(err(EP, "%s must be an object" % EP, "invalid"))
            enc = None
        if isinstance(enc, dict):
            eout = {}
            proto = enc.get("protocol")
            if proto is None:
                proto = "TLSv1.3"
            elif proto not in REGION_PROTOCOLS:
                errors.append(err(EP + ".protocol", "%s.protocol must be one of %s, got %r"
                                  % (EP, ", ".join(REGION_PROTOCOLS), proto), "invalid"))
            eout["protocol"] = proto
            for store in KEY_STORES:
                sv = enc.get(store)
                spath = "%s.%s" % (EP, store)
                if sv is None:
                    continue
                if not isinstance(sv, dict):
                    errors.append(err(spath, "%s must be an object" % spath, "invalid"))
                    continue
                sout = {}
                for f in KEY_STORE_FIELDS:
                    fv = _req_string(sv, f, "%s.%s" % (spath, f), errors)
                    if fv is not None:
                        sout[f] = fv
                eout[store] = sout
            if enc.get("trustStore") is None:
                warnings.append({"field": EP + ".trustStore",
                                 "message": "%s.trustStore is not set; remote region "
                                            "certificates will not be verified" % EP})
            lout["encryption"] = eout
        if etype == "Gateway" and not (isinstance(enc, dict)
                                       and enc.get("transportKeyStore") is not None):
            tp = EP + ".transportKeyStore"
            errors.append(err(tp, "%s is required when expose type is 'Gateway'" % tp,
                              "required"))

        # discovery
        DP = LP + ".discovery"
        disc_out = {"type": "relay", "heartbeat": dict(DEFAULT_HEARTBEAT)}
        disc_present = "discovery" in local
        disc = local.get("discovery")
        if disc_present and not isinstance(disc, dict):
            errors.append(err(DP, "%s must be an object" % DP, "invalid"))
        elif isinstance(disc, dict):
            dtype = disc.get("type")
            if dtype is not None:
                if dtype != "relay":
                    errors.append(err(DP + ".type", "%s.type must be 'relay', got %r"
                                      % (DP, dtype), "invalid"))
                disc_out["type"] = dtype
            hb = disc.get("heartbeat")
            HP = DP + ".heartbeat"
            if hb is not None and not isinstance(hb, dict):
                errors.append(err(HP, "%s must be an object" % HP, "invalid"))
            elif isinstance(hb, dict):
                hb_ok = True
                if hb.get("enabled") is not None:
                    if not isinstance(hb["enabled"], bool):
                        errors.append(err(HP + ".enabled", "%s.enabled must be a boolean" % HP,
                                          "invalid"))
                    disc_out["heartbeat"]["enabled"] = hb["enabled"]
                for f in ("interval", "timeout"):
                    if hb.get(f) is not None:
                        fv = hb[f]
                        if not is_int(fv) or fv <= 0:
                            errors.append(err("%s.%s" % (HP, f), "%s.%s must be a positive "
                                              "integer, got %r" % (HP, f, fv), "invalid"))
                            hb_ok = False
                        disc_out["heartbeat"][f] = fv
                if hb_ok:
                    iv = disc_out["heartbeat"]["interval"]
                    to = disc_out["heartbeat"]["timeout"]
                    if iv >= to:
                        errors.append(err(HP, "%s.interval (%d) must be less than %s.timeout (%d)"
                                          % (HP, iv, HP, to), "invalid"))
        lout["discovery"] = disc_out
        out["local"] = lout

    # remotes
    RP = P + ".remotes"
    remotes = raw.get("remotes")
    if remotes is not None:
        if not isinstance(remotes, list):
            errors.append(err(RP, "%s must be an array" % RP, "invalid"))
        else:
            rout = []
            seen = set()
            for i, r in enumerate(remotes):
                base = "%s[%d]" % (RP, i)
                if not isinstance(r, dict):
                    errors.append(err(base, "%s must be an object" % base, "invalid"))
                    continue
                entry = {}
                name = _req_string(r, "name", base + ".name", errors)
                if name is not None:
                    if name in seen:
                        errors.append(err(base + ".name", "duplicate remote name %r" % name,
                                          "duplicate"))
                    seen.add(name)
                    entry["name"] = name
                url = _req_string(r, "url", base + ".url", errors)
                if url is not None:
                    entry["url"] = url
                for f in ("credentialRef", "namespace", "clusterRef"):
                    fv = r.get(f)
                    if fv is None:
                        continue
                    if not isinstance(fv, str):
                        errors.append(err("%s.%s" % (base, f), "%s.%s must be a string"
                                          % (base, f), "invalid"))
                    entry[f] = fv
                rout.append(entry)
            out["remotes"] = rout
    return out


def validate_placement(raw, errors, present):
    P = "spec.placement"
    aff_out = {"type": "preferred", "scope": "node"}
    if present and not isinstance(raw, dict):
        errors.append(err(P, "%s must be an object" % P, "invalid"))
        return {"affinity": aff_out}
    raw = raw or {}
    if "affinity" in raw:
        aff = raw["affinity"]
        if not isinstance(aff, dict):
            errors.append(err(P + ".affinity", "%s.affinity must be an object" % P, "invalid"))
            return {"affinity": aff_out}
        for key, allowed in (("type", AFFINITY_TYPES), ("scope", AFFINITY_SCOPES)):
            v = aff.get(key)
            if v is None:
                continue
            if v not in allowed:
                path = "%s.affinity.%s" % (P, key)
                errors.append(err(path, "%s must be one of %s, got %r"
                                  % (path, ", ".join(allowed), v), "invalid"))
            aff_out[key] = v
    return {"affinity": aff_out}


def validate_extensions(raw, errors):
    P = "spec.extensions"
    if not isinstance(raw, list):
        errors.append(err(P, "%s must be an array" % P, "invalid"))
        return []
    out = []
    for i, e in enumerate(raw):
        base = "%s[%d]" % (P, i)
        if not isinstance(e, dict):
            errors.append(err(base, "%s must be an object" % base, "invalid"))
            continue
        url, art = e.get("url"), e.get("artifact")
        if (url is None) == (art is None):
            errors.append(err(base, "exactly one of 'url' or 'artifact' must be set", "invalid"))
        entry = {}
        for f in ("url", "artifact", "integrity"):
            fv = e.get(f)
            if fv is None:
                continue
            if not isinstance(fv, str):
                errors.append(err("%s.%s" % (base, f), "%s.%s must be a string" % (base, f),
                                  "invalid"))
            entry[f] = fv
        out.append(entry)
    return out


def validate_tags(tags, errors):
    if not isinstance(tags, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in tags.items()):
        errors.append(err("metadata.tags", "metadata.tags must be a map of string to string",
                          "invalid"))
        return False
    return True


def telemetry_probe(tags):
    tags = tags if isinstance(tags, dict) else {}
    flag = tags.get(TELEMETRY_TAG)
    enabled = not (isinstance(flag, str) and flag.strip().lower() == "false")
    if not enabled:
        return {"enabled": False}
    out = {"enabled": True}
    labels = {}
    for key, tag in LABEL_TAGS:
        v = tags.get(tag)
        if isinstance(v, str):
            labels[key] = [s.strip() for s in v.split(",") if s.strip() != ""]
    if labels:
        out["labels"] = labels
    return out


def set_region_conditions(status, multi):
    conds = cond_dict(status.get("conditions"))
    for t in REGION_CONDITIONS:
        if multi:
            conds.setdefault(t, ("False", ""))
        else:
            conds.pop(t, None)
    status["conditions"] = cond_list(conds)


# ---------------------------------------------------------------- create

def validate_resource_create(res, kind, errors, required_default):
    base = "spec.resources.%s" % kind
    if res is None:
        return dict(required_default) if required_default else None
    if not isinstance(res, dict):
        errors.append(err(base, "%s must be an object with 'limit' and 'request'" % kind, "invalid"))
        return None
    out = {}
    limit = res.get("limit")
    if is_empty(limit):
        errors.append(err(base + ".limit", "%s limit is required" % kind, "required"))
    else:
        out["limit"] = quantity_in(limit, kind, base + ".limit", errors)
    request = res.get("request")
    if request is None:
        if "limit" in out:
            out["request"] = out["limit"]
    else:
        out["request"] = quantity_in(request, kind, base + ".request", errors)
    return out


def check_resources(spec, errors):
    """Post-merge constraint: request must not exceed limit."""
    for kind, res in spec.get("resources", {}).items():
        if not isinstance(res, dict):
            continue
        lim, req = res.get("limit"), res.get("request")
        lv = parse_quantity(lim, kind) if lim is not None else None
        rv = parse_quantity(req, kind) if req is not None else None
        if lv is not None and rv is not None and rv > lv:
            errors.append(err("spec.resources.%s.request" % kind,
                              "%s request %r exceeds limit %r" % (kind, req, lim), "invalid"))


def check_replication(spec, errors):
    rf = spec.get("network", {}).get("replicationFactor")
    instances = spec.get("instances")
    if not is_int(rf) or not is_int(instances):
        return
    if rf >= 1 and instances > 0 and rf > instances:
        errors.append(err("spec.network.replicationFactor",
                          "spec.network.replicationFactor %d exceeds spec.instances %d"
                          % (rf, instances), "invalid"))


def validate_rf_value(rf, errors):
    path = "spec.network.replicationFactor"
    if not is_int(rf):
        errors.append(err(path, "%s must be a positive integer, got %r" % (path, rf), "invalid"))
        return False
    if rf < 1:
        errors.append(err(path, "%s %d must be at least 1" % (path, rf), "invalid"))
        return False
    return True


def validate_storage_fields(storage_in, errors, out):
    """Validate provided storage fields into out; returns out."""
    base = "spec.network.storage"
    if "size" in storage_in and storage_in["size"] is not None:
        out["size"] = quantity_in(storage_in["size"], "memory", base + ".size", errors)
    if "ephemeral" in storage_in and storage_in["ephemeral"] is not None:
        eph = storage_in["ephemeral"]
        if not isinstance(eph, bool):
            errors.append(err(base + ".ephemeral", "%s.ephemeral must be a boolean" % base, "invalid"))
        out["ephemeral"] = eph
    if "className" in storage_in and storage_in["className"] is not None:
        cn = storage_in["className"]
        if not isinstance(cn, str) or cn == "":
            errors.append(err(base + ".className",
                              "%s.className must be a non-empty string" % base, "invalid"))
        out["className"] = cn
    return out


def validate_create(doc):
    errors = []
    warnings = []
    name = validate_name(doc, errors)
    metadata = doc.get("metadata")
    tags = None
    if isinstance(metadata, dict) and metadata.get("tags") is not None:
        if validate_tags(metadata["tags"], errors):
            tags = dict(metadata["tags"])

    spec_in = doc.get("spec")
    if spec_in is None:
        spec_in = {}
    if not isinstance(spec_in, dict):
        errors.append(err("spec", "spec must be a mapping", "invalid"))
        spec_in = {}

    find_forbidden(spec_in, "spec", errors)
    spec = {}
    internal = {"replicationExplicit": False}

    # instances
    instances = spec_in.get("instances")
    if instances is None:
        spec["instances"] = 1
    else:
        if not is_int(instances) or instances < 1:
            errors.append(err("spec.instances", "spec.instances must be a positive integer", "invalid"))
        spec["instances"] = instances

    # runtime
    if spec_in.get("runtime") is not None:
        runtime = spec_in["runtime"]
        validate_runtime(runtime, errors)
        spec["runtime"] = runtime

    # resources
    resources_in = get_mapping(spec_in, "resources", "spec.resources", errors)
    resources = {}
    mem = validate_resource_create(resources_in.get("memory"), "memory", errors,
                                   {"limit": "1Gi", "request": "1Gi"})
    if mem is not None:
        resources["memory"] = mem
    cpu = validate_resource_create(resources_in.get("cpu"), "cpu", errors, None)
    if cpu is not None:
        resources["cpu"] = cpu
    spec["resources"] = resources

    # access
    access_in = get_mapping(spec_in, "access", "spec.access", errors)
    spec["access"] = validate_access(access_in, errors)
    internal["accessRaw"] = copy.deepcopy(access_in)

    # migration
    migration_in = get_mapping(spec_in, "migration", "spec.migration", errors)
    strategy = migration_in.get("strategy")
    if strategy is None:
        strategy = "FullStop"
    else:
        validate_strategy(strategy, errors)
    spec["migration"] = {"strategy": strategy}

    # network
    network_in = get_mapping(spec_in, "network", "spec.network", errors)
    storage_in = get_mapping(network_in, "storage", "spec.network.storage", errors)
    storage = validate_storage_fields(storage_in, errors, {})
    storage.setdefault("size", DEFAULT_STORAGE_SIZE)
    storage.setdefault("ephemeral", False)
    network = {"storage": storage}
    rf = network_in.get("replicationFactor")
    if rf is None:
        if is_int(spec["instances"]):
            network["replicationFactor"] = default_replication(spec["instances"])
    else:
        internal["replicationExplicit"] = True
        validate_rf_value(rf, errors)
        network["replicationFactor"] = rf
    spec["network"] = network

    regions = spec_in.get("regions")
    if regions is not None:
        spec["regions"] = validate_regions(regions, errors, warnings)

    spec["placement"] = validate_placement(spec_in.get("placement"), errors,
                                           "placement" in spec_in)

    if "configBundleRef" in spec_in:
        ref = spec_in["configBundleRef"]
        if not isinstance(ref, str):
            errors.append(err("spec.configBundleRef", "spec.configBundleRef must be a string",
                              "invalid"))
        else:
            spec["configBundleRef"] = ref

    if spec_in.get("extensions") is not None:
        spec["extensions"] = validate_extensions(spec_in["extensions"], errors)

    # exposure
    if spec_in.get("exposure") is not None:
        exposure_in = get_mapping(spec_in, "exposure", "spec.exposure", errors)
        if isinstance(spec_in.get("exposure"), dict):
            spec["exposure"] = validate_exposure(exposure_in, errors)
            internal["exposureRaw"] = copy.deepcopy(exposure_in)

    # management
    mgmt_in = get_mapping(spec_in, "management", "spec.management", errors)
    enabled = validate_management_value(mgmt_in, errors)
    spec["management"] = {"enabled": False if enabled is None else enabled}

    check_resources(spec, errors)
    check_replication(spec, errors)
    check_live_regions(spec, errors)
    return name, spec, internal, errors, tags, warnings


# ---------------------------------------------------------------- runtime catalog / migrations

RUNTIME_CATALOG = {
    "3.0.0": "deprecated",
    "3.1.0": "skipped",
    "3.1.1": "supported",
    "3.1.2": "supported",
    "4.0.0": "supported",
    "4.0.1": "supported",
    "4.0.2": "supported",
    "4.1.0": "supported",
    "4.1.1": "supported",
}
STRATEGIES = ("FullStop", "LiveMigration", "RollingPatch")
STAGES = {
    "FullStop": ["Migrate"],
    "RollingPatch": ["Migrate"],
    "LiveMigration": ["Prepare", "Sync", "Migrate", "Cleanup"],
}


def version_tuple(v):
    m = SEMVER_RE.match(v) if isinstance(v, str) else None
    return tuple(int(x) for x in m.groups()) if m else None


def validate_runtime(runtime, errors):
    if not isinstance(runtime, str) or not SEMVER_RE.match(runtime):
        errors.append(err("spec.runtime",
                          "spec.runtime must be a semantic version major.minor.patch", "invalid"))
        return False
    status = RUNTIME_CATALOG.get(runtime)
    if status is None:
        errors.append(err("spec.runtime", "runtime version '%s' is not supported; available "
                          "versions: %s" % (runtime, ", ".join(
                              v for v in RUNTIME_CATALOG if RUNTIME_CATALOG[v] != "skipped")),
                          "invalid"))
        return False
    if status == "skipped":
        errors.append(err("spec.runtime",
                          "runtime version '%s' is skipped and cannot be targeted" % runtime,
                          "invalid"))
        return False
    return True


def runtime_warnings(spec):
    runtime = spec.get("runtime")
    if isinstance(runtime, str) and RUNTIME_CATALOG.get(runtime) == "deprecated":
        return [{"field": "spec.runtime",
                 "message": "runtime version '%s' is deprecated" % runtime}]
    return []


def validate_strategy(strategy, errors):
    if strategy not in STRATEGIES:
        errors.append(err("spec.migration.strategy",
                          "spec.migration.strategy must be one of %s, got %r"
                          % (", ".join(STRATEGIES), strategy), "invalid"))


def regions_configured(spec):
    return spec.get("regions") is not None


def check_live_regions(spec, errors):
    if (spec.get("migration") or {}).get("strategy") == "LiveMigration" and regions_configured(spec):
        errors.append(err("spec.migration.strategy",
                          "LiveMigration strategy is not supported with multi-region topology",
                          "invalid"))


def migration_active(status):
    return cond_dict((status or {}).get("conditions")).get("Migration", ("False",))[0] == "True"


def check_version_change(stored, spec, status, errors):
    """Validate a runtime/strategy change. Returns 'start', 'rollback' or None."""
    old_rt = stored["spec"].get("runtime")
    new_rt = spec.get("runtime")
    old_strategy = (stored["spec"].get("migration") or {}).get("strategy", "FullStop")
    strategy = (spec.get("migration") or {}).get("strategy", "FullStop")
    if migration_active(status):
        if strategy != old_strategy:
            errors.append(err("spec.migration.strategy",
                              "cannot change migration strategy while a migration is in progress",
                              "invalid"))
        if new_rt == old_rt:
            return None
        mig = status.get("migration") or {}
        if old_strategy == "LiveMigration" and new_rt == mig.get("sourceRuntime"):
            return "rollback"
        errors.append(err("spec.runtime",
                          "cannot change runtime version while a migration is in progress",
                          "invalid"))
        return None
    if old_rt is None or new_rt is None or new_rt == old_rt:
        return None
    ov, nv = version_tuple(old_rt), version_tuple(new_rt)
    if ov is None or nv is None or RUNTIME_CATALOG.get(new_rt) not in ("supported", "deprecated"):
        return None
    ok = True
    if nv < ov:
        errors.append(err("spec.runtime", "version downgrade from '%s' to '%s' is not allowed"
                          % (old_rt, new_rt), "invalid"))
        ok = False
    if strategy == "RollingPatch":
        if nv[:2] != ov[:2]:
            errors.append(err("spec.runtime",
                              "RollingPatch strategy requires source and target to share the same "
                              "major and minor version ('%s' -> '%s')" % (old_rt, new_rt),
                              "invalid"))
            ok = False
        if nv[0] < 4:
            errors.append(err("spec.runtime",
                              "RollingPatch strategy requires target major version 4 or later, "
                              "got '%s'" % new_rt, "invalid"))
            ok = False
    return "start" if ok else None


def compute_stable(status):
    conds = cond_dict(status.get("conditions"))

    def st(t):
        return conds.get(t, (None,))[0]
    return (st("Healthy") == "True" and st("PrechecksPassed") == "True"
            and st("GracefulShutdown") in (None, "False")
            and st("Scaling") in (None, "False")
            and st("Migration") in (None, "False"))


def set_migration_condition(status, active):
    conds = cond_dict(status.get("conditions"))
    if active:
        conds["Migration"] = ("True", "")
    else:
        conds.pop("Migration", None)
        status.pop("migration", None)
    status["conditions"] = cond_list(conds)


# ---------------------------------------------------------------- update

def validate_update(doc, stored):
    """Validate a partial update and merge it into a copy of the stored mesh.

    Returns (merged_spec, internal, instances_provided, instances_null, errors).
    """
    errors = []
    spec = copy.deepcopy(stored["spec"])
    internal = copy.deepcopy(stored.get(INTERNAL, {}))

    spec_in = doc.get("spec")
    if spec_in is None:
        spec_in = {}
    if not isinstance(spec_in, dict):
        errors.append(err("spec", "spec must be a mapping", "invalid"))
        spec_in = {}
    find_forbidden(spec_in, "spec", errors)

    # instances
    instances_provided = "instances" in spec_in
    instances_null = instances_provided and spec_in["instances"] is None
    if instances_provided and not instances_null:
        inst = spec_in["instances"]
        if not is_int(inst) or inst < 0:
            errors.append(err("spec.instances",
                              "spec.instances must be a non-negative integer, got %r" % (inst,),
                              "invalid"))
        else:
            spec["instances"] = inst

    # runtime
    if spec_in.get("runtime") is not None:
        runtime = spec_in["runtime"]
        validate_runtime(runtime, errors)
        spec["runtime"] = runtime

    # resources
    resources_in = get_mapping(spec_in, "resources", "spec.resources", errors)
    resources = spec.setdefault("resources", {})
    for kind in ("memory", "cpu"):
        if resources_in.get(kind) is None:
            continue
        base = "spec.resources.%s" % kind
        res_in = resources_in[kind]
        if not isinstance(res_in, dict):
            errors.append(err(base, "%s must be an object with 'limit' and 'request'" % kind,
                              "invalid"))
            continue
        target = resources.get(kind)
        if target is None:
            # new resource block: same rules as create
            new = validate_resource_create(res_in, kind, errors, None)
            if new is not None:
                resources[kind] = new
            continue
        if res_in.get("limit") is not None:
            if is_empty(res_in["limit"]):
                errors.append(err(base + ".limit", "%s limit is required" % kind, "required"))
            else:
                target["limit"] = quantity_in(res_in["limit"], kind, base + ".limit", errors)
        if res_in.get("request") is not None:
            target["request"] = quantity_in(res_in["request"], kind, base + ".request", errors)

    # access
    access_in = get_mapping(spec_in, "access", "spec.access", errors)
    # The update merges onto the stored effective state (defaults included) and
    # the whole merged result is revalidated.
    base_raw = copy.deepcopy(spec.get("access") or {})
    # sections given as non-mappings are reported by validate_access
    merged_raw = deep_merge(base_raw, access_in)
    spec["access"] = validate_access(merged_raw, errors, explicit=access_in)
    internal["accessRaw"] = merged_raw

    # migration
    migration_in = get_mapping(spec_in, "migration", "spec.migration", errors)
    if migration_in.get("strategy") is not None:
        strategy = migration_in["strategy"]
        validate_strategy(strategy, errors)
        spec.setdefault("migration", {})["strategy"] = strategy

    # network
    network_in = get_mapping(spec_in, "network", "spec.network", errors)
    network = spec.setdefault("network", {})
    storage_in = get_mapping(network_in, "storage", "spec.network.storage", errors)
    storage = network.setdefault("storage", {})
    old_size = storage.get("size")
    new_fields = validate_storage_fields(storage_in, errors, {})
    if "size" in new_fields:
        new_size = new_fields.pop("size")
        nv = parse_quantity(new_size, "memory")
        ov = parse_quantity(old_size, "memory") if old_size is not None else None
        if nv is not None and nv != ov:
            errors.append(err("spec.network.storage.size",
                              "field 'spec.network.storage.size' is immutable after creation",
                              "immutable"))
    storage.update(new_fields)

    rf_in = network_in.get("replicationFactor")
    if rf_in is not None:
        internal["replicationExplicit"] = True
        validate_rf_value(rf_in, errors)
        network["replicationFactor"] = rf_in

    extras = {"warnings": [], "refresh": None, "tags": None}
    metadata = doc.get("metadata")
    if isinstance(metadata, dict) and "tags" in metadata:
        tags_in = metadata["tags"]
        old_tags = (stored.get("metadata") or {}).get("tags") or {}
        if tags_in is None:
            extras["tags"] = {}
        elif not isinstance(tags_in, dict):
            validate_tags(tags_in, errors)
        else:
            merged_tags = dict(old_tags)
            for k, v in tags_in.items():
                if v is None:
                    merged_tags.pop(k, None)
                else:
                    merged_tags[k] = v
            if validate_tags(merged_tags, errors):
                extras["tags"] = merged_tags

    if "regions" in spec_in:
        r_in = spec_in["regions"]
        if r_in is None:
            spec.pop("regions", None)
        elif not isinstance(r_in, dict):
            errors.append(err("spec.regions", "spec.regions must be a mapping", "invalid"))
        else:
            old_r = spec.get("regions") if isinstance(spec.get("regions"), dict) else {}
            spec["regions"] = deep_merge(old_r, r_in)
    if isinstance(spec.get("regions"), dict):
        spec["regions"] = validate_regions(spec["regions"], errors, extras["warnings"])

    if "placement" in spec_in:
        p_in = spec_in["placement"]
        if p_in is None:
            spec["placement"] = validate_placement(None, errors, False)
        elif not isinstance(p_in, dict):
            validate_placement(p_in, errors, True)
        else:
            old_p = spec.get("placement") if isinstance(spec.get("placement"), dict) else {}
            spec["placement"] = validate_placement(deep_merge(old_p, p_in), errors, True)
    else:
        spec["placement"] = validate_placement(spec.get("placement"), errors, False)

    if "configBundleRef" in spec_in:
        old_ref = spec.get("configBundleRef")
        new_ref = spec_in["configBundleRef"]
        if new_ref is not None and not isinstance(new_ref, str):
            errors.append(err("spec.configBundleRef", "spec.configBundleRef must be a string",
                              "invalid"))
        else:
            if new_ref is None:
                spec.pop("configBundleRef", None)
            else:
                spec["configBundleRef"] = new_ref
            if new_ref != old_ref:
                extras["refresh"] = {"currentRef": new_ref, "pending": True,
                                     "previousRef": old_ref}

    if "extensions" in spec_in:
        x_in = spec_in["extensions"]
        if x_in is None:
            spec.pop("extensions", None)
        else:
            spec["extensions"] = validate_extensions(x_in, errors)

    # exposure
    if "exposure" in spec_in:
        exp_in = spec_in["exposure"]
        if exp_in is None:
            spec.pop("exposure", None)
            internal.pop("exposureRaw", None)
        elif not isinstance(exp_in, dict):
            errors.append(err("spec.exposure", "spec.exposure must be a mapping", "invalid"))
        else:
            # Merge onto the stored explicit (non-defaulted) exposure fields and
            # revalidate the whole merged state, so fields that become forbidden
            # under a new mode are reported.
            old_raw = internal.get("exposureRaw")
            if not isinstance(old_raw, dict):
                old_raw = _explicit_exposure(spec.get("exposure"))
            merged = deep_merge(old_raw, exp_in)
            spec["exposure"] = validate_exposure(merged, errors)
            internal["exposureRaw"] = merged

    # management (immutable)
    old_enabled = management_enabled(stored["spec"])
    mgmt_in = get_mapping(spec_in, "management", "spec.management", errors)
    new_enabled = validate_management_value(mgmt_in, errors)
    if isinstance(new_enabled, bool) and new_enabled != old_enabled:
        errors.append(err("spec.management.enabled",
                          "field 'spec.management.enabled' is immutable after creation",
                          "immutable"))
    spec["management"] = {"enabled": old_enabled}

    return spec, internal, instances_provided, instances_null, errors, extras


# ---------------------------------------------------------------- status

def cond_list(conds):
    """conds: dict type -> (status, message). Returns sorted array."""
    return [{"type": t, "status": conds[t][0], "message": conds[t][1]} for t in sorted(conds)]


def cond_dict(arr):
    return {c["type"]: (c["status"], c.get("message", "")) for c in arr or []}


def initial_status(instances):
    return {
        "state": "Running" if instances > 0 else "Stopped",
        "stable": True,
        "instances": {"ready": instances, "starting": 0, "stopped": 0},
        "conditions": cond_list({"Healthy": ("True", ""), "PrechecksPassed": ("True", "")}),
    }


def settle(status):
    """Resolve transient states: starting instances become ready, Scaling disappears."""
    status = copy.deepcopy(status)
    inst = status.setdefault("instances", {"ready": 0, "starting": 0, "stopped": 0})
    inst["ready"] = inst.get("ready", 0) + inst.get("starting", 0)
    inst["starting"] = 0
    inst.setdefault("stopped", 0)
    conds = cond_dict(status.get("conditions"))
    conds.pop("Scaling", None)
    status["conditions"] = cond_list(conds)
    status["stable"] = compute_stable(status)
    return status


def transition(status, old, new):
    """Compute the status following a change of instance count from old to new."""
    status = copy.deepcopy(status)
    conds = cond_dict(status.get("conditions"))
    inst = status["instances"]
    if old == new:
        return status
    if new == 0:
        conds["GracefulShutdown"] = ("True", "")
        status["desiredInstancesOnResume"] = old
        status["instances"] = {"ready": 0, "starting": 0, "stopped": old}
        status["state"] = "Stopped"
        status["stable"] = False
    elif old == 0:
        conds.pop("GracefulShutdown", None)
        status.pop("desiredInstancesOnResume", None)
        status["instances"] = {"ready": 0, "starting": new, "stopped": 0}
        status["state"] = "Running"
        status["stable"] = False
    elif new > old:
        conds["Scaling"] = ("True", "scaling up from %d to %d instances" % (old, new))
        status["instances"] = {"ready": old, "starting": new - old, "stopped": 0}
        status["state"] = "Running"
        status["stable"] = False
    else:
        conds["Scaling"] = ("True", "scaling down from %d to %d instances" % (old, new))
        status["instances"] = {"ready": new, "starting": 0, "stopped": 0}
        status["state"] = "Running"
        status["stable"] = False
    status["conditions"] = cond_list(conds)
    if conds.get("Migration", ("False",))[0] == "True":
        status["stable"] = False
    del inst
    return status


# ---------------------------------------------------------------- rendering

def render(mesh):
    out = {k: copy.deepcopy(v) for k, v in mesh.items() if k != INTERNAL}
    storage = out.get("spec", {}).get("network", {}).get("storage")
    if isinstance(storage, dict) and storage.get("ephemeral") is True:
        out["spec"]["network"]["storage"] = {"ephemeral": True}
    spec = out.get("spec", {})
    name = (out.get("metadata") or {}).get("name")
    status = out.setdefault("status", {})
    status.pop("connectionDetails", None)
    status.pop("managementConnectionDetails", None)
    details = connection_details(name, spec)
    if details is not None:
        status["connectionDetails"] = details
    if isinstance(spec, dict) and "placement" not in spec:
        spec["placement"] = {"affinity": {"type": "preferred", "scope": "node"}}
    status["telemetryProbe"] = telemetry_probe((out.get("metadata") or {}).get("tags"))
    if management_enabled(spec):
        status["managementConnectionDetails"] = {"host": "%s-admin" % name,
                                                 "port": MANAGEMENT_PORT, "protocol": "https"}
    return out


# ---------------------------------------------------------------- commands

def cmd_create(args):
    path = parse_file_arg(args, "create")
    doc = read_yaml(path)
    name, spec, internal, errors, tags, warnings = validate_create(doc)
    state = load_state()
    if name is not None and name in state["meshes"]:
        errors.append(err("metadata.name", "mesh %r already exists" % name, "duplicate"))
    if errors:
        raise CliError(_sorted_errors(errors))

    metadata = {"name": name}
    if tags is not None:
        metadata["tags"] = tags
    status = initial_status(spec["instances"])
    set_region_conditions(status, regions_configured(spec))
    resource = {
        "metadata": metadata,
        "spec": spec,
        "status": status,
        INTERNAL: internal,
    }
    state["meshes"][name] = resource
    save_state(state)
    return with_warnings(render(resource), runtime_warnings(spec) + warnings)


def cmd_update(args):
    path = parse_file_arg(args, "update")
    doc = read_yaml(path)
    errors = []
    name = validate_name(doc, errors)
    if errors:
        raise CliError(_sorted_errors(errors))
    state = load_state()
    stored = state["meshes"].get(name)
    if stored is None:
        raise CliError([err("metadata.name", "mesh %r not found" % name, "not_found")])

    status = settle(stored.get("status") or initial_status(stored["spec"].get("instances", 1)))
    old = stored["spec"].get("instances", 1)
    spec, internal, provided, is_null, errors, extras = validate_update(doc, stored)

    stopped = old == 0 and "GracefulShutdown" in cond_dict(status.get("conditions"))
    # Setting spec.instances to null on a stopped mesh resumes it to the
    # remembered instance count; omitting it (or an explicit 0) keeps it shut
    # down, preserving the GracefulShutdown condition.
    if stopped and is_null:
        target = status.get("desiredInstancesOnResume")
        if is_int(target) and target > 0:
            spec["instances"] = target
    new = spec.get("instances", old)

    # A defaulted replication factor follows the instance count down rather than
    # blocking a scale-down.
    network = spec.setdefault("network", {})
    if (not internal.get("replicationExplicit") and is_int(new) and new > 0
            and is_int(network.get("replicationFactor")) and network["replicationFactor"] > new):
        network["replicationFactor"] = default_replication(new)

    check_resources(spec, errors)
    check_replication(spec, errors)
    check_live_regions(spec, errors)
    action = check_version_change(stored, spec, status, errors)
    if errors:
        raise CliError(_sorted_errors(errors))

    old_rt = stored["spec"].get("runtime")
    stored["spec"] = spec
    stored[INTERNAL] = internal
    if extras["tags"] is not None:
        md = stored.setdefault("metadata", {"name": name})
        if extras["tags"]:
            md["tags"] = extras["tags"]
        else:
            md.pop("tags", None)
    set_region_conditions(status, regions_configured(spec))
    if action == "start":
        strategy = (spec.get("migration") or {}).get("strategy", "FullStop")
        set_migration_condition(status, True)
        status["migration"] = {"sourceRuntime": old_rt, "stage": STAGES[strategy][0],
                               "targetRuntime": spec["runtime"]}
    elif action == "rollback":
        set_migration_condition(status, False)
    status["stable"] = compute_stable(status)
    stored["status"] = transition(status, old, new)
    state["meshes"][name] = stored
    save_state(state)
    out = render(stored)
    if extras["refresh"] is not None:
        out["status"]["configRefresh"] = extras["refresh"]
    return with_warnings(out, runtime_warnings(spec) + extras["warnings"])


def with_warnings(out, warnings):
    if warnings:
        out["warnings"] = sorted(warnings, key=lambda w: (w["field"], w["message"]))
    return out


def cmd_migrate(args):
    name = _single_name(args, "migrate")
    state = load_state()
    mesh = state["meshes"].get(name)
    if mesh is None:
        raise CliError([err("metadata.name", "mesh %r not found" % name, "not_found")])
    status = settle(mesh.get("status") or initial_status(mesh["spec"].get("instances", 1)))
    mig = status.get("migration")
    if not migration_active(status) or not isinstance(mig, dict):
        raise CliError([err("status.migration", "no active migration for mesh '%s'" % name,
                            "invalid")])
    strategy = (mesh["spec"].get("migration") or {}).get("strategy", "FullStop")
    stages = STAGES.get(strategy, ["Migrate"])
    stage = mig.get("stage")
    idx = stages.index(stage) if stage in stages else len(stages) - 1
    if idx + 1 < len(stages):
        mig["stage"] = stages[idx + 1]
    else:
        set_migration_condition(status, False)
    status["stable"] = compute_stable(status)
    mesh["status"] = status
    save_state(state)
    return render(mesh)


def cmd_list(args):
    if args:
        raise CliError([err("", "list takes no arguments", "invalid")])
    meshes = load_state()["meshes"]
    return [
        {"name": n, "status": {"state": meshes[n].get("status", {}).get("state", "Running")}}
        for n in sorted(meshes)
    ]


def _single_name(args, op):
    if len(args) != 1:
        raise CliError([err("metadata.name", "%s requires exactly one mesh name" % op, "required")])
    return args[0]


def cmd_describe(args):
    name = _single_name(args, "describe")
    state = load_state()
    meshes = state["meshes"]
    if name not in meshes:
        raise CliError([err("metadata.name", "mesh %r not found" % name, "not_found")])
    mesh = meshes[name]
    if "status" in mesh:
        settled = settle(mesh["status"])
        if settled != mesh["status"]:
            mesh["status"] = settled
            save_state(state)
    return render(mesh)


def cmd_delete(args):
    name = _single_name(args, "delete")
    state = load_state()
    if name not in state["meshes"]:
        raise CliError([err("metadata.name", "mesh %r not found" % name, "not_found")])
    dependents = sorted(v for v, vr in state.get("vaults", {}).items()
                        if vr.get("spec", {}).get("meshRef") == name)
    if dependents:
        raise CliError([err("metadata.name",
                            "mesh %r cannot be deleted: referenced by vault(s) %s"
                            % (name, ", ".join(dependents)), "conflict")])
    del state["meshes"][name]
    save_state(state)
    return {"message": "mesh %r deleted" % name, "metadata": {"name": name}}


def cmd_shell(args):
    name = _single_name(args, "shell")
    mesh = load_state()["meshes"].get(name)
    if mesh is None:
        raise CliError([err("metadata.name", "mesh %r not found" % name, "not_found")])
    details = connection_details(name, mesh.get("spec") or {})
    if details is None:
        raise CliError([err("spec.exposure", "mesh '%s' has no exposure configured" % name,
                            "invalid")])
    return details


COMMANDS = {
    "shell": cmd_shell,
    "create": cmd_create,
    "list": cmd_list,
    "describe": cmd_describe,
    "delete": cmd_delete,
    "update": cmd_update,
    "migrate": cmd_migrate,
}


# ---------------------------------------------------------------- vaults

VAULT_POLICIES = ("retain", "recreate")
VAULT_SPEC_ORDER = ("meshRef", "vaultName", "updatePolicy", "template", "templateRef")


def _vault_spec_in(doc, errors):
    spec_in = doc.get("spec")
    if spec_in is None:
        return {}
    if not isinstance(spec_in, dict):
        errors.append(err("spec", "spec must be a mapping", "invalid"))
        return {}
    return spec_in


def _check_mesh_ref(state, mesh_ref, errors):
    if mesh_ref not in state["meshes"]:
        errors.append(err("spec.meshRef",
                          "spec.meshRef: mesh %r does not exist" % (mesh_ref,), "invalid"))


def _check_vault_common(spec, errors):
    policy = spec.get("updatePolicy")
    if policy not in VAULT_POLICIES:
        errors.append(err("spec.updatePolicy",
                          "spec.updatePolicy must be one of 'retain', 'recreate', got %r"
                          % (policy,), "invalid"))
    for key in ("template", "templateRef"):
        v = spec.get(key)
        if v is not None and not isinstance(v, str):
            errors.append(err("spec." + key, "spec.%s must be a string" % key, "invalid"))
    if spec.get("template") is not None and spec.get("templateRef") is not None:
        errors.append(err("spec.template",
                          "spec.template and spec.templateRef are mutually exclusive; "
                          "set at most one", "invalid"))


def _sorted_errors(errors):
    return sorted(errors, key=lambda e: (e["field"], e["type"]))


def mesh_is_stable(mesh):
    """A mesh is stable for its vaults unless it is shut down or scaling.

    Resuming from a graceful shutdown makes the mesh available again right away.
    """
    if not mesh:
        return False
    status = mesh.get("status") or {}
    if status.get("stable", True):
        return True
    conds = cond_dict(status.get("conditions"))
    if (status.get("state") == "Stopped" or "GracefulShutdown" in conds or "Scaling" in conds
            or conds.get("Migration", ("False",))[0] == "True"):
        return False
    return True


def vault_status(state, vault):
    mesh = state["meshes"].get(vault.get("spec", {}).get("meshRef"))
    stable = mesh_is_stable(mesh)
    ready = "True" if stable else "False"
    return {
        "conditions": [{"message": "", "status": ready, "type": "Ready"}],
        "state": "Ready" if stable else "Pending",
    }


def render_vault(state, vault):
    out = {"metadata": copy.deepcopy(vault["metadata"]),
           "spec": {k: vault["spec"][k] for k in VAULT_SPEC_ORDER if vault["spec"].get(k) is not None}}
    out["status"] = vault_status(state, vault)
    return out


def _vault_not_found(name):
    return CliError([err("metadata.name", "vault %r not found" % name, "not_found")])


def cmd_vault_create(args):
    path = parse_file_arg(args, "create")
    doc = read_yaml(path)
    errors = []
    name = validate_name(doc, errors)
    spec_in = _vault_spec_in(doc, errors)
    state = load_state()

    spec = {}
    mesh_ref = spec_in.get("meshRef")
    if mesh_ref is None or mesh_ref == "":
        errors.append(err("spec.meshRef", "spec.meshRef is required", "required"))
    elif not isinstance(mesh_ref, str):
        errors.append(err("spec.meshRef", "spec.meshRef must be a string", "invalid"))
    else:
        spec["meshRef"] = mesh_ref
        _check_mesh_ref(state, mesh_ref, errors)

    vault_name = spec_in.get("vaultName")
    if vault_name is None:
        vault_name = name
    elif not isinstance(vault_name, str) or vault_name == "":
        errors.append(err("spec.vaultName", "spec.vaultName must be a non-empty string", "invalid"))
    spec["vaultName"] = vault_name

    policy = spec_in.get("updatePolicy")
    spec["updatePolicy"] = "retain" if policy is None else policy
    for key in ("template", "templateRef"):
        if spec_in.get(key) is not None:
            spec[key] = spec_in[key]
    _check_vault_common(spec, errors)

    vaults = state["vaults"]
    if name is not None and name in vaults:
        errors.append(err("metadata.name", "vault %r already exists" % name, "duplicate"))
    if isinstance(mesh_ref, str) and isinstance(vault_name, str):
        for other_name, other in sorted(vaults.items()):
            if other_name == name:
                continue
            o = other.get("spec", {})
            if o.get("meshRef") == mesh_ref and o.get("vaultName") == vault_name:
                errors.append(err("spec.vaultName",
                                  "vault %r already exists in mesh %r (defined by vault %r)"
                                  % (vault_name, mesh_ref, other_name), "duplicate"))
                break
    if errors:
        raise CliError(_sorted_errors(errors))

    vault = {"metadata": {"name": name}, "spec": spec}
    vault["status"] = vault_status(state, vault)
    vaults[name] = vault
    save_state(state)
    return render_vault(state, vault)


def cmd_vault_update(args):
    path = parse_file_arg(args, "update")
    doc = read_yaml(path)
    errors = []
    name = validate_name(doc, errors)
    if errors:
        raise CliError(_sorted_errors(errors))
    state = load_state()
    stored = state["vaults"].get(name)
    if stored is None:
        raise _vault_not_found(name)
    spec_in = _vault_spec_in(doc, errors)
    spec = copy.deepcopy(stored["spec"])

    for key in ("meshRef", "vaultName"):
        if spec_in.get(key) is not None and spec_in[key] != spec.get(key):
            errors.append(err("spec." + key,
                              "field 'spec.%s' is immutable after creation" % key, "immutable"))
    ref_in = spec_in.get("meshRef")
    _check_mesh_ref(state, ref_in if isinstance(ref_in, str) else spec.get("meshRef"), errors)

    if spec_in.get("updatePolicy") is not None:
        spec["updatePolicy"] = spec_in["updatePolicy"]
    for key in ("template", "templateRef"):
        if key in spec_in:
            if spec_in[key] is None:
                spec.pop(key, None)
            else:
                spec[key] = spec_in[key]
    _check_vault_common(spec, errors)
    if errors:
        raise CliError(_sorted_errors(errors))

    stored["spec"] = spec
    stored["status"] = vault_status(state, stored)
    save_state(state)
    return render_vault(state, stored)


def cmd_vault_list(args):
    if args:
        raise CliError([err("", "list takes no arguments", "invalid")])
    state = load_state()
    vaults = state["vaults"]
    return [{"name": n, "status": {"state": vault_status(state, vaults[n])["state"]}}
            for n in sorted(vaults)]


def cmd_vault_describe(args):
    if len(args) != 1:
        raise CliError([err("metadata.name", "describe requires exactly one vault name", "required")])
    name = args[0]
    state = load_state()
    if name not in state["vaults"]:
        raise _vault_not_found(name)
    return render_vault(state, state["vaults"][name])


def cmd_vault_delete(args):
    if len(args) != 1:
        raise CliError([err("metadata.name", "delete requires exactly one vault name", "required")])
    name = args[0]
    state = load_state()
    if name not in state["vaults"]:
        raise _vault_not_found(name)
    del state["vaults"][name]
    save_state(state)
    return {"message": "vault %r deleted" % name, "metadata": {"name": name}}


VAULT_COMMANDS = {
    "create": cmd_vault_create,
    "list": cmd_vault_list,
    "describe": cmd_vault_describe,
    "delete": cmd_vault_delete,
    "update": cmd_vault_update,
}

# ---------------------------------------------------------------- one-shot operations

ONESHOT_STORE = {"task": "tasks", "snapshot": "snapshots", "recovery": "recoveries"}
SCOPE_KEYS = ("stores", "blueprints", "tallies", "definitions", "procedures")


def _oneshot_spec_in(doc, errors):
    spec_in = doc.get("spec")
    if spec_in is None:
        return {}
    if not isinstance(spec_in, dict):
        errors.append(err("spec", "spec must be a mapping", "invalid"))
        return {}
    return spec_in


def _oneshot_mesh_ref(state, spec_in, spec, errors):
    ref = spec_in.get("meshRef")
    if ref is None or ref == "":
        errors.append(err("spec.meshRef", "spec.meshRef is required and must reference an "
                                          "existing mesh", "invalid"))
        return None
    if not isinstance(ref, str):
        errors.append(err("spec.meshRef", "spec.meshRef must be a string", "invalid"))
        return None
    spec["meshRef"] = ref
    if ref not in state["meshes"]:
        errors.append(err("spec.meshRef", "spec.meshRef: mesh %r does not exist" % ref, "invalid"))
    return ref


def _oneshot_scope(spec_in, spec, errors):
    if "scope" not in spec_in or spec_in["scope"] is None:
        return
    scope = spec_in["scope"]
    if not isinstance(scope, dict):
        errors.append(err("spec.scope", "spec.scope must be a mapping", "invalid"))
        return
    out = {}
    for k, v in scope.items():
        path = "spec.scope.%s" % k
        if k not in SCOPE_KEYS:
            errors.append(err(path, "unknown scope key %r; allowed: %s"
                              % (k, ", ".join(SCOPE_KEYS)), "invalid"))
            continue
        if v is None:
            continue
        if not isinstance(v, list) or not all(isinstance(i, str) and i != "" for i in v):
            errors.append(err(path, "%s must be an array of non-empty strings" % path, "invalid"))
        out[k] = copy.deepcopy(v)
    spec["scope"] = out


def _oneshot_resources(spec_in, spec, errors):
    resources_in = get_mapping(spec_in, "resources", "spec.resources", errors)
    resources = {}
    mem = validate_resource_create(resources_in.get("memory"), "memory", errors,
                                   {"limit": "1Gi", "request": "1Gi"})
    if mem is not None:
        resources["memory"] = mem
    cpu = validate_resource_create(resources_in.get("cpu"), "cpu", errors, None)
    if cpu is not None:
        resources["cpu"] = cpu
    spec["resources"] = resources
    check_resources(spec, errors)


def _validate_task(state, spec_in, errors):
    spec = {}
    _oneshot_mesh_ref(state, spec_in, spec, errors)
    inline, bundle = spec_in.get("inline"), spec_in.get("bundleRef")

    def is_set(v):
        return v is not None and not (isinstance(v, str) and v.strip() == "")

    if is_set(inline) == is_set(bundle):
        errors.append(err("spec", "exactly one of 'spec.inline' or 'spec.bundleRef' must be set",
                          "invalid"))
    else:
        key, val = ("inline", inline) if is_set(inline) else ("bundleRef", bundle)
        if not isinstance(val, str):
            errors.append(err("spec." + key, "spec.%s must be a string" % key, "invalid"))
        spec[key] = val
    return spec


def _validate_snapshot(state, spec_in, errors):
    spec = {}
    _oneshot_mesh_ref(state, spec_in, spec, errors)
    storage_in = get_mapping(spec_in, "storage", "spec.storage", errors)
    storage = {}
    if storage_in.get("size") is not None:
        storage["size"] = quantity_in(storage_in["size"], "memory", "spec.storage.size", errors)
    if storage_in.get("className") is not None:
        cn = storage_in["className"]
        if not isinstance(cn, str) or cn == "":
            errors.append(err("spec.storage.className",
                              "spec.storage.className must be a non-empty string", "invalid"))
        storage["className"] = cn
    if storage:
        spec["storage"] = storage
    _oneshot_scope(spec_in, spec, errors)
    _oneshot_resources(spec_in, spec, errors)
    return spec


def _validate_recovery(state, spec_in, errors):
    spec = {}
    mesh_ref = _oneshot_mesh_ref(state, spec_in, spec, errors)
    snap_ref = spec_in.get("snapshotRef")
    if snap_ref is None or snap_ref == "":
        errors.append(err("spec.snapshotRef", "spec.snapshotRef is required and must reference "
                                              "an existing snapshot", "invalid"))
    elif not isinstance(snap_ref, str):
        errors.append(err("spec.snapshotRef", "spec.snapshotRef must be a string", "invalid"))
    else:
        spec["snapshotRef"] = snap_ref
        snap = state["snapshots"].get(snap_ref)
        if snap is None:
            errors.append(err("spec.snapshotRef",
                              "spec.snapshotRef: snapshot %r does not exist" % snap_ref, "invalid"))
        elif mesh_ref is not None and snap["spec"].get("meshRef") != mesh_ref:
            errors.append(err("spec.snapshotRef", "snapshot '%s' belongs to mesh '%s', not '%s'"
                              % (snap_ref, snap["spec"].get("meshRef"), mesh_ref), "invalid"))
    _oneshot_scope(spec_in, spec, errors)
    _oneshot_resources(spec_in, spec, errors)
    return spec


ONESHOT_VALIDATORS = {"task": _validate_task, "snapshot": _validate_snapshot,
                      "recovery": _validate_recovery}


def _oneshot_not_found(kind, name):
    return CliError([err("metadata.name", "%s %r not found" % (kind, name), "not_found")])


def render_oneshot(res):
    return copy.deepcopy({k: res[k] for k in ("metadata", "spec", "status") if k in res})


def _leaf_equal(path, new, old):
    if new == old:
        return True
    if path.startswith("spec.resources.") or path == "spec.storage.size":
        kind = "cpu" if path.startswith("spec.resources.cpu") else "memory"
        nv, ov = parse_quantity(new, kind), parse_quantity(old, kind)
        return nv is not None and nv == ov
    return False


def _immutable_diff(new, old, path, errors):
    """Report every field in the update that differs from (or is absent in) the stored spec."""
    if isinstance(new, dict):
        if new == {} and old is None:
            return
        if not isinstance(old, dict):
            errors.append(err(path, "field '%s' is immutable after creation" % path, "immutable"))
            return
        for k, v in new.items():
            p = "%s.%s" % (path, k)
            if v is None:
                if k in old:
                    errors.append(err(p, "field '%s' is immutable after creation" % p,
                                      "immutable"))
                continue
            _immutable_diff(v, old.get(k), p, errors)
        return
    if old is None or not _leaf_equal(path, new, old):
        errors.append(err(path, "field '%s' is immutable after creation" % path, "immutable"))


def make_oneshot_commands(kind):
    store = ONESHOT_STORE[kind]

    def single(args, op):
        if len(args) != 1:
            raise CliError([err("metadata.name", "%s requires exactly one %s name" % (op, kind),
                                "required")])
        return args[0]

    def create(args):
        doc = read_yaml(parse_file_arg(args, "create"))
        errors = []
        name = validate_name(doc, errors)
        spec_in = _oneshot_spec_in(doc, errors)
        state = load_state()
        spec = ONESHOT_VALIDATORS[kind](state, spec_in, errors)
        if name is not None and name in state[store]:
            errors.append(err("metadata.name", "%s %r already exists" % (kind, name), "duplicate"))
        if errors:
            raise CliError(_sorted_errors(errors))
        res = {"metadata": {"name": name}, "spec": spec, "status": {"state": "Initializing"}}
        state[store][name] = res
        save_state(state)
        return render_oneshot(res)

    def update(args):
        doc = read_yaml(parse_file_arg(args, "update"))
        errors = []
        name = validate_name(doc, errors)
        if errors:
            raise CliError(_sorted_errors(errors))
        state = load_state()
        stored = state[store].get(name)
        if stored is None:
            raise _oneshot_not_found(kind, name)
        spec_in = _oneshot_spec_in(doc, errors)
        if errors:
            raise CliError(_sorted_errors(errors))
        _immutable_diff(spec_in, stored["spec"], "spec", errors)
        if errors:
            raise CliError(_sorted_errors(errors))
        return render_oneshot(stored)

    def list_(args):
        if args:
            raise CliError([err("", "list takes no arguments", "invalid")])
        items = load_state()[store]
        return [{"name": n, "status": {"state": items[n].get("status", {}).get("state")}}
                for n in sorted(items)]

    def describe(args):
        name = single(args, "describe")
        items = load_state()[store]
        if name not in items:
            raise _oneshot_not_found(kind, name)
        return render_oneshot(items[name])

    def delete(args):
        name = single(args, "delete")
        state = load_state()
        if name not in state[store]:
            raise _oneshot_not_found(kind, name)
        if kind == "snapshot":
            deps = sorted(r for r, rv in state["recoveries"].items()
                          if rv.get("spec", {}).get("snapshotRef") == name)
            if deps:
                raise CliError([err("metadata.name",
                                    "snapshot %r cannot be deleted: referenced by recovery(s) %s"
                                    % (name, ", ".join(deps)), "conflict")])
        del state[store][name]
        save_state(state)
        return {"message": "%s %r deleted" % (kind, name), "metadata": {"name": name}}

    def run(args):
        name = single(args, "run")
        state = load_state()
        res = state[store].get(name)
        if res is None:
            raise _oneshot_not_found(kind, name)
        current = res.get("status", {}).get("state")
        if current != "Initializing":
            raise CliError([err("status.state", "resource is in state '%s', expected "
                                "'Initializing'" % current, "invalid")])
        res["status"] = {"state": "Running"}
        res["status"] = ONESHOT_RUNNERS[kind](state, name, res)
        save_state(state)
        return render_oneshot(res)

    return {"create": create, "list": list_, "describe": describe, "delete": delete,
            "update": update, "run": run}


def _run_task(state, name, res):
    inline = res["spec"].get("inline")
    if inline is None:
        return {"state": "Succeeded"}
    for index, line in enumerate(str(inline).splitlines()):
        cmd = line.strip()
        if cmd.startswith("FAIL:"):
            reason = cmd[len("FAIL:"):].strip()
            return {"state": "Failed", "detail": "command %d failed: %s" % (index, reason)}
    return {"state": "Succeeded"}


def _mesh_unstable_detail(state, mesh_ref):
    mesh = state["meshes"].get(mesh_ref)
    if mesh is None:
        return "mesh '%s' no longer exists" % mesh_ref
    status = mesh.get("status") or {}
    if status.get("stable") is False or status.get("state") == "Stopped":
        return "mesh '%s' is not stable (state '%s')" % (mesh_ref, status.get("state"))
    return None


def _run_snapshot(state, name, res):
    mesh_ref = res["spec"].get("meshRef")
    detail = _mesh_unstable_detail(state, mesh_ref)
    if detail:
        return {"state": "Unknown", "detail": detail}
    return {"state": "Succeeded", "storageRef": "snapshots/%s/%s" % (mesh_ref, name)}


def _run_recovery(state, name, res):
    detail = _mesh_unstable_detail(state, res["spec"].get("meshRef"))
    if detail:
        return {"state": "Unknown", "detail": detail}
    return {"state": "Succeeded"}


ONESHOT_RUNNERS = {"task": _run_task, "snapshot": _run_snapshot, "recovery": _run_recovery}
ONESHOT_COMMANDS = {k: make_oneshot_commands(k) for k in ONESHOT_STORE}

RESOURCE_COMMANDS = {"mesh": COMMANDS, "vault": VAULT_COMMANDS}
RESOURCE_COMMANDS.update(ONESHOT_COMMANDS)


def main(argv):
    try:
        if len(argv) < 2 or argv[0] not in RESOURCE_COMMANDS:
            raise CliError([err("", "usage: meshctl.py <mesh|vault|task|snapshot|recovery> "
                                    "<create|list|describe|delete|update|run> [args]",
                                "invalid")])
        table = RESOURCE_COMMANDS[argv[0]]
        op = argv[1]
        if op not in table:
            raise CliError([err("", "unknown operation %r" % op, "invalid")])
        emit(table[op](argv[2:]))
        return 0
    except CliError as exc:
        emit({"errors": exc.errors})
        return 1
    except Exception as exc:  # never leak tracebacks to stderr
        emit({"errors": [err("", "internal error: %s" % exc, "invalid")]})
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
