#!/usr/bin/env python3
"""Forge: manage hardware blueprints, allocations and units persisted in a local data directory."""
import json
import os
import re
import sys
import tempfile
import uuid as uuidlib
from datetime import datetime, timezone

STORE_FILE = "blueprints.json"
ALLOC_FILE = "allocations.json"
TYPE_A_CAPABILITY = "category=TYPE_A"
RS_KEYS = ("resource_type", "resource_count", "capabilities")


class ForgeError(Exception):
    def __init__(self, category, detail):
        super().__init__(detail)
        self.category = category
        self.detail = detail


def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n")


# ---------- storage ----------

def _load(data_dir, filename, key):
    path = os.path.join(data_dir, filename)
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data.get(key, [])


def _save(data_dir, filename, key, records):
    os.makedirs(data_dir, exist_ok=True)
    path = os.path.join(data_dir, filename)
    fd, tmp = tempfile.mkstemp(dir=data_dir, prefix=".forge-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({key: records}, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def load(data_dir):
    return _load(data_dir, STORE_FILE, "blueprints")


def save(data_dir, blueprints):
    _save(data_dir, STORE_FILE, "blueprints", blueprints)


def load_allocations(data_dir):
    return _load(data_dir, ALLOC_FILE, "allocations")


def save_allocations(data_dir, allocations):
    _save(data_dir, ALLOC_FILE, "allocations", allocations)


def now_ts():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------- validation ----------

def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def validate(payload):
    if not isinstance(payload, dict):
        raise ForgeError("validation_error", ["input must be a JSON object"])
    errors = []
    name = payload.get("name")
    if "name" not in payload:
        errors.append("name: is required")
    elif not isinstance(name, str) or name == "":
        errors.append("name: must be a non-empty string")

    if "requirement_sets" not in payload:
        errors.append("requirement_sets: is required")
    else:
        rsets = payload["requirement_sets"]
        if not isinstance(rsets, list) or len(rsets) == 0:
            errors.append("requirement_sets: must be a non-empty array")
        else:
            for i, rs in enumerate(rsets):
                p = f"requirement_sets[{i}]"
                if not isinstance(rs, dict):
                    errors.append(f"{p}: must be an object")
                    continue
                for key in rs:
                    if key not in RS_KEYS:
                        errors.append(f"{p}.{key}: unsupported key")
                if "resource_type" not in rs:
                    errors.append(f"{p}.resource_type: is required")
                elif not isinstance(rs["resource_type"], str):
                    errors.append(f"{p}.resource_type: must be a string")
                if "resource_count" not in rs:
                    errors.append(f"{p}.resource_count: is required")
                elif not is_int(rs["resource_count"]) or rs["resource_count"] < 1:
                    errors.append(f"{p}.resource_count: must be a positive integer")
                if "capabilities" in rs:
                    caps = rs["capabilities"]
                    if not isinstance(caps, list) or not all(isinstance(c, str) for c in caps):
                        errors.append(f"{p}.capabilities: must be an array of strings")
    if errors:
        raise ForgeError("validation_error", errors)


# ---------- commands ----------

def read_json_stdin():
    raw = sys.stdin.read()
    try:
        return json.loads(raw)
    except ValueError as e:
        raise ForgeError("validation_error", [f"invalid JSON input: {e}"])


def cmd_create(data_dir, args):
    if args:
        raise ForgeError("validation_error", [f"unexpected arguments: {' '.join(args)}"])
    payload = read_json_stdin()
    validate(payload)
    blueprints = load(data_dir)
    name = payload["name"]
    if any(b["name"] == name for b in blueprints):
        raise ForgeError("conflict", f"blueprint with name '{name}' already exists")
    bp = {
        "uuid": str(uuidlib.uuid4()),
        "name": name,
        "requirement_sets": [
            {k: rs[k] for k in rs if k in RS_KEYS} for rs in payload["requirement_sets"]
        ],
        "created_at": now_ts(),
    }
    blueprints.append(bp)
    save(data_dir, blueprints)
    return bp


def cmd_list(data_dir, args):
    if args:
        raise ForgeError("validation_error", [f"unexpected arguments: {' '.join(args)}"])
    return sorted(load(data_dir), key=lambda b: (b["created_at"], b["name"], b["uuid"]))


def cmd_get(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", ["usage: blueprint get <uuid|name>"])
    ident = args[0]
    if is_uuid_format(ident):
        field = "uuid"
    else:
        require_revision((1, 2), "blueprint get-by-name")
        field = "name"
    for b in load(data_dir):
        if b[field] == ident:
            return b
    raise ForgeError("not_found", f"blueprint '{ident}' not found")


def cmd_delete(data_dir, args):
    names_arg = None
    if len(args) == 2 and args[0] == "--names":
        names_arg = args[1]
    elif len(args) == 1 and args[0].startswith("--names="):
        names_arg = args[0][len("--names="):]
    elif len(args) == 1 and not args[0].startswith("--"):
        ident = args[0]
        blueprints = load(data_dir)
        remaining = [b for b in blueprints if b["uuid"] != ident]
        if len(remaining) == len(blueprints):
            raise ForgeError("not_found", f"blueprint '{ident}' not found")
        save(data_dir, remaining)
        return {"deleted": 1}
    else:
        raise ForgeError(
            "validation_error",
            ["usage: blueprint delete <uuid> | blueprint delete --names <name1,name2,...>"],
        )

    requested = names_arg.split(",")
    blueprints = load(data_dir)
    existing = {b["name"] for b in blueprints}
    unresolved = []
    for n in requested:
        if n == "" or n not in existing:
            if n not in unresolved:
                unresolved.append(n)
    if unresolved:
        raise ForgeError("not_found", {"message": "unresolved blueprint names", "names": unresolved})
    targets = set(requested)
    remaining = [b for b in blueprints if b["name"] not in targets]
    save(data_dir, remaining)
    return {"deleted": len(blueprints) - len(remaining)}


BLUEPRINT_COMMANDS = {"create": cmd_create, "list": cmd_list, "get": cmd_get, "delete": cmd_delete}


# ---------- allocation commands ----------

def cmd_alloc_create(data_dir, args):
    if args:
        raise ForgeError("validation_error", [f"unexpected arguments: {' '.join(args)}"])
    payload = read_json_stdin()
    if not isinstance(payload, dict):
        raise ForgeError("validation_error", ["input must be a JSON object"])
    if "blueprint_name" not in payload:
        raise ForgeError("validation_error", ["blueprint_name: is required"])
    name = payload["blueprint_name"]
    if not isinstance(name, str) or name == "":
        raise ForgeError("validation_error", ["blueprint_name: must be a non-empty string"])
    bp = next((b for b in load(data_dir) if b["name"] == name), None)
    if bp is None:
        raise ForgeError("not_found", f"blueprint '{name}' not found")
    ts = now_ts()
    created = []
    for idx, rset in enumerate(bp["requirement_sets"]):
        copies = 2 if TYPE_A_CAPABILITY in rset.get("capabilities", []) else 1
        for _ in range(copies):
            created.append({
                "uuid": str(uuidlib.uuid4()),
                "blueprint_name": name,
                "requirement_set_index": idx,
                "binding_status": "unbound",
                "assignment_id": None,
                "created_at": ts,
            })
    allocations = load_allocations(data_dir)
    allocations.extend(created)
    save_allocations(data_dir, allocations)
    return created


def cmd_alloc_list(data_dir, args):
    filters = {}
    flag_fields = {"--assignment": "assignment_id", "--status": "binding_status"}
    i = 0
    while i < len(args):
        a = args[i]
        if a in flag_fields:
            if i + 1 >= len(args):
                raise ForgeError("validation_error", [f"{a} requires a value"])
            filters[flag_fields[a]] = args[i + 1]
            i += 2
            continue
        flag, sep, value = a.partition("=")
        if sep and flag in flag_fields:
            filters[flag_fields[flag]] = value
            i += 1
            continue
        raise ForgeError("validation_error", [f"unexpected argument: {a}"])
    result = [
        a for a in load_allocations(data_dir)
        if all(a.get(field) == value for field, value in filters.items())
    ]
    return sorted(result, key=lambda a: (a["created_at"], a["uuid"]))


def cmd_alloc_get(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", ["usage: allocation get <uuid>"])
    ident = args[0]
    for a in load_allocations(data_dir):
        if a["uuid"] == ident:
            return a
    raise ForgeError("not_found", f"allocation '{ident}' not found")


BIND_OPS = ("add", "remove")


def cmd_alloc_bind(data_dir, args):
    if args:
        raise ForgeError("validation_error", [f"unexpected arguments: {' '.join(args)}"])
    payload = read_json_stdin()
    if not isinstance(payload, dict):
        raise ForgeError("validation_error", ["input must be a JSON object"])
    has_tenant = "tenant_id" in payload
    if has_tenant:
        require_revision((1, 1), "tenant_id in allocation bind")
    errors = []
    tenant = payload.get("tenant_id")
    if has_tenant and tenant is not None and (not isinstance(tenant, str) or tenant == ""):
        errors.append("tenant_id: must be a non-empty string")
    asg = payload.get("assignment_id")
    if "assignment_id" not in payload or asg is None:
        errors.append("assignment_id: is required")
    elif not isinstance(asg, str) or asg == "":
        errors.append("assignment_id: must be a non-empty string")
    ops = payload.get("allocations")
    if "allocations" not in payload or ops is None:
        errors.append("allocations: is required")
    elif not isinstance(ops, dict) or len(ops) == 0:
        errors.append("allocations: must be a non-empty object")
    if errors:
        raise ForgeError("validation_error", errors)

    invalid = [u for u, op in ops.items() if not isinstance(op, str) or op not in BIND_OPS]
    if invalid:
        raise ForgeError("invalid_operation", {
            "message": "operation must be 'add' or 'remove'",
            "allocations": invalid,
        })

    allocations = load_allocations(data_dir)
    by_id = {a["uuid"]: a for a in allocations}
    missing = [u for u in ops if u not in by_id]
    if missing:
        raise ForgeError("not_found", {"message": "unresolved allocation ids", "ids": missing})

    if any(op == "add" for op in ops.values()) and any(
        a.get("binding_status") == "bound" and a.get("assignment_id") == asg for a in allocations
    ):
        raise ForgeError("duplicate_assignment", f"assignment '{asg}' already has bound allocations")

    for u, op in ops.items():
        a = by_id[u]
        if op == "add":
            a["binding_status"] = "bound"
            a["assignment_id"] = asg
        else:
            a["binding_status"] = "unbound"
            a["assignment_id"] = None
        if has_tenant:
            a["tenant_id"] = tenant
    save_allocations(data_dir, allocations)
    return {"status": "accepted"}


def cmd_alloc_delete(data_dir, args):
    flags = {"--assignment": None, "--ids": None}
    seen = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in flags:
            if i + 1 >= len(args):
                raise ForgeError("validation_error", [f"{a} requires a value"])
            flag, value = a, args[i + 1]
            i += 2
        else:
            flag, sep, value = a.partition("=")
            if not (sep and flag in flags):
                raise ForgeError("validation_error", [f"unexpected argument: {a}"])
            i += 1
        if flag in seen:
            raise ForgeError("validation_error", [f"{flag} given more than once"])
        seen.append(flag)
        flags[flag] = value
    if len(seen) != 1:
        raise ForgeError(
            "validation_error",
            ["exactly one of --assignment or --ids must be provided"],
        )
    allocations = load_allocations(data_dir)
    if seen[0] == "--assignment":
        asg = flags["--assignment"]
        remaining = [a for a in allocations if a.get("assignment_id") != asg]
    else:
        requested = flags["--ids"].split(",")
        existing = {a["uuid"] for a in allocations}
        unresolved = []
        for u in requested:
            if (u == "" or u not in existing) and u not in unresolved:
                unresolved.append(u)
        if unresolved:
            raise ForgeError("not_found", {"message": "unresolved allocation ids", "ids": unresolved})
        targets = set(requested)
        remaining = [a for a in allocations if a["uuid"] not in targets]
    deleted = len(allocations) - len(remaining)
    if deleted:
        save_allocations(data_dir, remaining)
    return {"deleted": deleted}


ALLOCATION_COMMANDS = {
    "create": cmd_alloc_create,
    "list": cmd_alloc_list,
    "get": cmd_alloc_get,
    "bind": cmd_alloc_bind,
    "delete": cmd_alloc_delete,
}

# ---------- unit commands ----------

UNIT_FILE = "units.json"
UNIT_STRING_FIELDS = ("category", "manufacturer", "host")
UNIT_SYSTEM_FIELDS = ("uuid", "status", "module_uuids", "created_at", "reserved_capacity")


def normalize_unit(u):
    """Ensure derived fields are present and consistent with the unit's status."""
    u["capabilities"] = sorted(set(u.get("capabilities") or []))
    u["reserved_capacity"] = u.get("capacity", 0) if u.get("status") == "inactive" else 0
    return u


def load_units(data_dir):
    return [normalize_unit(u) for u in _load(data_dir, UNIT_FILE, "units")]


def save_units(data_dir, units):
    _save(data_dir, UNIT_FILE, "units", units)


def validate_unit(payload):
    if not isinstance(payload, dict):
        raise ForgeError("validation_error", ["input must be a JSON object"])
    errors = []
    for f in UNIT_STRING_FIELDS:
        if f not in payload:
            errors.append(f"{f}: is required")
        elif not isinstance(payload[f], str) or payload[f] == "":
            errors.append(f"{f}: must be a non-empty string")
    if "capacity" not in payload:
        errors.append("capacity: is required")
    elif not is_int(payload["capacity"]) or payload["capacity"] < 0:
        errors.append("capacity: must be a non-negative integer")
    if "parent_uuid" in payload:
        p = payload["parent_uuid"]
        if not isinstance(p, str) or p == "":
            errors.append("parent_uuid: must be a non-empty string")
    if "capabilities" in payload:
        caps = payload["capabilities"]
        if not isinstance(caps, list) or not all(isinstance(c, str) for c in caps):
            errors.append("capabilities: must be an array of strings")
    for f in UNIT_SYSTEM_FIELDS:
        if f in payload:
            errors.append(f"{f}: is system-assigned and must not be provided")
    if errors:
        raise ForgeError("validation_error", errors)


def unit_sort_key(u):
    return (u["host"], u["category"], u["created_at"], u["uuid"])


def cmd_unit_create(data_dir, args):
    if args:
        raise ForgeError("validation_error", [f"unexpected arguments: {' '.join(args)}"])
    payload = read_json_stdin()
    validate_unit(payload)
    units = load_units(data_dir)
    parent = payload.get("parent_uuid")
    if parent is not None and not any(u["uuid"] == parent for u in units):
        raise ForgeError("not_found", f"parent unit '{parent}' not found")
    unit = {
        "uuid": str(uuidlib.uuid4()),
        "category": payload["category"],
        "manufacturer": payload["manufacturer"],
        "host": payload["host"],
        "status": "active",
        "parent_uuid": parent,
        "module_uuids": [],
        "capacity": payload["capacity"],
        "created_at": now_ts(),
        "capabilities": sorted(set(payload.get("capabilities", []))),
        "reserved_capacity": 0,
    }
    units.append(unit)
    save_units(data_dir, units)
    return unit


def _unit_field_matches(unit, field, value):
    if field not in unit:
        return False
    v = unit[field]
    if v is None:
        return value == "null"
    if isinstance(v, bool):
        return False
    if isinstance(v, str):
        return v == value
    if isinstance(v, int):
        return str(v) == value
    return False  # arrays/objects are not filterable


def cmd_unit_list(data_dir, args):
    named = {"--category": "category", "--manufacturer": "manufacturer", "--host": "host"}
    filters = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in named or a == "--filter":
            if i + 1 >= len(args):
                raise ForgeError("validation_error", [f"{a} requires a value"])
            flag, value = a, args[i + 1]
            i += 2
        else:
            flag, sep, value = a.partition("=")
            if not (sep and (flag in named or flag == "--filter")):
                raise ForgeError("validation_error", [f"unexpected argument: {a}"])
            i += 1
        if flag == "--filter":
            field, sep, fval = value.partition("=")
            if not sep:
                raise ForgeError(
                    "validation_error",
                    [f"--filter: invalid expression '{value}', expected key=value"],
                )
            filters.append((field, fval))
        else:
            filters.append((named[flag], value))
    result = [
        u for u in load_units(data_dir)
        if all(_unit_field_matches(u, f, v) for f, v in filters)
    ]
    return sorted(result, key=unit_sort_key)


def cmd_unit_get(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", ["usage: unit get <uuid>"])
    ident = args[0]
    for u in load_units(data_dir):
        if u["uuid"] == ident:
            return u
    raise ForgeError("not_found", f"unit '{ident}' not found")


UNIT_TRANSITIONS = {"activate": ("inactive", "active"), "deactivate": ("active", "inactive")}


def _transition(data_dir, args, action):
    if len(args) != 1:
        raise ForgeError("validation_error", [f"usage: unit {action} <uuid>"])
    ident = args[0]
    units = load_units(data_dir)
    unit = next((u for u in units if u["uuid"] == ident), None)
    if unit is None:
        raise ForgeError("not_found", f"unit '{ident}' not found")
    src, dst = UNIT_TRANSITIONS[action]
    if unit["status"] != src:
        raise ForgeError(
            "invalid_transition",
            f"cannot {action} unit '{ident}' with status '{unit['status']}'",
        )
    unit["status"] = dst
    normalize_unit(unit)
    save_units(data_dir, units)
    return unit


def cmd_unit_activate(data_dir, args):
    return _transition(data_dir, args, "activate")


def cmd_unit_deactivate(data_dir, args):
    return _transition(data_dir, args, "deactivate")


UNIT_COMMANDS = {
    "create": cmd_unit_create,
    "list": cmd_unit_list,
    "get": cmd_unit_get,
    "activate": cmd_unit_activate,
    "deactivate": cmd_unit_deactivate,
}


def cmd_ledger_capabilities(data_dir, args):
    if args:
        raise ForgeError("validation_error", [f"unexpected arguments: {' '.join(args)}"])
    caps = set()
    for u in load_units(data_dir):
        if u["status"] == "active":
            caps.update(u["capabilities"])
    return sorted(caps)


LEDGER_COMMANDS = {"capabilities": cmd_ledger_capabilities}


# ---------- module commands ----------

MODULE_FILE = "modules.json"
TAG_FILE = "tags.json"
UUID_FORMAT = re.compile(r"\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")


def is_uuid_format(v):
    return isinstance(v, str) and UUID_FORMAT.match(v) is not None


def load_modules(data_dir):
    return _load(data_dir, MODULE_FILE, "modules")


def save_modules(data_dir, modules):
    _save(data_dir, MODULE_FILE, "modules", modules)


def load_tags(data_dir):
    return _load(data_dir, TAG_FILE, "tags")


def save_tags(data_dir, tags):
    _save(data_dir, TAG_FILE, "tags", tags)


def _required_string(payload, field, errors):
    if field not in payload or payload[field] is None:
        errors.append(f"{field}: is required")
    elif not isinstance(payload[field], str) or payload[field] == "":
        errors.append(f"{field}: must be a non-empty string")


def _parse_flags(args, flag_names):
    """Parse `--flag value` / `--flag=value` pairs into a list of (flag, value)."""
    out = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in flag_names:
            if i + 1 >= len(args):
                raise ForgeError("validation_error", [f"{a} requires a value"])
            out.append((a, args[i + 1]))
            i += 2
            continue
        flag, sep, value = a.partition("=")
        if sep and flag in flag_names:
            out.append((flag, value))
            i += 1
            continue
        raise ForgeError("validation_error", [f"unexpected argument: {a}"])
    return out


def cmd_module_create(data_dir, args):
    if args:
        raise ForgeError("validation_error", [f"unexpected arguments: {' '.join(args)}"])
    payload = read_json_stdin()
    if not isinstance(payload, dict):
        raise ForgeError("validation_error", ["input must be a JSON object"])
    errors = []
    _required_string(payload, "unit_uuid", errors)
    _required_string(payload, "component_type", errors)
    if errors:
        raise ForgeError("validation_error", errors)
    image = payload.get("firmware_image")
    if image is not None and not is_uuid_format(image):
        raise ForgeError("invalid_image", "firmware_image must be a lowercase UUID")
    units = load_units(data_dir)
    unit = next((u for u in units if u["uuid"] == payload["unit_uuid"]), None)
    if unit is None:
        raise ForgeError("not_found", f"unit '{payload['unit_uuid']}' not found")
    module = {
        "uuid": str(uuidlib.uuid4()),
        "unit_uuid": unit["uuid"],
        "component_type": payload["component_type"],
        "firmware_image": image,
        "created_at": now_ts(),
    }
    modules = load_modules(data_dir)
    modules.append(module)
    save_modules(data_dir, modules)
    unit["module_uuids"] = sorted(set(unit.get("module_uuids") or []) | {module["uuid"]})
    save_units(data_dir, units)
    return module


def cmd_module_list(data_dir, args):
    filters = []
    for flag, value in _parse_flags(args, ("--unit", "--filter")):
        if flag == "--unit":
            filters.append(("unit_uuid", value))
            continue
        field, sep, fval = value.partition("=")
        if not sep:
            raise ForgeError(
                "validation_error",
                [f"--filter: invalid expression '{value}', expected key=value"],
            )
        filters.append((field, fval))
    result = [
        m for m in load_modules(data_dir)
        if all(_unit_field_matches(m, f, v) for f, v in filters)
    ]
    return sorted(result, key=lambda m: (m["unit_uuid"], m["created_at"], m["uuid"]))


def cmd_module_get(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", ["usage: module get <uuid>"])
    ident = args[0]
    for m in load_modules(data_dir):
        if m["uuid"] == ident:
            return m
    raise ForgeError("not_found", f"module '{ident}' not found")


def cmd_module_flash(data_dir, args):
    ident = None
    image = None
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--image" or a.startswith("--image="):
            if image is not None:
                raise ForgeError("validation_error", ["--image given more than once"])
            if a == "--image":
                if i + 1 >= len(args):
                    raise ForgeError("validation_error", ["--image requires a value"])
                image = args[i + 1]
                i += 2
            else:
                image = a[len("--image="):]
                i += 1
        elif ident is None and not a.startswith("--"):
            ident = a
            i += 1
        else:
            raise ForgeError("validation_error", [f"unexpected argument: {a}"])
    if ident is None or image is None:
        raise ForgeError("validation_error", ["usage: module flash <uuid> --image <image_id>"])
    if not is_uuid_format(image):
        raise ForgeError("invalid_image", f"image '{image}' is not a valid lowercase UUID")
    modules = load_modules(data_dir)
    module = next((m for m in modules if m["uuid"] == ident), None)
    if module is None:
        raise ForgeError("not_found", f"module '{ident}' not found")
    known = {m["firmware_image"] for m in modules if m.get("firmware_image") is not None}
    if image not in known:
        raise ForgeError("flash_failed", f"image '{image}' is not a known firmware image")
    if module["firmware_image"] != image:
        module["firmware_image"] = image
        save_modules(data_dir, modules)
    return module


MODULE_COMMANDS = {
    "create": cmd_module_create,
    "list": cmd_module_list,
    "get": cmd_module_get,
    "flash": cmd_module_flash,
}


# ---------- tag commands ----------

def cmd_tag_create(data_dir, args):
    if args:
        raise ForgeError("validation_error", [f"unexpected arguments: {' '.join(args)}"])
    payload = read_json_stdin()
    if not isinstance(payload, dict):
        raise ForgeError("validation_error", ["input must be a JSON object"])
    errors = []
    for f in ("module_uuid", "key", "value"):
        _required_string(payload, f, errors)
    if errors:
        raise ForgeError("validation_error", errors)
    mod = payload["module_uuid"]
    if not any(m["uuid"] == mod for m in load_modules(data_dir)):
        raise ForgeError("not_found", f"module '{mod}' not found")
    tags = load_tags(data_dir)
    if any(t["module_uuid"] == mod and t["key"] == payload["key"] for t in tags):
        raise ForgeError("conflict", f"tag '{payload['key']}' already exists on module '{mod}'")
    tag = {
        "uuid": str(uuidlib.uuid4()),
        "module_uuid": mod,
        "key": payload["key"],
        "value": payload["value"],
        "created_at": now_ts(),
    }
    tags.append(tag)
    save_tags(data_dir, tags)
    return tag


def cmd_tag_list(data_dir, args):
    fields = {"--module": "module_uuid", "--key": "key"}
    filters = [(fields[f], v) for f, v in _parse_flags(args, tuple(fields))]
    result = [t for t in load_tags(data_dir) if all(t.get(f) == v for f, v in filters)]
    return sorted(result, key=lambda t: (t["module_uuid"], t["key"], t["uuid"]))


def cmd_tag_get(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", ["usage: tag get <uuid>"])
    ident = args[0]
    for t in load_tags(data_dir):
        if t["uuid"] == ident:
            return t
    raise ForgeError("not_found", f"tag '{ident}' not found")


def cmd_tag_delete(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", ["usage: tag delete <uuid>"])
    ident = args[0]
    tags = load_tags(data_dir)
    remaining = [t for t in tags if t["uuid"] != ident]
    if len(remaining) == len(tags):
        raise ForgeError("not_found", f"tag '{ident}' not found")
    save_tags(data_dir, remaining)
    return {"deleted": 1}


def cmd_tag_update(data_dir, args):
    raise ForgeError("unknown_command", "tag update is not supported")


TAG_COMMANDS = {
    "create": cmd_tag_create,
    "list": cmd_tag_list,
    "get": cmd_tag_get,
    "delete": cmd_tag_delete,
    "update": cmd_tag_update,
}

RESOURCES = {
    "blueprint": BLUEPRINT_COMMANDS,
    "allocation": ALLOCATION_COMMANDS,
    "unit": UNIT_COMMANDS,
    "ledger": LEDGER_COMMANDS,
    "module": MODULE_COMMANDS,
    "tag": TAG_COMMANDS,
}

USAGE = (
    "usage: forge.py [--revision <major.minor|latest>] --data-dir <path> "
    "<version | blueprint <create|list|get|delete> | allocation <create|list|get|bind|delete> | unit <create|list|get|activate|deactivate> | ledger capabilities"
    " | module <create|list|get|flash> | tag <create|list|get|delete>"
    " | check readiness | schema <init|version|upgrade>> [arguments]"
    " [--config <path>] [--rules-file <path>] [--role <role>] [--scope <project|system>]"
)


MIN_REVISION = (1, 0)
MAX_REVISION = (1, 2)
REVISION_FORMAT = re.compile(r"\A([0-9]+)\.([0-9]+)\Z")
CURRENT_REVISION = MIN_REVISION


def fmt_revision(rev):
    return f"{rev[0]}.{rev[1]}"


def parse_revision(value):
    if value is None:
        return MIN_REVISION
    if value == "latest":
        return MAX_REVISION
    m = REVISION_FORMAT.match(value) if value.isascii() else None
    if m is None:
        raise ForgeError(
            "parse_error",
            f"invalid revision '{value}': expected '<major>.<minor>' or 'latest'",
        )
    rev = (int(m.group(1)), int(m.group(2)))
    if not (MIN_REVISION <= rev <= MAX_REVISION):
        raise ForgeError(
            "unsupported_revision",
            {
                "message": f"revision '{fmt_revision(rev)}' is not supported",
                "min_revision": fmt_revision(MIN_REVISION),
                "max_revision": fmt_revision(MAX_REVISION),
            },
        )
    return rev


def require_revision(minimum, feature):
    if CURRENT_REVISION < minimum:
        raise ForgeError(
            "revision_too_low",
            {
                "message": f"{feature} requires revision {fmt_revision(minimum)} or higher",
                "feature": feature,
                "required_revision": fmt_revision(minimum),
                "revision": fmt_revision(CURRENT_REVISION),
            },
        )


COLLECTION_KEYS = {
    "blueprint": "blueprints",
    "allocation": "allocations",
    "unit": "units",
    "module": "modules",
    "tag": "tags",
    "ledger": "capabilities",
}


def split_argv(argv):
    """Extract --data-dir and --revision; returns (data_dir, revision_tokens, rest)."""
    data_dir = None
    revisions = []  # list of values (None = flag without value)
    rest = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--data-dir" and data_dir is None:
            if i + 1 >= len(argv):
                raise ForgeError("validation_error", ["--data-dir requires a value"])
            data_dir = argv[i + 1]
            i += 2
            continue
        if a.startswith("--data-dir=") and data_dir is None:
            data_dir = a[len("--data-dir="):]
            i += 1
            continue
        if a == "--revision":
            if i + 1 >= len(argv):
                revisions.append(None)
                i += 1
            else:
                revisions.append(argv[i + 1])
                i += 2
            continue
        if a.startswith("--revision="):
            revisions.append(a[len("--revision="):])
            i += 1
            continue
        rest.append(a)
        i += 1
    return data_dir, revisions, rest


def negotiate(revisions):
    if not revisions:
        return MIN_REVISION
    if len(revisions) > 1:
        raise ForgeError("parse_error", "--revision given more than once")
    if revisions[0] is None:
        raise ForgeError("parse_error", "--revision requires a value")
    return parse_revision(revisions[0])


def version_info():
    return {"max_revision": fmt_revision(MAX_REVISION), "min_revision": fmt_revision(MIN_REVISION)}


def alloc_view(a, rev):
    out = {k: v for k, v in a.items() if k != "tenant_id"}
    if rev >= (1, 1):
        out["tenant_id"] = a.get("tenant_id")
    return out


def render(resource, result, rev):
    if resource == "allocation":
        if isinstance(result, list):
            result = [alloc_view(a, rev) for a in result]
        elif isinstance(result, dict) and "uuid" in result:
            result = alloc_view(result, rev)
    if isinstance(result, list):
        return {"revision": fmt_revision(rev), COLLECTION_KEYS[resource]: result}
    out = dict(result)
    out["revision"] = fmt_revision(rev)
    return out


class ConfigError(Exception):
    """Startup configuration failure, reported before revision negotiation."""


# ---------- minimal YAML subset parser ----------

class YamlError(ValueError):
    pass


_INT_RE = re.compile(r"\A[-+]?[0-9]+\Z")
_FLOAT_RE = re.compile(r"\A[-+]?([0-9]+\.[0-9]*|\.[0-9]+)([eE][-+]?[0-9]+)?\Z")


def _yaml_plain(s):
    s = s.strip()
    if s in ("", "~", "null", "Null", "NULL"):
        return None
    if s in ("true", "True", "TRUE"):
        return True
    if s in ("false", "False", "FALSE"):
        return False
    if _INT_RE.match(s):
        return int(s)
    if _FLOAT_RE.match(s):
        return float(s)
    return s


def _strip_comment(line):
    """Remove a trailing ` #` comment outside of quotes."""
    quote = None
    i = 0
    while i < len(line):
        c = line[i]
        if quote:
            if c == "\\" and quote == '"':
                i += 2
                continue
            if c == quote:
                if quote == "'" and line[i + 1:i + 2] == "'":
                    i += 2
                    continue
                quote = None
        elif c in "\"'" and (i == 0 or line[i - 1] in " \t[{,:"):
            quote = c
        elif c == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i]
        i += 1
    return line


class _Flow:
    def __init__(self, text):
        self.s = text
        self.i = 0

    def ws(self):
        while self.i < len(self.s) and self.s[self.i] in " \t\r\n":
            self.i += 1

    def peek(self):
        self.ws()
        return self.s[self.i] if self.i < len(self.s) else ""

    def value(self, stops):
        c = self.peek()
        if c == "[":
            self.i += 1
            out = []
            if self.peek() == "]":
                self.i += 1
                return out
            while True:
                out.append(self.value(",]"))
                c = self.peek()
                self.i += 1
                if c == "]":
                    return out
                if c != ",":
                    raise YamlError("bad flow sequence")
        if c == "{":
            self.i += 1
            out = {}
            if self.peek() == "}":
                self.i += 1
                return out
            while True:
                k = self.value(",}:")
                if self.peek() != ":":
                    raise YamlError("bad flow mapping")
                self.i += 1
                out[k] = self.value(",}")
                c = self.peek()
                self.i += 1
                if c == "}":
                    return out
                if c != ",":
                    raise YamlError("bad flow mapping")
        if c in "\"'":
            return self.quoted()
        start = self.i
        while self.i < len(self.s):
            ch = self.s[self.i]
            if ch in stops and ch != ":":
                break
            if ch == ":" and ":" in stops and self.s[self.i + 1:self.i + 2] in ("", " ", ",", "}", "\t"):
                break
            self.i += 1
        return _yaml_plain(self.s[start:self.i])

    def quoted(self):
        q = self.s[self.i]
        if q == '"':
            j = self.i + 1
            while j < len(self.s):
                if self.s[j] == "\\":
                    j += 2
                    continue
                if self.s[j] == '"':
                    break
                j += 1
            if j >= len(self.s):
                raise YamlError("unterminated string")
            try:
                val = json.loads(self.s[self.i:j + 1])
            except ValueError as e:
                raise YamlError(str(e))
            self.i = j + 1
            return val
        j = self.i + 1
        buf = []
        while j < len(self.s):
            if self.s[j] == "'":
                if self.s[j + 1:j + 2] == "'":
                    buf.append("'")
                    j += 2
                    continue
                break
            buf.append(self.s[j])
            j += 1
        if j >= len(self.s):
            raise YamlError("unterminated string")
        self.i = j + 1
        return "".join(buf)


def _yaml_inline(text):
    text = text.strip()
    if text == "":
        return None
    p = _Flow(text)
    val = p.value("")
    if p.peek() != "":
        raise YamlError(f"unexpected content: {text!r}")
    return val


def _split_key(content):
    """Split 'key: value' -> (key, value) or None if not a mapping entry."""
    if content[:1] in "\"'":
        p = _Flow(content)
        key = p.quoted()
        rest = content[p.i:].lstrip()
        if not rest.startswith(":"):
            return None
        return key, rest[1:]
    for m in re.finditer(r":(\s|$)", content):
        return _yaml_plain(content[:m.start()]), content[m.end():]
    return None


def parse_yaml(text):
    lines = []
    for raw in text.splitlines():
        if raw.strip() in ("---", "..."):
            continue
        line = _strip_comment(raw).rstrip()
        if line.strip():
            if "\t" in line[:len(line) - len(line.lstrip())]:
                raise YamlError("tabs are not allowed for indentation")
            lines.append((len(line) - len(line.lstrip()), line.strip()))
    if not lines:
        return None
    pos = [0]

    def block(indent):
        ind, content = lines[pos[0]]
        if content == "-" or content.startswith("- "):
            out = []
            while pos[0] < len(lines):
                ind2, c2 = lines[pos[0]]
                if ind2 < indent or (ind2 == indent and not (c2 == "-" or c2.startswith("- "))):
                    break
                if ind2 != indent:
                    raise YamlError("bad sequence indentation")
                pos[0] += 1
                item = c2[1:].strip()
                if item:
                    out.append(_yaml_inline(item))
                elif pos[0] < len(lines) and lines[pos[0]][0] > indent:
                    out.append(block(lines[pos[0]][0]))
                else:
                    out.append(None)
            return out
        if content[:1] in "[{" or _split_key(content) is None:
            # standalone flow / scalar document, possibly spanning lines
            chunk = []
            while pos[0] < len(lines) and lines[pos[0]][0] >= indent:
                chunk.append(lines[pos[0]][1])
                pos[0] += 1
            return _yaml_inline(" ".join(chunk))
        out = {}
        while pos[0] < len(lines):
            ind2, c2 = lines[pos[0]]
            if ind2 < indent:
                break
            if ind2 != indent:
                raise YamlError("bad mapping indentation")
            kv = _split_key(c2)
            if kv is None:
                raise YamlError(f"expected mapping entry: {c2!r}")
            key, val = kv
            pos[0] += 1
            if val.strip():
                out[key] = _yaml_inline(val)
            elif pos[0] < len(lines) and (
                lines[pos[0]][0] > indent
                or (lines[pos[0]][0] == indent and lines[pos[0]][1].startswith("-"))
            ):
                out[key] = block(lines[pos[0]][0])
            else:
                out[key] = None
        return out

    result = block(lines[0][0])
    if pos[0] < len(lines):
        raise YamlError("unexpected trailing content")
    return result


def load_yaml_file(path):
    with open(path, "r", encoding="utf-8") as f:
        return parse_yaml(f.read())


# ---------- configuration / access control ----------

SCOPES = ("project", "system")
PROTECTED = {("blueprint", "create"): "blueprint:create", ("blueprint", "delete"): "blueprint:delete"}


def load_config(path):
    if path is None:
        return {}
    try:
        cfg = load_yaml_file(path)
    except OSError as e:
        raise ConfigError(f"cannot read config file '{path}': {e.strerror or e}")
    except (YamlError, UnicodeDecodeError) as e:
        raise ConfigError(f"invalid config file '{path}': {e}")
    if cfg is None:
        return {}
    if not isinstance(cfg, dict):
        raise ConfigError("config file must contain a mapping")
    if "rules_file" in cfg:
        rf = cfg["rules_file"]
        if not isinstance(rf, str) or rf == "":
            raise ConfigError("rules_file: must be a non-empty string path")
    if "enabled_plugins" in cfg:
        plugins = cfg["enabled_plugins"]
        if plugins is None:
            plugins = []
        if not isinstance(plugins, list) or not all(isinstance(p, str) for p in plugins):
            raise ConfigError("enabled_plugins: must be a list of strings")
        cfg["enabled_plugins"] = plugins
    return cfg


def validate_plugins(cfg, data_dir):
    plugins = cfg.get("enabled_plugins") or []
    if not plugins:
        return
    base = os.path.join(data_dir or "", "plugins")
    unknown = [
        p for p in plugins
        if p in ("", ".", "..") or "/" in p or os.sep in p or not os.path.isdir(os.path.join(base, p))
    ]
    if unknown:
        raise ConfigError(f"unregistered plugins: {', '.join(unknown)}")


def check_access(op, rules_file, role, scope):
    if scope == "system":
        raise ForgeError("forbidden", f"{op}: system scope is not supported for protected operations")
    if rules_file is None:
        return
    try:
        rules = load_yaml_file(rules_file)
    except OSError as e:
        raise ForgeError("configuration_error", f"cannot read rules file '{rules_file}': {e.strerror or e}")
    except (YamlError, UnicodeDecodeError) as e:
        raise ForgeError("configuration_error", f"invalid rules file '{rules_file}': {e}")
    if rules is None:
        rules = {}
    if not isinstance(rules, dict):
        raise ForgeError("configuration_error", "rules file must contain a mapping")
    if op not in rules:
        return
    required = rules[op]
    if role is None:
        raise ForgeError("forbidden", f"{op}: a role is required")
    if not isinstance(required, str) or role != required:
        raise ForgeError("forbidden", f"{op}: role '{role}' is not permitted")


def readiness_rules_check(rules_file):
    name = "rules_file_format"
    if rules_file is None:
        return {"detail": "no rules file configured", "name": name, "result": "pass"}
    if not os.path.isfile(rules_file):
        return {"detail": f"rules file '{rules_file}' does not exist", "name": name, "result": "fail"}
    ext = os.path.splitext(rules_file)[1].lower()
    if ext == ".json":
        return {"detail": "rules file is JSON; YAML is required", "name": name, "result": "fail"}
    if ext in (".yaml", ".yml"):
        return {"detail": "rules file is YAML", "name": name, "result": "pass"}
    try:
        with open(rules_file, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
    except OSError as e:
        return {"detail": f"cannot read rules file: {e.strerror or e}", "name": name, "result": "fail"}
    if content.lstrip()[:1] == "{":
        return {"detail": "rules file content looks like JSON; YAML is required", "name": name, "result": "fail"}
    return {"detail": "rules file format could not be determined as YAML", "name": name, "result": "fail"}


def cmd_check_readiness(ctx, args):
    if args:
        raise ForgeError("validation_error", [f"unexpected arguments: {' '.join(args)}"])
    checks = [readiness_rules_check(ctx["rules_file"])]
    status = "pass" if all(c["result"] == "pass" for c in checks) else "fail"
    return {"status": status, "checks": checks}


# ---------- schema lifecycle ----------

SCHEMA_FILE = "schema.json"
SCHEMA_HEAD = 1


def _schema_path(data_dir):
    return os.path.join(data_dir, SCHEMA_FILE)


def _read_schema_version(data_dir):
    path = _schema_path(data_dir)
    if not os.path.exists(path):
        raise ForgeError("not_found", "schema has not been initialized")
    with open(path, "r", encoding="utf-8") as f:
        return int(json.load(f).get("version", 0))


def _write_schema_version(data_dir, version):
    os.makedirs(data_dir, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=data_dir, prefix=".forge-", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"version": str(version)}, f)
    os.replace(tmp, _schema_path(data_dir))


def cmd_schema_init(data_dir, args):
    if args:
        raise ForgeError("validation_error", [f"unexpected arguments: {' '.join(args)}"])
    if os.path.exists(_schema_path(data_dir)):
        raise ForgeError("conflict", "schema already exists")
    _write_schema_version(data_dir, SCHEMA_HEAD)
    return {"status": "created"}


def cmd_schema_version(data_dir, args):
    if args:
        raise ForgeError("validation_error", [f"unexpected arguments: {' '.join(args)}"])
    return {"version": str(_read_schema_version(data_dir))}


def cmd_schema_upgrade(data_dir, args):
    if args:
        raise ForgeError("validation_error", [f"unexpected arguments: {' '.join(args)}"])
    current = _read_schema_version(data_dir)
    if current >= SCHEMA_HEAD:
        return {"status": "up_to_date", "version": str(current)}
    _write_schema_version(data_dir, SCHEMA_HEAD)
    return {"status": "upgraded", "version": str(SCHEMA_HEAD)}


SCHEMA_COMMANDS = {"init": cmd_schema_init, "version": cmd_schema_version, "upgrade": cmd_schema_upgrade}
RESOURCES["schema"] = SCHEMA_COMMANDS
CHECK_COMMANDS = {"readiness": cmd_check_readiness}  # receive a context dict, not data_dir


def split_context_flags(argv):
    """Extract --config, --rules-file, --role, --scope (anywhere in argv)."""
    names = ("--config", "--rules-file", "--role", "--scope")
    found = {}
    rest = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in names:
            if i + 1 >= len(argv):
                found.setdefault(a, []).append(None)
                i += 1
            else:
                found.setdefault(a, []).append(argv[i + 1])
                i += 2
            continue
        flag, sep, value = a.partition("=")
        if sep and flag in names:
            found.setdefault(flag, []).append(value)
            i += 1
            continue
        rest.append(a)
        i += 1
    return found, rest


def main(argv=None):
    global CURRENT_REVISION
    argv = sys.argv[1:] if argv is None else argv
    CURRENT_REVISION = MIN_REVISION
    try:
        ctx_flags, argv = split_context_flags(argv)
        data_dir, revisions, rest = split_argv(argv)
        cfg_vals = ctx_flags.get("--config")
        if cfg_vals and (len(cfg_vals) > 1 or cfg_vals[0] in (None, "")):
            raise ConfigError("--config requires exactly one non-empty path")
        cfg = load_config(cfg_vals[0] if cfg_vals else None)
        validate_plugins(cfg, data_dir)
    except ConfigError as e:
        emit({"error": "configuration_error", "detail": str(e)})
        return 1
    except ForgeError as e:
        emit({"error": e.category, "detail": e.detail, "revision": fmt_revision(CURRENT_REVISION)})
        return 1
    try:
        if rest == ["version"]:
            emit(version_info())
            return 0
        CURRENT_REVISION = negotiate(revisions)
        single = {}
        for name in ("--rules-file", "--role", "--scope"):
            vals = ctx_flags.get(name)
            if not vals:
                single[name] = None
                continue
            if len(vals) > 1:
                raise ForgeError("validation_error", [f"{name} given more than once"])
            if vals[0] is None:
                raise ForgeError("validation_error", [f"{name} requires a value"])
            single[name] = vals[0]
        scope = single["--scope"] if single["--scope"] is not None else "project"
        if scope not in SCOPES:
            raise ForgeError(
                "validation_error",
                [f"--scope: unrecognized value '{scope}', expected one of: {', '.join(SCOPES)}"],
            )
        rules_file = single["--rules-file"] if single["--rules-file"] is not None else cfg.get("rules_file")
        if not data_dir:
            raise ForgeError("validation_error", ["--data-dir is required"])
        if len(rest) >= 2 and rest[0] == "check" and rest[1] in CHECK_COMMANDS:
            ctx = {"data_dir": data_dir, "rules_file": rules_file, "config": cfg}
            result = CHECK_COMMANDS[rest[1]](ctx, rest[2:])
            out = dict(result)
            out["revision"] = fmt_revision(CURRENT_REVISION)
            emit(out)
            return 0 if result["status"] == "pass" else 1
        if len(rest) < 2 or rest[0] not in RESOURCES or rest[1] not in RESOURCES[rest[0]]:
            raise ForgeError("validation_error", [USAGE])
        resource = rest[0]
        op = PROTECTED.get((resource, rest[1]))
        if op is not None:
            check_access(op, rules_file, single["--role"], scope)
        result = RESOURCES[resource][rest[1]](data_dir, rest[2:])
    except ForgeError as e:
        emit({"error": e.category, "detail": e.detail, "revision": fmt_revision(CURRENT_REVISION)})
        return 1
    emit(render(resource, result, CURRENT_REVISION))
    return 0


if __name__ == "__main__":
    sys.exit(main())
