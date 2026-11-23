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


def default_replication_factor(instances):
    # majority quorum: 1 -> 1, 2 -> 2, 3 -> 2, 4 -> 3, 5 -> 3 ...
    if instances < 1:
        return 1
    return instances // 2 + 1
ALLOWED_STRATEGIES = {"FullStop"}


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


def load_db():
    """Return (meshes, vaults) dictionaries keyed by metadata.name."""
    raw = _read_raw()
    vaults = raw.pop(VAULTS_KEY, {})
    return raw, vaults if isinstance(vaults, dict) else {}


def save_db(meshes, vaults):
    data = dict(meshes)
    data[VAULTS_KEY] = vaults
    _write_raw(data)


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
        spec["runtime"] = runtime

    # resources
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
    spec["resources"] = resources

    # access
    spec["access"] = build_access(_mapping(spec_in.get("access")), errors)

    # migration
    migration_in = _mapping(spec_in.get("migration"))
    strategy = migration_in.get("strategy", DEFAULT_STRATEGY)
    if strategy is None:
        strategy = DEFAULT_STRATEGY
    if not isinstance(strategy, str) or strategy not in ALLOWED_STRATEGIES:
        errors.append(
            error("spec.migration.strategy", "invalid", "spec.migration.strategy must be 'FullStop'")
        )
    spec["migration"] = {"strategy": strategy}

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

    return {"metadata": {"name": name}, "spec": spec, "status": {"state": "Running"}}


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
    status["stable"] = True
    record[INTERNAL]["pending"] = False
    record[INTERNAL]["transition"] = None
    return True


def render(record):
    out = {k: v for k, v in record.items() if k != INTERNAL}
    out = json.loads(json.dumps(out))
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
    rf_in = _mapping(_mapping(_mapping(doc.get("spec")).get("network"))).get("replicationFactor")
    resource[INTERNAL] = {"pending": False, "rfDefaulted": rf_in is None}
    state[name] = resource
    save_state(state)
    return render(resource)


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
    merged = deep_merge(old_spec, upd_spec)
    upd_auth = _mapping(_mapping(upd_spec.get("access")).get("authentication"))
    if upd_auth.get("enabled") is False and upd_auth.get("digestAlgorithm") is None:
        merged_access = dict(_mapping(merged.get("access")))
        merged_access["authentication"] = {
            k: v for k, v in _mapping(merged_access.get("authentication")).items()
            if k != "digestAlgorithm"
        }
        merged["access"] = merged_access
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

    resource = build_resource({"metadata": {"name": name}, "spec": merged}, errors, allow_zero=True)
    if errors:
        raise CommandError(errors)

    new_spec = resource["spec"]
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

    resource["status"] = status
    resource[INTERNAL] = {
        "pending": pending,
        "rfDefaulted": rf_defaulted,
        "transition": transition,
    }
    state[name] = resource
    save_state(state)
    return render(resource)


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


def usage_error(msg):
    return CommandError([error("", "invalid", msg)])


COMMANDS = {
    "mesh": (cmd_create, cmd_update, cmd_list, cmd_describe, cmd_delete),
    "vault": (cmd_vault_create, cmd_vault_update, cmd_vault_list, cmd_vault_describe, cmd_vault_delete),
}


def dispatch(argv):
    if len(argv) < 2 or argv[0] not in COMMANDS:
        raise usage_error(
            "usage: meshctl.py <mesh|vault> <create|list|describe|delete|update> [args]"
        )
    kind, op, args = argv[0], argv[1], argv[2:]
    create, update, list_, describe, delete = COMMANDS[kind]
    if op in ("create", "update"):
        if len(args) != 2 or args[0] not in ("-f", "--file"):
            raise usage_error(f"usage: meshctl.py {kind} {op} -f <path>")
        return create(args[1]) if op == "create" else update(args[1])
    if op == "list":
        return list_()
    if op in ("describe", "delete"):
        if len(args) != 1:
            raise usage_error(f"usage: meshctl.py {kind} {op} <name>")
        return describe(args[0]) if op == "describe" else delete(args[0])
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
