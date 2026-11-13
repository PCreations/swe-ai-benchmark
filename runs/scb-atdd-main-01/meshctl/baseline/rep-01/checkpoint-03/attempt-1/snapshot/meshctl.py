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


def validate(doc, update=False):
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
    access = spec.get("access")
    if access is None:
        access = {}
    enabled = True
    if not isinstance(access, dict):
        errors.append(err("spec.access", "access must be an object", "invalid"))
    else:
        auth = access.get("authentication")
        if auth is None:
            auth = {}
        if not isinstance(auth, dict):
            errors.append(err("spec.access.authentication",
                              "authentication must be an object", "invalid"))
        else:
            val = auth.get("enabled")
            if val is not None:
                if not isinstance(val, bool):
                    errors.append(err("spec.access.authentication.enabled",
                                      "enabled must be a boolean", "invalid"))
                else:
                    enabled = val
    result_spec["access"] = {"authentication": {"enabled": enabled}}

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
            if val != "FullStop":
                errors.append(err("spec.migration.strategy",
                                  "migration strategy must be FullStop", "invalid"))
    result_spec["migration"] = {"strategy": strategy}

    result_spec["network"] = validate_network(spec.get("network"),
                                              result_spec.get("instances"), errors)

    resource = {
        "metadata": result_meta,
        "spec": result_spec,
    }
    return resource, errors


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


def initial_status(instances):
    status = {
        "state": "Running" if instances > 0 else "Stopped",
        "stable": True,
        "instances": {"ready": instances, "starting": 0, "stopped": 0},
        "conditions": [],
    }
    set_condition(status, "Healthy")
    set_condition(status, "PrechecksPassed")
    return status


def settle(resource):
    """Resolve transient states. Returns True if anything changed."""
    status = resource.get("status")
    if not isinstance(status, dict) or "instances" not in status:
        resource["status"] = initial_status(resource["spec"].get("instances", 1))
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
    if not status.get("stable", True):
        changed = True
    status["stable"] = True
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
    order = ["state", "stable", "instances", "desiredInstancesOnResume", "conditions"]
    out["status"] = {k: status[k] for k in order if k in status}
    out["status"].update({k: v for k, v in status.items() if k not in order})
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
    req_inst = patch.get("instances")
    if stopped and req_inst is None:
        merged_spec["instances"] = old_status.get("desiredInstancesOnResume", 1)

    resource, errors = validate({"metadata": {"name": name}, "spec": merged_spec}, update=True)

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
    if errors:
        fail(errors)

    new_inst = resource["spec"]["instances"]
    status = json.loads(json.dumps(old_status))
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
    resource["status"] = status
    state["meshes"][name] = resource
    save_state(state)
    emit(render(resource))


def cmd_create(args):
    doc = read_doc(args)
    resource, errors = validate(doc)
    state = load_state()
    name = resource["metadata"].get("name")
    if name is not None and name in state["meshes"]:
        errors.append(err("metadata.name", "mesh %r already exists" % name, "duplicate"))
    if errors:
        fail(errors)

    resource["status"] = initial_status(resource["spec"]["instances"])
    state["meshes"][name] = resource
    save_state(state)
    emit(render(resource))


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


COMMANDS = {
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

KINDS = {"mesh": COMMANDS, "vault": VAULT_COMMANDS}


def main(argv):
    if len(argv) < 2 or argv[0] not in KINDS or argv[1] not in KINDS[argv[0]]:
        fail([err("", "usage: meshctl.py <mesh|vault> <create|list|describe|delete|update> [args]",
                  "invalid")])
    KINDS[argv[0]][argv[1]](argv[2:])


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 - never write to stderr
        emit({"errors": [err("", "internal error: %s" % exc, "invalid")]}, 1)
