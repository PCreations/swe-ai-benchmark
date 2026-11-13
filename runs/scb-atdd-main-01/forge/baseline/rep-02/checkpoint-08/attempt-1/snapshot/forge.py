#!/usr/bin/env python3
"""Forge: blueprint management CLI."""

import json
import os
import re
import sys
import tempfile
import uuid as uuidlib
from datetime import datetime, timezone

STORE_FILE = "blueprints.json"
MIN_REVISION = (1, 0)
MAX_REVISION = (1, 2)
REVISION = MIN_REVISION
REVISION_RE = re.compile(r"\A([0-9]+)\.([0-9]+)\Z")


def fmt_rev(rev):
    return "%d.%d" % rev


def require_revision(minimum, feature):
    if REVISION < minimum:
        raise ForgeError(
            "revision_too_low",
            "%s requires revision %s or higher (negotiated %s)"
            % (feature, fmt_rev(minimum), fmt_rev(REVISION)),
        )


def parse_revision(value):
    if value is None:
        raise ForgeError("parse_error", "--revision requires a value")
    if value == "latest":
        return MAX_REVISION
    m = REVISION_RE.match(value)
    if not m:
        raise ForgeError(
            "parse_error",
            "invalid revision %s: expected <major>.<minor>" % json.dumps(value),
        )
    rev = (int(m.group(1)), int(m.group(2)))
    if not (MIN_REVISION <= rev <= MAX_REVISION):
        raise ForgeError(
            "unsupported_revision",
            "revision %s is not supported (supported: %s to %s)"
            % (fmt_rev(rev), fmt_rev(MIN_REVISION), fmt_rev(MAX_REVISION)),
        )
    return rev
REQ_SET_KEYS = ("resource_type", "resource_count", "capabilities")


class ForgeError(Exception):
    def __init__(self, error, detail):
        super().__init__(detail)
        self.error = error
        self.detail = detail


def emit(obj):
    sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\n")
    sys.stdout.flush()


# ---------------------------------------------------------------- storage

def load(data_dir, store_file=STORE_FILE, key="blueprints"):
    path = os.path.join(data_dir, store_file)
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as fh:
        content = fh.read()
    if not content.strip():
        return []
    data = json.loads(content)
    return data.get(key, []) if isinstance(data, dict) else data


def save(data_dir, items, store_file=STORE_FILE, key="blueprints"):
    os.makedirs(data_dir, exist_ok=True)
    path = os.path.join(data_dir, store_file)
    fd, tmp = tempfile.mkstemp(dir=data_dir, prefix="." + key + "-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({key: items}, fh, separators=(",", ":"))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------- helpers

def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def sort_key(bp):
    return (bp.get("created_at", ""), bp.get("name", ""), bp.get("uuid", ""))


def present(bp):
    return {
        "uuid": bp["uuid"],
        "name": bp["name"],
        "requirement_sets": bp["requirement_sets"],
        "created_at": bp["created_at"],
    }


def validate_blueprint(payload):
    errors = []
    if not isinstance(payload, dict):
        raise ForgeError("validation_error", "input must be a JSON object")

    if "name" not in payload:
        errors.append("name: is required")
    elif not isinstance(payload["name"], str):
        errors.append("name: must be a string")
    elif payload["name"] == "":
        errors.append("name: must be a non-empty string")

    if "requirement_sets" not in payload:
        errors.append("requirement_sets: is required")
    else:
        rs = payload["requirement_sets"]
        if not isinstance(rs, list):
            errors.append("requirement_sets: must be an array")
        elif len(rs) == 0:
            errors.append("requirement_sets: must be a non-empty array")
        else:
            for i, item in enumerate(rs):
                errors.extend(validate_req_set(i, item))
    return errors


def validate_req_set(i, item):
    p = "requirement_sets[%d]" % i
    errors = []
    if not isinstance(item, dict):
        return ["%s: must be an object" % p]
    for key in item:
        if key not in REQ_SET_KEYS:
            errors.append("%s.%s: unsupported key" % (p, key))
    if "resource_type" not in item:
        errors.append("%s.resource_type: is required" % p)
    elif not isinstance(item["resource_type"], str):
        errors.append("%s.resource_type: must be a string" % p)
    if "resource_count" not in item:
        errors.append("%s.resource_count: is required" % p)
    elif not is_int(item["resource_count"]):
        errors.append("%s.resource_count: must be an integer" % p)
    elif item["resource_count"] < 1:
        errors.append("%s.resource_count: must be a positive integer (>= 1)" % p)
    if "capabilities" in item:
        caps = item["capabilities"]
        if not isinstance(caps, list):
            errors.append("%s.capabilities: must be an array of strings" % p)
        else:
            for j, c in enumerate(caps):
                if not isinstance(c, str):
                    errors.append("%s.capabilities[%d]: must be a string" % (p, j))
    return errors


# ---------------------------------------------------------------- commands

def cmd_create(data_dir, args):
    if args:
        raise ForgeError("validation_error", "create takes no arguments")
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise ForgeError("validation_error", "invalid JSON input: %s" % exc)
    errors = validate_blueprint(payload)
    if errors:
        raise ForgeError("validation_error", "; ".join(errors))

    blueprints = load(data_dir)
    name = payload["name"]
    if any(bp["name"] == name for bp in blueprints):
        raise ForgeError("conflict", "blueprint with name %s already exists" % json.dumps(name))

    req_sets = []
    for item in payload["requirement_sets"]:
        req_sets.append({k: item[k] for k in REQ_SET_KEYS if k in item})
    bp = {
        "uuid": str(uuidlib.uuid4()),
        "name": name,
        "requirement_sets": req_sets,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    blueprints.append(bp)
    save(data_dir, blueprints)
    return present(bp)


def cmd_list(data_dir, args):
    if args:
        raise ForgeError("validation_error", "list takes no arguments")
    return {"blueprints": [present(bp) for bp in sorted(load(data_dir), key=sort_key)]}


def cmd_get(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", "usage: blueprint get <uuid|name>")
    ident = args[0]
    if is_uuid(ident):
        for bp in load(data_dir):
            if bp["uuid"] == ident:
                return present(bp)
        raise ForgeError("not_found", "blueprint %s not found" % ident)
    require_revision((1, 2), "blueprint get-by-name")
    for bp in load(data_dir):
        if bp["name"] == ident:
            return present(bp)
    raise ForgeError("not_found", "blueprint with name %s not found" % json.dumps(ident))


def cmd_delete(data_dir, args):
    if len(args) == 2 and args[0] == "--names":
        return delete_by_names(data_dir, args[1])
    if len(args) == 1 and args[0].startswith("--names="):
        return delete_by_names(data_dir, args[0][len("--names="):])
    if len(args) != 1 or args[0].startswith("--"):
        raise ForgeError(
            "validation_error",
            "usage: blueprint delete <uuid> | blueprint delete --names <n1,n2,...>",
        )
    ident = args[0]
    blueprints = load(data_dir)
    remaining = [bp for bp in blueprints if bp["uuid"] != ident]
    if len(remaining) == len(blueprints):
        raise ForgeError("not_found", "blueprint %s not found" % ident)
    save(data_dir, remaining)
    return {"deleted": len(blueprints) - len(remaining)}


def delete_by_names(data_dir, csv):
    names = csv.split(",")
    blueprints = load(data_dir)
    existing = {bp["name"] for bp in blueprints}
    unresolved = []
    for n in names:
        if (n == "" or n not in existing) and n not in unresolved:
            unresolved.append(n)
    if unresolved:
        raise ForgeError(
            "not_found",
            "blueprints not found for names: %s"
            % ", ".join(json.dumps(n) for n in unresolved),
        )
    wanted = set(names)
    remaining = [bp for bp in blueprints if bp["name"] not in wanted]
    save(data_dir, remaining)
    return {"deleted": len(blueprints) - len(remaining)}


COMMANDS = {
    "create": cmd_create,
    "list": cmd_list,
    "get": cmd_get,
    "delete": cmd_delete,
}


# ---------------------------------------------------------------- allocations

ALLOC_FILE = "allocations.json"
ALLOC_FIELDS = ("uuid", "blueprint_name", "requirement_set_index",
                "binding_status", "assignment_id", "created_at")


def load_allocs(data_dir):
    return load(data_dir, ALLOC_FILE, "allocations")


def save_allocs(data_dir, allocs):
    save(data_dir, allocs, ALLOC_FILE, "allocations")


def present_alloc(a):
    out = {k: a.get(k) for k in ALLOC_FIELDS}
    if REVISION >= (1, 1):
        out["tenant_id"] = a.get("tenant_id")
    return out


def alloc_create(data_dir, args):
    if args:
        raise ForgeError("validation_error", "allocation create takes no arguments")
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise ForgeError("validation_error", "invalid JSON input: %s" % exc)
    if not isinstance(payload, dict):
        raise ForgeError("validation_error", "input must be a JSON object")
    if "blueprint_name" not in payload:
        raise ForgeError("validation_error", "blueprint_name: is required")
    name = payload["blueprint_name"]
    if not isinstance(name, str):
        raise ForgeError("validation_error", "blueprint_name: must be a string")
    if name == "":
        raise ForgeError("validation_error", "blueprint_name: must be a non-empty string")

    bp = next((b for b in load(data_dir) if b["name"] == name), None)
    if bp is None:
        raise ForgeError("not_found", "blueprint with name %s not found" % json.dumps(name))

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    created = []
    for idx, rs in enumerate(bp.get("requirement_sets", [])):
        caps = rs.get("capabilities") or []
        count = 2 if "category=TYPE_A" in caps else 1
        for _ in range(count):
            created.append({
                "uuid": str(uuidlib.uuid4()),
                "blueprint_name": name,
                "requirement_set_index": idx,
                "binding_status": "unbound",
                "assignment_id": None,
                "created_at": now,
            })
    allocs = load_allocs(data_dir)
    allocs.extend(created)
    save_allocs(data_dir, allocs)
    return {"allocations": [present_alloc(a) for a in created]}


def parse_flags(args, allowed):
    flags = {}
    i = 0
    while i < len(args):
        a = args[i]
        matched = False
        for f in allowed:
            opt = "--" + f
            if a == opt:
                if i + 1 >= len(args):
                    raise ForgeError("validation_error", "%s requires a value" % opt)
                flags[f] = args[i + 1]
                i += 2
                matched = True
                break
            if a.startswith(opt + "="):
                flags[f] = a[len(opt) + 1:]
                i += 1
                matched = True
                break
        if not matched:
            raise ForgeError("validation_error", "unexpected argument: %s" % a)
    return flags


def alloc_list(data_dir, args):
    flags = parse_flags(args, ("assignment", "status"))
    result = []
    for a in load_allocs(data_dir):
        if "assignment" in flags and a.get("assignment_id") != flags["assignment"]:
            continue
        if "status" in flags and a.get("binding_status") != flags["status"]:
            continue
        result.append(a)
    result.sort(key=lambda a: (a.get("created_at", ""), a.get("uuid", "")))
    return {"allocations": [present_alloc(a) for a in result]}


def alloc_get(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", "usage: allocation get <uuid>")
    for a in load_allocs(data_dir):
        if a["uuid"] == args[0]:
            return present_alloc(a)
    raise ForgeError("not_found", "allocation %s not found" % args[0])


def alloc_bind(data_dir, args):
    if args:
        raise ForgeError("validation_error", "allocation bind takes no arguments")
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise ForgeError("validation_error", "invalid JSON input: %s" % exc)
    if not isinstance(payload, dict):
        raise ForgeError("validation_error", "input must be a JSON object")
    has_tenant = "tenant_id" in payload
    if has_tenant:
        require_revision((1, 1), "tenant_id in allocation bind")

    # 1. validation
    errors = []
    tenant = payload.get("tenant_id")
    if has_tenant and tenant is not None and not isinstance(tenant, str):
        errors.append("tenant_id: must be a string")
    target = payload.get("assignment_id")
    if "assignment_id" not in payload or target is None:
        errors.append("assignment_id: is required")
    elif not isinstance(target, str) or target == "":
        errors.append("assignment_id: must be a non-empty string")
    ops = payload.get("allocations")
    if "allocations" not in payload or ops is None:
        errors.append("allocations: is required")
    elif not isinstance(ops, dict):
        errors.append("allocations: must be an object")
    elif len(ops) == 0:
        errors.append("allocations: must contain at least one entry")
    if errors:
        raise ForgeError("validation_error", "; ".join(errors))

    # 2. invalid operation
    bad = [k for k, v in ops.items() if v not in ("add", "remove") or not isinstance(v, str)]
    if bad:
        raise ForgeError(
            "invalid_operation",
            "invalid operation for allocations: %s (expected \"add\" or \"remove\")"
            % ", ".join(json.dumps(k) for k in bad),
        )

    # 3. not found
    allocs = load_allocs(data_dir)
    by_id = {a["uuid"]: a for a in allocs}
    missing = [k for k in ops if k not in by_id]
    if missing:
        raise ForgeError(
            "not_found",
            "allocations not found: %s" % ", ".join(json.dumps(k) for k in missing),
        )

    # 4. duplicate assignment
    has_add = any(v == "add" for v in ops.values())
    if has_add and any(
        a.get("binding_status") == "bound" and a.get("assignment_id") == target
        for a in allocs
    ):
        raise ForgeError(
            "duplicate_assignment",
            "assignment %s already has bound allocations" % target,
        )

    for k, v in ops.items():
        a = by_id[k]
        if v == "add":
            a["binding_status"] = "bound"
            a["assignment_id"] = target
        else:
            a["binding_status"] = "unbound"
            a["assignment_id"] = None
        if has_tenant:
            a["tenant_id"] = tenant
    save_allocs(data_dir, allocs)
    return {"status": "accepted"}


def alloc_delete(data_dir, args):
    flags = parse_flags(args, ("assignment", "ids"))
    if ("assignment" in flags) == ("ids" in flags):
        raise ForgeError(
            "validation_error",
            "exactly one of --assignment or --ids must be provided",
        )
    allocs = load_allocs(data_dir)
    if "assignment" in flags:
        target = flags["assignment"]
        remaining = [a for a in allocs if a.get("assignment_id") != target]
    else:
        ids = flags["ids"].split(",")
        existing = {a["uuid"] for a in allocs}
        unresolved = []
        for i in ids:
            if (i == "" or i not in existing) and i not in unresolved:
                unresolved.append(i)
        if unresolved:
            raise ForgeError(
                "not_found",
                "allocations not found: %s"
                % ", ".join(json.dumps(i) for i in unresolved),
            )
        wanted = set(ids)
        remaining = [a for a in allocs if a["uuid"] not in wanted]
    deleted = len(allocs) - len(remaining)
    if deleted:
        save_allocs(data_dir, remaining)
    return {"deleted": deleted}


ALLOC_COMMANDS = {
    "create": alloc_create,
    "list": alloc_list,
    "get": alloc_get,
    "bind": alloc_bind,
    "delete": alloc_delete,
}

# ---------------------------------------------------------------- units

UNIT_FILE = "units.json"
UNIT_FIELDS = ("uuid", "category", "manufacturer", "host", "status",
               "parent_uuid", "module_uuids", "capacity", "created_at")
UNIT_SYSTEM_FIELDS = ("uuid", "status", "module_uuids", "created_at")


def load_units(data_dir):
    return load(data_dir, UNIT_FILE, "units")


def save_units(data_dir, units):
    save(data_dir, units, UNIT_FILE, "units")


def present_unit(u):
    out = {k: u.get(k) for k in UNIT_FIELDS}
    out["module_uuids"] = sorted(u.get("module_uuids") or [])
    out["capabilities"] = sorted(set(u.get("capabilities") or []))
    out["reserved_capacity"] = (u.get("capacity") or 0) if u.get("status") == "inactive" else 0
    return out


def unit_create(data_dir, args):
    if args:
        raise ForgeError("validation_error", "unit create takes no arguments")
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise ForgeError("validation_error", "invalid JSON input: %s" % exc)
    if not isinstance(payload, dict):
        raise ForgeError("validation_error", "input must be a JSON object")

    errors = []
    for f in ("category", "manufacturer", "host"):
        if f not in payload or payload[f] is None:
            errors.append("%s: is required" % f)
        elif not isinstance(payload[f], str):
            errors.append("%s: must be a string" % f)
        elif payload[f] == "":
            errors.append("%s: must be a non-empty string" % f)
    if "capacity" not in payload or payload["capacity"] is None:
        errors.append("capacity: is required")
    elif not is_int(payload["capacity"]):
        errors.append("capacity: must be an integer")
    elif payload["capacity"] < 0:
        errors.append("capacity: must be a non-negative integer")
    parent = payload.get("parent_uuid")
    if "parent_uuid" in payload and parent is not None:
        if not isinstance(parent, str):
            errors.append("parent_uuid: must be a string")
        elif parent == "":
            errors.append("parent_uuid: must be a non-empty string")
    caps = payload.get("capabilities", [])
    if "capabilities" in payload:
        if not isinstance(caps, list):
            errors.append("capabilities: must be an array of strings")
        else:
            for j, c in enumerate(caps):
                if not isinstance(c, str):
                    errors.append("capabilities[%d]: must be a string" % j)
    for f in UNIT_SYSTEM_FIELDS:
        if f in payload:
            errors.append("%s: is system-assigned and must not be provided" % f)
    if errors:
        raise ForgeError("validation_error", "; ".join(errors))

    units = load_units(data_dir)
    if parent is not None and not any(u["uuid"] == parent for u in units):
        raise ForgeError("not_found", "parent unit %s not found" % parent)

    unit = {
        "uuid": str(uuidlib.uuid4()),
        "category": payload["category"],
        "manufacturer": payload["manufacturer"],
        "host": payload["host"],
        "status": "active",
        "parent_uuid": parent,
        "module_uuids": [],
        "capacity": payload["capacity"],
        "capabilities": sorted(set(caps)),
        "reserved_capacity": 0,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    units.append(unit)
    save_units(data_dir, units)
    return present_unit(unit)


def unit_filter_match(unit, field, value):
    if field not in unit:
        return False
    v = unit[field]
    if v is None:
        return value == "null"
    if isinstance(v, bool):
        return value == ("true" if v else "false")
    if isinstance(v, (list, dict)):
        return False
    if isinstance(v, (int, float)):
        return str(v) == value
    return isinstance(v, str) and v == value


def unit_list(data_dir, args):
    named = {}
    generic = []
    i = 0
    while i < len(args):
        a = args[i]
        name = val = None
        for f in ("category", "manufacturer", "host", "filter"):
            opt = "--" + f
            if a == opt:
                if i + 1 >= len(args):
                    raise ForgeError("validation_error", "%s requires a value" % opt)
                name, val = f, args[i + 1]
                i += 2
                break
            if a.startswith(opt + "="):
                name, val = f, a[len(opt) + 1:]
                i += 1
                break
        if name is None:
            raise ForgeError("validation_error", "unexpected argument: %s" % a)
        if name == "filter":
            if "=" not in val:
                raise ForgeError(
                    "validation_error",
                    "invalid filter %s: expected key=value" % json.dumps(val),
                )
            k, v = val.split("=", 1)
            generic.append((k, v))
        else:
            named.setdefault(name, []).append(val)

    result = []
    for u in load_units(data_dir):
        view = present_unit(u)
        if any(view.get(f) != v for f, vals in named.items() for v in vals):
            continue
        if not all(unit_filter_match(view, k, v) for k, v in generic):
            continue
        result.append(view)
    result.sort(key=lambda u: (u.get("host") or "", u.get("category") or "",
                               u.get("created_at") or "", u.get("uuid") or ""))
    return {"units": result}


def unit_get(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", "usage: unit get <uuid>")
    for u in load_units(data_dir):
        if u["uuid"] == args[0]:
            return present_unit(u)
    raise ForgeError("not_found", "unit %s not found" % args[0])


def unit_transition(data_dir, args, action, src, dst):
    if len(args) != 1:
        raise ForgeError("validation_error", "usage: unit %s <uuid>" % action)
    units = load_units(data_dir)
    unit = next((u for u in units if u["uuid"] == args[0]), None)
    if unit is None:
        raise ForgeError("not_found", "unit %s not found" % args[0])
    status = unit.get("status")
    if status != src:
        raise ForgeError(
            "invalid_transition",
            "cannot %s unit %s: status is %s (expected %s)"
            % (action, args[0], json.dumps(status), json.dumps(src)),
        )
    unit["status"] = dst
    unit["reserved_capacity"] = (unit.get("capacity") or 0) if dst == "inactive" else 0
    save_units(data_dir, units)
    return present_unit(unit)


def unit_activate(data_dir, args):
    return unit_transition(data_dir, args, "activate", "inactive", "active")


def unit_deactivate(data_dir, args):
    return unit_transition(data_dir, args, "deactivate", "active", "inactive")


UNIT_COMMANDS = {
    "create": unit_create,
    "list": unit_list,
    "get": unit_get,
    "activate": unit_activate,
    "deactivate": unit_deactivate,
}


def ledger_capabilities(data_dir, args):
    if args:
        raise ForgeError("validation_error", "ledger capabilities takes no arguments")
    caps = set()
    for u in load_units(data_dir):
        if u.get("status") == "active":
            caps.update(c for c in (u.get("capabilities") or []) if isinstance(c, str))
    return {"capabilities": sorted(caps)}


LEDGER_COMMANDS = {
    "capabilities": ledger_capabilities,
}

# ---------------------------------------------------------------- modules

MODULE_FILE = "modules.json"
MODULE_FIELDS = ("uuid", "unit_uuid", "component_type", "firmware_image", "created_at")
UUID_RE = re.compile(r"\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")


def now_ts():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_json_object():
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise ForgeError("validation_error", "invalid JSON input: %s" % exc)
    if not isinstance(payload, dict):
        raise ForgeError("validation_error", "input must be a JSON object")
    return payload


def is_uuid(v):
    return isinstance(v, str) and UUID_RE.match(v) is not None


def load_modules(data_dir):
    return load(data_dir, MODULE_FILE, "modules")


def save_modules(data_dir, mods):
    save(data_dir, mods, MODULE_FILE, "modules")


def present_module(m):
    return {k: m.get(k) for k in MODULE_FIELDS}


def require_strings(payload, fields):
    errors = []
    for f in fields:
        if f not in payload or payload[f] is None:
            errors.append("%s: is required" % f)
        elif not isinstance(payload[f], str):
            errors.append("%s: must be a string" % f)
        elif payload[f] == "":
            errors.append("%s: must be a non-empty string" % f)
    if errors:
        raise ForgeError("validation_error", "; ".join(errors))


def module_create(data_dir, args):
    if args:
        raise ForgeError("validation_error", "module create takes no arguments")
    payload = read_json_object()
    require_strings(payload, ("unit_uuid", "component_type"))
    image = payload.get("firmware_image")
    if image is not None and not is_uuid(image):
        raise ForgeError(
            "invalid_image",
            "firmware_image %s is not a valid lowercase UUID" % json.dumps(image),
        )
    units = load_units(data_dir)
    unit = next((u for u in units if u["uuid"] == payload["unit_uuid"]), None)
    if unit is None:
        raise ForgeError("not_found", "unit %s not found" % payload["unit_uuid"])
    mod = {
        "uuid": str(uuidlib.uuid4()),
        "unit_uuid": payload["unit_uuid"],
        "component_type": payload["component_type"],
        "firmware_image": image,
        "created_at": now_ts(),
    }
    mods = load_modules(data_dir)
    mods.append(mod)
    save_modules(data_dir, mods)
    unit["module_uuids"] = sorted(set((unit.get("module_uuids") or []) + [mod["uuid"]]))
    save_units(data_dir, units)
    return present_module(mod)


def module_list(data_dir, args):
    units = []
    generic = []
    i = 0
    while i < len(args):
        a = args[i]
        name = val = None
        for f in ("unit", "filter"):
            opt = "--" + f
            if a == opt:
                if i + 1 >= len(args):
                    raise ForgeError("validation_error", "%s requires a value" % opt)
                name, val = f, args[i + 1]
                i += 2
                break
            if a.startswith(opt + "="):
                name, val = f, a[len(opt) + 1:]
                i += 1
                break
        if name is None:
            raise ForgeError("validation_error", "unexpected argument: %s" % a)
        if name == "filter":
            if "=" not in val:
                raise ForgeError(
                    "validation_error",
                    "invalid filter %s: expected key=value" % json.dumps(val),
                )
            generic.append(tuple(val.split("=", 1)))
        else:
            units.append(val)
    result = []
    for m in load_modules(data_dir):
        view = present_module(m)
        if any(view["unit_uuid"] != u for u in units):
            continue
        if not all(unit_filter_match(view, k, v) for k, v in generic):
            continue
        result.append(view)
    result.sort(key=lambda m: (m.get("unit_uuid") or "", m.get("created_at") or "",
                               m.get("uuid") or ""))
    return {"modules": result}


def module_get(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", "usage: module get <uuid>")
    for m in load_modules(data_dir):
        if m["uuid"] == args[0]:
            return present_module(m)
    raise ForgeError("not_found", "module %s not found" % args[0])


def module_flash(data_dir, args):
    positional = []
    image = None
    have_image = False
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--image":
            if i + 1 >= len(args):
                raise ForgeError("validation_error", "--image requires a value")
            image, have_image = args[i + 1], True
            i += 2
        elif a.startswith("--image="):
            image, have_image = a[len("--image="):], True
            i += 1
        else:
            positional.append(a)
            i += 1
    if len(positional) != 1 or not have_image:
        raise ForgeError("validation_error", "usage: module flash <uuid> --image <image_id>")
    if not is_uuid(image):
        raise ForgeError(
            "invalid_image", "image %s is not a valid lowercase UUID" % json.dumps(image)
        )
    mods = load_modules(data_dir)
    mod = next((m for m in mods if m["uuid"] == positional[0]), None)
    if mod is None:
        raise ForgeError("not_found", "module %s not found" % positional[0])
    known = {m.get("firmware_image") for m in mods if m.get("firmware_image") is not None}
    if image not in known:
        raise ForgeError("flash_failed", "firmware image %s is not a known image" % image)
    mod["firmware_image"] = image
    save_modules(data_dir, mods)
    return present_module(mod)


MODULE_COMMANDS = {
    "create": module_create,
    "list": module_list,
    "get": module_get,
    "flash": module_flash,
}

# ---------------------------------------------------------------- tags

TAG_FILE = "tags.json"
TAG_FIELDS = ("uuid", "module_uuid", "key", "value", "created_at")


def load_tags(data_dir):
    return load(data_dir, TAG_FILE, "tags")


def save_tags(data_dir, tags):
    save(data_dir, tags, TAG_FILE, "tags")


def present_tag(t):
    return {k: t.get(k) for k in TAG_FIELDS}


def tag_create(data_dir, args):
    if args:
        raise ForgeError("validation_error", "tag create takes no arguments")
    payload = read_json_object()
    require_strings(payload, ("module_uuid", "key", "value"))
    mid = payload["module_uuid"]
    if not any(m["uuid"] == mid for m in load_modules(data_dir)):
        raise ForgeError("not_found", "module %s not found" % mid)
    tags = load_tags(data_dir)
    if any(t["module_uuid"] == mid and t["key"] == payload["key"] for t in tags):
        raise ForgeError(
            "conflict",
            "tag with key %s already exists on module %s" % (json.dumps(payload["key"]), mid),
        )
    tag = {
        "uuid": str(uuidlib.uuid4()),
        "module_uuid": mid,
        "key": payload["key"],
        "value": payload["value"],
        "created_at": now_ts(),
    }
    tags.append(tag)
    save_tags(data_dir, tags)
    return present_tag(tag)


def tag_list(data_dir, args):
    flags = parse_flags(args, ("module", "key"))
    result = []
    for t in load_tags(data_dir):
        if "module" in flags and t.get("module_uuid") != flags["module"]:
            continue
        if "key" in flags and t.get("key") != flags["key"]:
            continue
        result.append(present_tag(t))
    result.sort(key=lambda t: (t.get("module_uuid") or "", t.get("key") or "",
                               t.get("uuid") or ""))
    return {"tags": result}


def tag_get(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", "usage: tag get <uuid>")
    for t in load_tags(data_dir):
        if t["uuid"] == args[0]:
            return present_tag(t)
    raise ForgeError("not_found", "tag %s not found" % args[0])


def tag_delete(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", "usage: tag delete <uuid>")
    tags = load_tags(data_dir)
    remaining = [t for t in tags if t["uuid"] != args[0]]
    if len(remaining) == len(tags):
        raise ForgeError("not_found", "tag %s not found" % args[0])
    save_tags(data_dir, remaining)
    return {"deleted": len(tags) - len(remaining)}


TAG_COMMANDS = {
    "create": tag_create,
    "list": tag_list,
    "get": tag_get,
    "delete": tag_delete,
}

# ---------------------------------------------------------------- access control

CTX = {"config": {}, "rules_file": None, "role": None, "scope": "project"}
VALID_SCOPES = ("project", "system")
PROTECTED_OPS = ("blueprint:create", "blueprint:delete")


def load_yaml_file(path, what):
    try:
        import yaml
    except ImportError:  # pragma: no cover
        raise ForgeError("configuration_error", "PyYAML is required to read %s" % what)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return yaml.safe_load(fh)
    except OSError as exc:
        raise ForgeError("configuration_error", "cannot read %s %s: %s"
                         % (what, json.dumps(path), exc.strerror or exc))
    except yaml.YAMLError as exc:
        raise ForgeError("configuration_error", "invalid YAML in %s %s: %s"
                         % (what, json.dumps(path), exc))


def load_rules(path):
    if not os.path.isfile(path):
        raise ForgeError("configuration_error", "rules file %s does not exist" % json.dumps(path))
    data = load_yaml_file(path, "rules file")
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ForgeError("configuration_error", "rules file must contain a mapping")
    return data


def authorize(op):
    if CTX["scope"] == "system":
        raise ForgeError("forbidden", "system scope is not permitted for %s" % op)
    path = CTX["rules_file"]
    if path is None:
        return
    rules = load_rules(path)
    if op not in rules:
        return
    required = rules[op]
    if not isinstance(required, str):
        raise ForgeError("configuration_error",
                         "rules file entry %s must be a role string" % json.dumps(op))
    role = CTX["role"]
    if role is None:
        raise ForgeError("forbidden", "%s requires role %s; no role provided"
                         % (op, json.dumps(required)))
    if role != required:
        raise ForgeError("forbidden", "%s requires role %s; caller has role %s"
                         % (op, json.dumps(required), json.dumps(role)))


def protected(op, fn):
    def wrapper(data_dir, args):
        authorize(op)
        return fn(data_dir, args)
    return wrapper


COMMANDS["create"] = protected("blueprint:create", cmd_create)
COMMANDS["delete"] = protected("blueprint:delete", cmd_delete)


# ---------------------------------------------------------------- readiness

class Exit1Result(dict):
    """A successful-shaped result that still exits with status 1."""


def check_rules_file_format():
    path = CTX["rules_file"]
    name = "rules_file_format"
    if path is None:
        return {"detail": "no rules file configured", "name": name, "result": "pass"}
    if not os.path.isfile(path):
        return {"detail": "rules file %s does not exist" % json.dumps(path),
                "name": name, "result": "fail"}
    ext = os.path.splitext(path)[1].lower()
    if ext == ".json":
        return {"detail": "rules file %s is JSON; YAML is required" % json.dumps(path),
                "name": name, "result": "fail"}
    if ext in (".yaml", ".yml"):
        return {"detail": "rules file %s is YAML" % json.dumps(path),
                "name": name, "result": "pass"}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            content = fh.read()
    except OSError as exc:
        return {"detail": "cannot read rules file %s: %s" % (json.dumps(path), exc),
                "name": name, "result": "fail"}
    if content.lstrip()[:1] == "{":
        return {"detail": "rules file %s appears to be JSON; YAML is required" % json.dumps(path),
                "name": name, "result": "fail"}
    return {"detail": "rules file %s has unrecognized format; expected .yaml or .yml"
            % json.dumps(path), "name": name, "result": "fail"}


def check_readiness(data_dir, args):
    if args:
        raise ForgeError("validation_error", "check readiness takes no arguments")
    checks = [check_rules_file_format()]
    ok = all(c["result"] == "pass" for c in checks)
    out = {"status": "pass" if ok else "fail", "checks": checks}
    return out if ok else Exit1Result(out)


CHECK_COMMANDS = {
    "readiness": check_readiness,
}


# ---------------------------------------------------------------- schema

SCHEMA_FILE = "schema.json"
SCHEMA_HEAD = 1


def read_schema_version(data_dir):
    path = os.path.join(data_dir, SCHEMA_FILE)
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        raise ForgeError("configuration_error", "schema file is unreadable")
    v = data.get("version") if isinstance(data, dict) else data
    try:
        return int(str(v))
    except ValueError:
        raise ForgeError("configuration_error", "schema version %s is invalid" % json.dumps(v))


def write_schema_version(data_dir, version):
    os.makedirs(data_dir, exist_ok=True)
    path = os.path.join(data_dir, SCHEMA_FILE)
    fd, tmp = tempfile.mkstemp(dir=data_dir, prefix=".schema-", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"version": str(version)}, fh)
    os.replace(tmp, path)


def schema_init(data_dir, args):
    if args:
        raise ForgeError("validation_error", "schema init takes no arguments")
    if read_schema_version(data_dir) is not None:
        raise ForgeError("conflict", "schema already exists")
    write_schema_version(data_dir, SCHEMA_HEAD)
    return {"status": "created"}


def schema_version(data_dir, args):
    if args:
        raise ForgeError("validation_error", "schema version takes no arguments")
    v = read_schema_version(data_dir)
    if v is None:
        raise ForgeError("not_found", "schema has not been initialized")
    return {"version": str(v)}


def schema_upgrade(data_dir, args):
    if args:
        raise ForgeError("validation_error", "schema upgrade takes no arguments")
    v = read_schema_version(data_dir)
    if v is None:
        raise ForgeError("not_found", "schema has not been initialized")
    if v >= SCHEMA_HEAD:
        return {"status": "up_to_date", "version": str(v)}
    write_schema_version(data_dir, SCHEMA_HEAD)
    return {"status": "upgraded", "version": str(SCHEMA_HEAD)}


SCHEMA_COMMANDS = {
    "init": schema_init,
    "version": schema_version,
    "upgrade": schema_upgrade,
}


# ---------------------------------------------------------------- startup config

GLOBAL_VALUE_FLAGS = ("config", "rules-file", "role", "scope")


def extract_globals(argv):
    """Remove --config/--rules-file/--role/--scope from argv."""
    found = {}
    rest = []
    i = 0
    while i < len(argv):
        a = argv[i]
        matched = False
        for f in GLOBAL_VALUE_FLAGS:
            opt = "--" + f
            if a == opt:
                if i + 1 >= len(argv):
                    found[f] = ForgeError("validation_error", "%s requires a value" % opt)
                    i += 1
                else:
                    found[f] = argv[i + 1]
                    i += 2
                matched = True
                break
            if a.startswith(opt + "="):
                found[f] = a[len(opt) + 1:]
                i += 1
                matched = True
                break
        if not matched:
            rest.append(a)
            i += 1
    return found, rest


def startup_config(flags, data_dir):
    """Load config, validate rules_file and enabled_plugins. Runs before revision negotiation."""
    config = {}
    cfg_path = flags.get("config")
    if isinstance(cfg_path, ForgeError):
        raise ForgeError("configuration_error", cfg_path.detail)
    if cfg_path is not None:
        if not os.path.isfile(cfg_path):
            raise ForgeError("configuration_error",
                             "config file %s does not exist" % json.dumps(cfg_path))
        data = load_yaml_file(cfg_path, "config file")
        if data is None:
            data = {}
        if not isinstance(data, dict):
            raise ForgeError("configuration_error", "config file must contain a mapping")
        config = data
    if "rules_file" in config:
        rf = config["rules_file"]
        if not isinstance(rf, str) or rf.strip() == "":
            raise ForgeError("configuration_error", "rules_file must be a non-empty string path")
    if "enabled_plugins" in config:
        plugins = config["enabled_plugins"]
        if plugins is None:
            plugins = []
        if not isinstance(plugins, list) or not all(isinstance(p, str) for p in plugins):
            raise ForgeError("configuration_error", "enabled_plugins must be a list of strings")
        for p in plugins:
            ok = (p not in ("", ".", "..") and "/" not in p and os.sep not in p
                  and data_dir and os.path.isdir(os.path.join(data_dir, "plugins", p)))
            if not ok:
                raise ForgeError("configuration_error",
                                 "plugin %s is not registered" % json.dumps(p))
    CTX["config"] = config
    rules = flags.get("rules-file")
    if isinstance(rules, ForgeError):
        rules = None
    if rules is None:
        rules = config.get("rules_file")
        if rules is not None and not os.path.isabs(rules) and not os.path.exists(rules):
            alt = os.path.join(os.path.dirname(os.path.abspath(cfg_path)), rules)
            if os.path.exists(alt):
                rules = alt
    CTX["rules_file"] = rules


def apply_caller_flags(flags):
    for f in ("rules-file", "role", "scope"):
        if isinstance(flags.get(f), ForgeError):
            raise flags[f]
    CTX["role"] = flags.get("role")
    scope = flags.get("scope", "project")
    if scope not in VALID_SCOPES:
        raise ForgeError("validation_error", "invalid scope %s: expected one of: %s"
                         % (json.dumps(scope), ", ".join(VALID_SCOPES)))
    CTX["scope"] = scope


GROUPS = {
    "check": CHECK_COMMANDS,
    "schema": SCHEMA_COMMANDS,
    "blueprint": COMMANDS,
    "allocation": ALLOC_COMMANDS,
    "unit": UNIT_COMMANDS,
    "ledger": LEDGER_COMMANDS,
    "module": MODULE_COMMANDS,
    "tag": TAG_COMMANDS,
}
UNKNOWN_COMMAND_GROUPS = ("module", "tag")


def extract_revision(argv):
    """Remove --revision flags from argv; return (raw_value_or_None, present, rest)."""
    raw = None
    present_flag = False
    rest = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--revision":
            present_flag = True
            if i + 1 >= len(argv) or argv[i + 1].startswith("--"):
                raw = None
                i += 1
            else:
                raw = argv[i + 1]
                i += 2
            continue
        if a.startswith("--revision="):
            present_flag = True
            raw = a[len("--revision="):]
            i += 1
            continue
        rest.append(a)
        i += 1
    return raw, present_flag, rest


def parse_argv(argv, require_data_dir=True):
    data_dir = None
    rest = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if data_dir is None and a == "--data-dir":
            if i + 1 >= len(argv):
                raise ForgeError("validation_error", "--data-dir requires a value")
            data_dir = argv[i + 1]
            i += 2
            continue
        if data_dir is None and a.startswith("--data-dir="):
            data_dir = a[len("--data-dir="):]
            i += 1
            continue
        rest.append(a)
        i += 1
    if not data_dir and require_data_dir:
        raise ForgeError("validation_error", "--data-dir is required")
    return data_dir, rest


def main(argv):
    global REVISION
    REVISION = MIN_REVISION
    CTX.update({"config": {}, "rules_file": None, "role": None, "scope": "project"})
    gflags, argv = extract_globals(argv)
    raw_rev, has_rev, argv = extract_revision(argv)
    try:
        pre_dir, pre = parse_argv(argv, require_data_dir=False)
    except ForgeError:
        pre_dir, pre = None, []
    try:
        startup_config(gflags, pre_dir)
    except ForgeError as err:
        emit({"error": err.error, "detail": err.detail})
        return 1
    is_version = bool(pre) and pre[0] == "version"
    try:
        if has_rev:
            REVISION = parse_revision(raw_rev)
    except ForgeError as err:
        out = {"error": err.error, "detail": err.detail}
        if not is_version:
            out["revision"] = fmt_rev(MIN_REVISION)
        emit(out)
        return 1
    if is_version:
        try:
            apply_caller_flags(gflags)
        except ForgeError as err:
            emit({"error": err.error, "detail": err.detail})
            return 1
        if len(pre) > 1:
            emit({"error": "validation_error", "detail": "version takes no arguments"})
            return 1
        emit({"max_revision": fmt_rev(MAX_REVISION), "min_revision": fmt_rev(MIN_REVISION)})
        return 0
    try:
        apply_caller_flags(gflags)
        data_dir, rest = parse_argv(argv)
        if not rest or rest[0] not in GROUPS:
            raise ForgeError(
                "validation_error",
                "usage: forge.py --data-dir <path> {version|check|schema|blueprint|allocation|unit|ledger|module|tag} <command> [--revision <rev>]",
            )
        cmds = GROUPS[rest[0]]
        if len(rest) < 2 or rest[1] not in cmds:
            raise ForgeError(
                "unknown_command" if rest[0] in UNKNOWN_COMMAND_GROUPS else "validation_error",
                "unknown %s command; expected one of: %s" % (rest[0], ", ".join(cmds)),
            )
        result = cmds[rest[1]](data_dir, rest[2:])
    except ForgeError as err:
        emit({"error": err.error, "detail": err.detail, "revision": fmt_rev(REVISION)})
        return 1
    code = 1 if isinstance(result, Exit1Result) else 0
    result = dict(result)
    result["revision"] = fmt_rev(REVISION)
    emit(result)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
