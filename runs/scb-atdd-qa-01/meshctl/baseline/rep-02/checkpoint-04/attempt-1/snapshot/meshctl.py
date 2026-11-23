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
            if not isinstance(data.get("vaults"), dict):
                data["vaults"] = {}
            return data
    except (OSError, ValueError):
        pass
    return {"meshes": {}, "vaults": {}}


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


def validate(doc, mode="create"):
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
        else:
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
        if s is not None and s != "FullStop":
            errors.append(err("spec.migration.strategy",
                              "migration strategy must be \"FullStop\"", "invalid"))
    out_spec["migration"] = {"strategy": strategy}

    # network
    out_spec["network"] = validate_network(spec.get("network"), out_spec.get("instances"), errors)

    resource = {
        "metadata": {"name": name},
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
    if changed or not status.get("stable", True):
        status["stable"] = True
        changed = True
    return changed


def render(resource):
    r = json.loads(json.dumps(resource))
    st = r.get("spec", {}).get("network", {}).get("storage")
    if isinstance(st, dict) and st.get("ephemeral"):
        r["spec"]["network"]["storage"] = {"ephemeral": True}
    status = r.get("status", {})
    order = ["conditions", "desiredInstancesOnResume", "instances", "stable", "state"]
    r["status"] = {k: status[k] for k in order if k in status}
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
    resource, errors = validate(doc)
    if errors:
        return fail(errors, sort=True)
    state = load_state()
    name = resource["metadata"]["name"]
    if name in state["meshes"]:
        return fail([err("metadata.name", "mesh %r already exists" % name, "duplicate")])
    resource["status"] = initial_status(resource["spec"]["instances"])
    state["meshes"][name] = resource
    save_state(state)
    out(render(resource))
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

    # Resume: when stopped, an omitted or null spec.instances means
    # "resume with the stored desiredInstancesOnResume". An explicit 0 keeps
    # the mesh stopped.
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

    # Disabling authentication drops the stored digestAlgorithm unless re-specified.
    p_acc = patch.get("access")
    p_auth = p_acc.get("authentication") if isinstance(p_acc, dict) else None
    if (isinstance(p_auth, dict) and p_auth.get("enabled") is False
            and p_auth.get("digestAlgorithm") is None):
        old_auth = old_spec.get("access", {}).get("authentication")
        if isinstance(old_auth, dict) and "digestAlgorithm" in old_auth:
            old_spec = json.loads(json.dumps(old_spec))
            old_spec["access"]["authentication"].pop("digestAlgorithm", None)
    merged_spec = deep_merge(old_spec, patch)
    if isinstance(p_acc, dict) and isinstance(old_spec.get("access"), dict):
        merged_spec["access"] = merge_nulls_delete(old_spec["access"], p_acc)
    resource, verrs = validate({"metadata": {"name": name}, "spec": merged_spec}, mode="update")
    errors.extend(verrs)
    if errors:
        return fail(errors, sort=True)

    new_spec = resource["spec"]
    status = old_status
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
    resource["status"] = status
    state["meshes"][name] = resource
    save_state(state)
    out(render(resource))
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
    ready = bool(mesh) and mesh.get("status", {}).get("stable", True) is True
    return {
        "conditions": [{"message": "", "status": "True" if ready else "False", "type": "Ready"}],
        "state": "Ready" if ready else "Pending",
    }


def settle_parent(state, resource):
    """Complete pending transitions of the parent mesh (as a mesh read would)."""
    mesh = state["meshes"].get(resource.get("spec", {}).get("meshRef"))
    if isinstance(mesh, dict) and "status" in mesh:
        return settle(mesh)
    return False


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
        if settle_parent(state, r):
            changed = True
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
    changed = settle_parent(state, r)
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


def main(argv):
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
