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
REQ_SET_KEYS = ("resource_type", "resource_count", "capabilities")


class ForgeError(Exception):
    def __init__(self, category, detail):
        super().__init__(detail)
        self.category = category
        self.detail = detail


def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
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
    if isinstance(data, dict):
        data = data.get(key, [])
    return data


def save(data_dir, records, store_file=STORE_FILE, key="blueprints"):
    os.makedirs(data_dir, exist_ok=True)
    path = os.path.join(data_dir, store_file)
    fd, tmp = tempfile.mkstemp(dir=data_dir, prefix=".%s." % key, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({key: records}, fh, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


# ---------------------------------------------------------------- validation

def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def validate_create(payload):
    errors = []
    if not isinstance(payload, dict):
        raise ForgeError("validation_error", "input must be a JSON object")

    if "name" not in payload:
        errors.append("name is required")
    elif not isinstance(payload["name"], str):
        errors.append("name must be a string")
    elif payload["name"] == "":
        errors.append("name must be a non-empty string")

    if "requirement_sets" not in payload:
        errors.append("requirement_sets is required")
    elif not isinstance(payload["requirement_sets"], list):
        errors.append("requirement_sets must be an array")
    elif len(payload["requirement_sets"]) == 0:
        errors.append("requirement_sets must be a non-empty array")
    else:
        for i, rs in enumerate(payload["requirement_sets"]):
            p = "requirement_sets[%d]" % i
            if not isinstance(rs, dict):
                errors.append("%s must be an object" % p)
                continue
            for key in rs:
                if key not in REQ_SET_KEYS:
                    errors.append("%s.%s is an unsupported key" % (p, key))
            if "resource_type" not in rs:
                errors.append("%s.resource_type is required" % p)
            elif not isinstance(rs["resource_type"], str):
                errors.append("%s.resource_type must be a string" % p)
            if "resource_count" not in rs:
                errors.append("%s.resource_count is required" % p)
            elif not _is_int(rs["resource_count"]):
                errors.append("%s.resource_count must be a positive integer" % p)
            elif rs["resource_count"] < 1:
                errors.append("%s.resource_count must be a positive integer (>= 1)" % p)
            if "capabilities" in rs:
                caps = rs["capabilities"]
                if not isinstance(caps, list):
                    errors.append("%s.capabilities must be an array of strings" % p)
                else:
                    for j, c in enumerate(caps):
                        if not isinstance(c, str):
                            errors.append(
                                "%s.capabilities[%d] must be a string" % (p, j))
    if errors:
        raise ForgeError("validation_error", "; ".join(errors))


# ---------------------------------------------------------------- commands

def cmd_create(data_dir, args):
    if args:
        raise ForgeError("validation_error",
                         "unexpected arguments: %s" % " ".join(args))
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise ForgeError("validation_error", "invalid JSON input: %s" % exc)
    validate_create(payload)

    blueprints = load(data_dir)
    name = payload["name"]
    for bp in blueprints:
        if bp["name"] == name:
            raise ForgeError("conflict",
                             "blueprint with name '%s' already exists" % name)
    existing = {bp["uuid"] for bp in blueprints}
    new_id = str(uuidlib.uuid4())
    while new_id in existing:
        new_id = str(uuidlib.uuid4())
    req_sets = []
    for rs in payload["requirement_sets"]:
        out = {}
        for key in REQ_SET_KEYS:
            if key in rs:
                out[key] = list(rs[key]) if key == "capabilities" else rs[key]
        req_sets.append(out)
    bp = {
        "uuid": new_id,
        "name": name,
        "requirement_sets": req_sets,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    blueprints.append(bp)
    save(data_dir, blueprints)
    return bp


def sort_key(bp):
    return (bp["created_at"], bp["name"], bp["uuid"])


def cmd_list(data_dir, args):
    if args:
        raise ForgeError("validation_error",
                         "unexpected arguments: %s" % " ".join(args))
    return sorted(load(data_dir), key=sort_key)


def cmd_get(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", "get requires exactly one <uuid>")
    ident = args[0]
    by_uuid = bool(UUID_RE.match(ident))
    if not by_uuid and REVISION < (1, 2):
        raise ForgeError("revision_too_low",
                         "blueprint get-by-name requires revision 1.2 or higher")
    for bp in load(data_dir):
        if (bp["uuid"] if by_uuid else bp["name"]) == ident:
            return bp
    raise ForgeError("not_found", "blueprint '%s' not found" % ident)


def cmd_delete(data_dir, args):
    names_csv = None
    positional = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--names":
            if i + 1 >= len(args):
                raise ForgeError("validation_error", "--names requires a value")
            names_csv = args[i + 1]
            i += 2
            continue
        if a.startswith("--names="):
            names_csv = a[len("--names="):]
            i += 1
            continue
        positional.append(a)
        i += 1

    if names_csv is not None:
        if positional:
            raise ForgeError("validation_error",
                             "cannot combine <uuid> with --names")
        names = names_csv.split(",")
        blueprints = load(data_dir)
        by_name = {bp["name"]: bp for bp in blueprints}
        unresolved = []
        for n in names:
            if n not in by_name and n not in unresolved:
                unresolved.append(n)
        if unresolved:
            raise ForgeError(
                "not_found",
                "blueprint names not found: %s"
                % json.dumps(unresolved, ensure_ascii=False))
        targets = set(names)
        remaining = [bp for bp in blueprints if bp["name"] not in targets]
        count = len(blueprints) - len(remaining)
        save(data_dir, remaining)
        return {"deleted": count}

    if len(positional) != 1:
        raise ForgeError("validation_error",
                         "delete requires exactly one <uuid> or --names")
    ident = positional[0]
    blueprints = load(data_dir)
    remaining = [bp for bp in blueprints if bp["uuid"] != ident]
    if len(remaining) == len(blueprints):
        raise ForgeError("not_found", "blueprint '%s' not found" % ident)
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
ALLOC_KEY = "allocations"
MULTIPLY_CAPABILITY = "category=TYPE_A"


def load_allocs(data_dir):
    return load(data_dir, ALLOC_FILE, ALLOC_KEY)


def save_allocs(data_dir, allocs):
    save(data_dir, allocs, ALLOC_FILE, ALLOC_KEY)


def cmd_alloc_create(data_dir, args):
    if args:
        raise ForgeError("validation_error",
                         "unexpected arguments: %s" % " ".join(args))
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise ForgeError("validation_error", "invalid JSON input: %s" % exc)
    if not isinstance(payload, dict):
        raise ForgeError("validation_error", "input must be a JSON object")
    if "blueprint_name" not in payload:
        raise ForgeError("validation_error", "blueprint_name is required")
    name = payload["blueprint_name"]
    if not isinstance(name, str):
        raise ForgeError("validation_error", "blueprint_name must be a string")
    if name == "":
        raise ForgeError("validation_error",
                         "blueprint_name must be a non-empty string")

    bp = None
    for b in load(data_dir):
        if b["name"] == name:
            bp = b
            break
    if bp is None:
        raise ForgeError("not_found", "blueprint '%s' not found" % name)

    allocs = load_allocs(data_dir)
    existing = {a["uuid"] for a in allocs}
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    created = []
    for idx, rs in enumerate(bp.get("requirement_sets", [])):
        caps = rs.get("capabilities") or []
        count = 2 if MULTIPLY_CAPABILITY in caps else 1
        for _ in range(count):
            new_id = str(uuidlib.uuid4())
            while new_id in existing:
                new_id = str(uuidlib.uuid4())
            existing.add(new_id)
            created.append({
                "uuid": new_id,
                "blueprint_name": name,
                "requirement_set_index": idx,
                "binding_status": "unbound",
                "assignment_id": None,
                "created_at": now,
            })
    allocs.extend(created)
    save_allocs(data_dir, allocs)
    return [_alloc_out(a) for a in created]


def _opt(args, name, i):
    a = args[i]
    if a == name:
        if i + 1 >= len(args):
            raise ForgeError("validation_error", "%s requires a value" % name)
        return args[i + 1], i + 2
    if a.startswith(name + "="):
        return a[len(name) + 1:], i + 1
    return None, i


def _alloc_out(a):
    out = dict(a)
    if REVISION >= (1, 1):
        out["tenant_id"] = a.get("tenant_id")
    else:
        out.pop("tenant_id", None)
    return out


def cmd_alloc_list(data_dir, args):
    assignment = None
    status = None
    i = 0
    while i < len(args):
        val, ni = _opt(args, "--assignment", i)
        if ni != i:
            assignment = val
            i = ni
            continue
        val, ni = _opt(args, "--status", i)
        if ni != i:
            status = val
            i = ni
            continue
        raise ForgeError("validation_error", "unexpected argument: %s" % args[i])
    result = []
    for a in load_allocs(data_dir):
        if assignment is not None and a.get("assignment_id") != assignment:
            continue
        if status is not None and a.get("binding_status") != status:
            continue
        result.append(_alloc_out(a))
    return sorted(result, key=lambda a: (a["created_at"], a["uuid"]))


def cmd_alloc_get(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", "get requires exactly one <uuid>")
    ident = args[0]
    for a in load_allocs(data_dir):
        if a["uuid"] == ident:
            return _alloc_out(a)
    raise ForgeError("not_found", "allocation '%s' not found" % ident)


def cmd_alloc_bind(data_dir, args):
    if args:
        raise ForgeError("validation_error",
                         "unexpected arguments: %s" % " ".join(args))
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise ForgeError("validation_error", "invalid JSON input: %s" % exc)
    if not isinstance(payload, dict):
        raise ForgeError("validation_error", "input must be a JSON object")
    has_tenant = "tenant_id" in payload
    if has_tenant and REVISION < (1, 1):
        raise ForgeError("revision_too_low",
                         "tenant_id in allocation bind requires revision 1.1 "
                         "or higher")
    tenant_id = payload.get("tenant_id")
    errors = []
    if has_tenant and tenant_id is not None and not isinstance(tenant_id, str):
        errors.append("tenant_id must be a string")
    assignment_id = payload.get("assignment_id")
    if "assignment_id" not in payload or assignment_id is None:
        errors.append("assignment_id is required")
    elif not isinstance(assignment_id, str):
        errors.append("assignment_id must be a string")
    elif assignment_id == "":
        errors.append("assignment_id must be a non-empty string")
    ops = payload.get("allocations")
    if "allocations" not in payload or ops is None:
        errors.append("allocations is required")
    elif not isinstance(ops, dict):
        errors.append("allocations must be an object")
    elif len(ops) == 0:
        errors.append("allocations must contain at least one entry")
    if errors:
        raise ForgeError("validation_error", "; ".join(errors))

    bad = [k for k, v in ops.items() if v not in ("add", "remove")]
    if bad:
        raise ForgeError(
            "invalid_operation",
            "invalid operation for allocations: %s (must be 'add' or 'remove')"
            % json.dumps(bad, ensure_ascii=False))

    allocs = load_allocs(data_dir)
    by_id = {a["uuid"]: a for a in allocs}
    missing = [k for k in ops if k not in by_id]
    if missing:
        raise ForgeError(
            "not_found",
            "allocations not found: %s" % json.dumps(missing, ensure_ascii=False))

    if any(v == "add" for v in ops.values()):
        for a in allocs:
            if (a.get("assignment_id") == assignment_id
                    and a.get("binding_status") == "bound"):
                raise ForgeError(
                    "duplicate_assignment",
                    "assignment '%s' already has bound allocations"
                    % assignment_id)

    for k, v in ops.items():
        a = by_id[k]
        if v == "add":
            a["binding_status"] = "bound"
            a["assignment_id"] = assignment_id
        else:
            a["binding_status"] = "unbound"
            a["assignment_id"] = None
        if has_tenant:
            a["tenant_id"] = tenant_id
    save_allocs(data_dir, allocs)
    return {"status": "accepted"}


def cmd_alloc_delete(data_dir, args):
    assignment = None
    ids_csv = None
    i = 0
    while i < len(args):
        val, ni = _opt(args, "--assignment", i)
        if ni != i:
            if assignment is not None:
                raise ForgeError("validation_error",
                                 "--assignment given more than once")
            assignment = val
            i = ni
            continue
        val, ni = _opt(args, "--ids", i)
        if ni != i:
            if ids_csv is not None:
                raise ForgeError("validation_error",
                                 "--ids given more than once")
            ids_csv = val
            i = ni
            continue
        raise ForgeError("validation_error", "unexpected argument: %s" % args[i])
    if (assignment is None) == (ids_csv is None):
        raise ForgeError("validation_error",
                         "exactly one of --assignment or --ids is required")

    allocs = load_allocs(data_dir)
    if assignment is not None:
        remaining = [a for a in allocs if a.get("assignment_id") != assignment]
    else:
        ids = ids_csv.split(",")
        existing = {a["uuid"] for a in allocs}
        unresolved = []
        for x in ids:
            if x not in existing and x not in unresolved:
                unresolved.append(x)
        if unresolved:
            raise ForgeError(
                "not_found",
                "allocations not found: %s"
                % json.dumps(unresolved, ensure_ascii=False))
        targets = set(ids)
        remaining = [a for a in allocs if a["uuid"] not in targets]
    count = len(allocs) - len(remaining)
    if count:
        save_allocs(data_dir, remaining)
    return {"deleted": count}


ALLOC_COMMANDS = {
    "create": cmd_alloc_create,
    "list": cmd_alloc_list,
    "get": cmd_alloc_get,
    "bind": cmd_alloc_bind,
    "delete": cmd_alloc_delete,
}

# ---------------------------------------------------------------- units

UNIT_FILE = "units.json"
UNIT_KEY = "units"
UNIT_SYSTEM_FIELDS = ("uuid", "status", "module_uuids", "created_at",
                      "reserved_capacity")


def load_units(data_dir):
    return load(data_dir, UNIT_FILE, UNIT_KEY)


def save_units(data_dir, units):
    save(data_dir, units, UNIT_FILE, UNIT_KEY)


def _read_json_object():
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise ForgeError("validation_error", "invalid JSON input: %s" % exc)
    if not isinstance(payload, dict):
        raise ForgeError("validation_error", "input must be a JSON object")
    return payload


def cmd_unit_create(data_dir, args):
    if args:
        raise ForgeError("validation_error",
                         "unexpected arguments: %s" % " ".join(args))
    payload = _read_json_object()
    errors = []
    for f in ("category", "manufacturer", "host"):
        if f not in payload or payload[f] is None:
            errors.append("%s is required" % f)
        elif not isinstance(payload[f], str):
            errors.append("%s must be a string" % f)
        elif payload[f] == "":
            errors.append("%s must be a non-empty string" % f)
    if "capacity" not in payload or payload["capacity"] is None:
        errors.append("capacity is required")
    elif not _is_int(payload["capacity"]):
        errors.append("capacity must be a non-negative integer")
    elif payload["capacity"] < 0:
        errors.append("capacity must be a non-negative integer (>= 0)")
    parent = payload.get("parent_uuid")
    if parent is not None:
        if not isinstance(parent, str):
            errors.append("parent_uuid must be a string")
        elif parent == "":
            errors.append("parent_uuid must be a non-empty string")
    caps = payload.get("capabilities", [])
    if "capabilities" in payload:
        if not isinstance(caps, list):
            errors.append("capabilities must be an array of strings")
        else:
            for j, c in enumerate(caps):
                if not isinstance(c, str):
                    errors.append("capabilities[%d] must be a string" % j)
    for f in UNIT_SYSTEM_FIELDS:
        if f in payload:
            errors.append("%s is system-assigned and must not be provided" % f)
    if errors:
        raise ForgeError("validation_error", "; ".join(errors))

    units = load_units(data_dir)
    existing = {u["uuid"] for u in units}
    if parent is not None and parent not in existing:
        raise ForgeError("not_found", "parent unit '%s' not found" % parent)
    new_id = str(uuidlib.uuid4())
    while new_id in existing:
        new_id = str(uuidlib.uuid4())
    unit = {
        "uuid": new_id,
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
    return unit


def _unit_out(u):
    out = dict(u)
    out["module_uuids"] = sorted(out.get("module_uuids") or [])
    out["capabilities"] = sorted(set(out.get("capabilities") or []))
    if out.get("status") == "inactive":
        cap = out.get("capacity")
        out["reserved_capacity"] = cap if _is_int(cap) else 0
    else:
        out["reserved_capacity"] = 0
    return out


def _unit_transition(data_dir, args, verb, src, dst):
    if len(args) != 1:
        raise ForgeError("validation_error",
                         "%s requires exactly one <uuid>" % verb)
    ident = args[0]
    units = load_units(data_dir)
    for u in units:
        if u["uuid"] == ident:
            if u.get("status") != src:
                raise ForgeError(
                    "invalid_transition",
                    "cannot %s unit '%s' with status '%s'"
                    % (verb, ident, u.get("status")))
            u["status"] = dst
            u.setdefault("capabilities", [])
            cap = u.get("capacity")
            u["reserved_capacity"] = (
                cap if dst == "inactive" and _is_int(cap) else 0)
            save_units(data_dir, units)
            return _unit_out(u)
    raise ForgeError("not_found", "unit '%s' not found" % ident)


def cmd_unit_activate(data_dir, args):
    return _unit_transition(data_dir, args, "activate", "inactive", "active")


def cmd_unit_deactivate(data_dir, args):
    return _unit_transition(data_dir, args, "deactivate", "active", "inactive")


def cmd_ledger_capabilities(data_dir, args):
    if args:
        raise ForgeError("validation_error",
                         "unexpected arguments: %s" % " ".join(args))
    caps = set()
    for u in load_units(data_dir):
        if u.get("status") == "active":
            caps.update(c for c in (u.get("capabilities") or [])
                        if isinstance(c, str))
    return sorted(caps)


def _filter_match(unit, field, value):
    if field not in unit:
        return False
    v = unit[field]
    if v is None:
        return value == "null"
    if isinstance(v, (list, dict)):
        return False
    if isinstance(v, bool):
        return value == ("true" if v else "false")
    if isinstance(v, (int, float)):
        return str(v) == value
    if isinstance(v, str):
        return v == value
    return False


def cmd_unit_list(data_dir, args):
    filters = []
    i = 0
    while i < len(args):
        matched = False
        for flag, field in (("--category", "category"),
                            ("--manufacturer", "manufacturer"),
                            ("--host", "host")):
            val, ni = _opt(args, flag, i)
            if ni != i:
                filters.append((field, val))
                i = ni
                matched = True
                break
        if matched:
            continue
        val, ni = _opt(args, "--filter", i)
        if ni != i:
            if "=" not in val:
                raise ForgeError("validation_error",
                                 "invalid filter '%s': expected key=value" % val)
            k, v = val.split("=", 1)
            filters.append((k, v))
            i = ni
            continue
        raise ForgeError("validation_error", "unexpected argument: %s" % args[i])
    result = [_unit_out(u) for u in load_units(data_dir)
              if all(_filter_match(u, k, v) for k, v in filters)]
    return sorted(result, key=lambda u: (u["host"], u["category"],
                                         u["created_at"], u["uuid"]))


def cmd_unit_get(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", "get requires exactly one <uuid>")
    ident = args[0]
    for u in load_units(data_dir):
        if u["uuid"] == ident:
            return _unit_out(u)
    raise ForgeError("not_found", "unit '%s' not found" % ident)


UNIT_COMMANDS = {
    "create": cmd_unit_create,
    "list": cmd_unit_list,
    "get": cmd_unit_get,
    "activate": cmd_unit_activate,
    "deactivate": cmd_unit_deactivate,
}

LEDGER_COMMANDS = {
    "capabilities": cmd_ledger_capabilities,
}

# ---------------------------------------------------------------- modules

MODULE_FILE = "modules.json"
MODULE_KEY = "modules"
TAG_FILE = "tags.json"
TAG_KEY = "tags"
UUID_RE = re.compile(
    r"\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _new_uuid(existing):
    new_id = str(uuidlib.uuid4())
    while new_id in existing:
        new_id = str(uuidlib.uuid4())
    return new_id


def load_modules(data_dir):
    return load(data_dir, MODULE_FILE, MODULE_KEY)


def save_modules(data_dir, mods):
    save(data_dir, mods, MODULE_FILE, MODULE_KEY)


def load_tags(data_dir):
    return load(data_dir, TAG_FILE, TAG_KEY)


def save_tags(data_dir, tags):
    save(data_dir, tags, TAG_FILE, TAG_KEY)


def _require_str(payload, field, errors):
    if field not in payload or payload[field] is None:
        errors.append("%s is required" % field)
    elif not isinstance(payload[field], str):
        errors.append("%s must be a string" % field)
    elif payload[field] == "":
        errors.append("%s must be a non-empty string" % field)


def cmd_module_create(data_dir, args):
    if args:
        raise ForgeError("validation_error",
                         "unexpected arguments: %s" % " ".join(args))
    payload = _read_json_object()
    errors = []
    _require_str(payload, "unit_uuid", errors)
    _require_str(payload, "component_type", errors)
    if errors:
        raise ForgeError("validation_error", "; ".join(errors))
    image = payload.get("firmware_image")
    if image is not None and (not isinstance(image, str)
                              or not UUID_RE.match(image)):
        raise ForgeError("invalid_image",
                         "firmware_image must be a lowercase UUID")
    units = load_units(data_dir)
    unit = None
    for u in units:
        if u["uuid"] == payload["unit_uuid"]:
            unit = u
            break
    if unit is None:
        raise ForgeError("not_found",
                         "unit '%s' not found" % payload["unit_uuid"])
    mods = load_modules(data_dir)
    mod = {
        "uuid": _new_uuid({m["uuid"] for m in mods}),
        "unit_uuid": unit["uuid"],
        "component_type": payload["component_type"],
        "firmware_image": image,
        "created_at": _now(),
    }
    mods.append(mod)
    save_modules(data_dir, mods)
    unit["module_uuids"] = sorted(set(unit.get("module_uuids") or [])
                                  | {mod["uuid"]})
    save_units(data_dir, units)
    return mod


def cmd_module_list(data_dir, args):
    filters = []
    i = 0
    while i < len(args):
        val, ni = _opt(args, "--unit", i)
        if ni != i:
            filters.append(("unit_uuid", val))
            i = ni
            continue
        val, ni = _opt(args, "--filter", i)
        if ni != i:
            if "=" not in val:
                raise ForgeError("validation_error",
                                 "invalid filter '%s': expected key=value" % val)
            k, v = val.split("=", 1)
            filters.append((k, v))
            i = ni
            continue
        raise ForgeError("validation_error", "unexpected argument: %s" % args[i])
    result = [m for m in load_modules(data_dir)
              if all(_filter_match(m, k, v) for k, v in filters)]
    return sorted(result, key=lambda m: (m["unit_uuid"], m["created_at"],
                                         m["uuid"]))


def cmd_module_get(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", "get requires exactly one <uuid>")
    for m in load_modules(data_dir):
        if m["uuid"] == args[0]:
            return m
    raise ForgeError("not_found", "module '%s' not found" % args[0])


def cmd_module_flash(data_dir, args):
    image = None
    positional = []
    i = 0
    while i < len(args):
        val, ni = _opt(args, "--image", i)
        if ni != i:
            image = val
            i = ni
            continue
        positional.append(args[i])
        i += 1
    if image is None:
        raise ForgeError("validation_error", "--image is required")
    if not UUID_RE.match(image):
        raise ForgeError("invalid_image",
                         "image '%s' is not a lowercase UUID" % image)
    if len(positional) != 1:
        raise ForgeError("validation_error", "flash requires exactly one <uuid>")
    ident = positional[0]
    mods = load_modules(data_dir)
    target = None
    for m in mods:
        if m["uuid"] == ident:
            target = m
            break
    if target is None:
        raise ForgeError("not_found", "module '%s' not found" % ident)
    known = {m.get("firmware_image") for m in mods
             if m.get("firmware_image") is not None}
    if image not in known:
        raise ForgeError("flash_failed",
                         "image '%s' is not a known firmware image" % image)
    target["firmware_image"] = image
    save_modules(data_dir, mods)
    return target


MODULE_COMMANDS = {
    "create": cmd_module_create,
    "list": cmd_module_list,
    "get": cmd_module_get,
    "flash": cmd_module_flash,
}

# ---------------------------------------------------------------- tags


def cmd_tag_create(data_dir, args):
    if args:
        raise ForgeError("validation_error",
                         "unexpected arguments: %s" % " ".join(args))
    payload = _read_json_object()
    errors = []
    for f in ("module_uuid", "key", "value"):
        _require_str(payload, f, errors)
    if errors:
        raise ForgeError("validation_error", "; ".join(errors))
    if not any(m["uuid"] == payload["module_uuid"]
               for m in load_modules(data_dir)):
        raise ForgeError("not_found",
                         "module '%s' not found" % payload["module_uuid"])
    tags = load_tags(data_dir)
    for t in tags:
        if (t["module_uuid"] == payload["module_uuid"]
                and t["key"] == payload["key"]):
            raise ForgeError("conflict",
                             "tag '%s' already exists on module '%s'"
                             % (payload["key"], payload["module_uuid"]))
    tag = {
        "uuid": _new_uuid({t["uuid"] for t in tags}),
        "module_uuid": payload["module_uuid"],
        "key": payload["key"],
        "value": payload["value"],
        "created_at": _now(),
    }
    tags.append(tag)
    save_tags(data_dir, tags)
    return tag


def cmd_tag_list(data_dir, args):
    module = None
    key = None
    i = 0
    while i < len(args):
        val, ni = _opt(args, "--module", i)
        if ni != i:
            module = val
            i = ni
            continue
        val, ni = _opt(args, "--key", i)
        if ni != i:
            key = val
            i = ni
            continue
        raise ForgeError("validation_error", "unexpected argument: %s" % args[i])
    result = [t for t in load_tags(data_dir)
              if (module is None or t["module_uuid"] == module)
              and (key is None or t["key"] == key)]
    return sorted(result, key=lambda t: (t["module_uuid"], t["key"], t["uuid"]))


def cmd_tag_get(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", "get requires exactly one <uuid>")
    for t in load_tags(data_dir):
        if t["uuid"] == args[0]:
            return t
    raise ForgeError("not_found", "tag '%s' not found" % args[0])


def cmd_tag_delete(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error",
                         "delete requires exactly one <uuid>")
    tags = load_tags(data_dir)
    remaining = [t for t in tags if t["uuid"] != args[0]]
    if len(remaining) == len(tags):
        raise ForgeError("not_found", "tag '%s' not found" % args[0])
    save_tags(data_dir, remaining)
    return {"deleted": len(tags) - len(remaining)}


TAG_COMMANDS = {
    "create": cmd_tag_create,
    "list": cmd_tag_list,
    "get": cmd_tag_get,
    "delete": cmd_tag_delete,
}

# ---------------------------------------------------------------- config / access

CONTEXT = {"config": {}, "config_dir": None, "rules_file": None,
           "role": None, "scope": "project"}
SCOPES = ("project", "system")
PROTECTED_OPS = {("blueprint", "create"): "blueprint:create",
                 ("blueprint", "delete"): "blueprint:delete"}


def _mini_yaml(text):
    """Very small YAML subset parser used when PyYAML is unavailable."""
    def scalar(s):
        s = s.strip()
        if s == "" or s in ("~", "null", "Null", "NULL"):
            return None
        if (s[0] == s[-1]) and s[0] in "'\"" and len(s) >= 2:
            return s[1:-1]
        if s.startswith("[") or s.startswith("{"):
            try:
                return json.loads(s)
            except ValueError:
                raise ValueError("unsupported flow syntax")
        if s in ("true", "True", "TRUE"):
            return True
        if s in ("false", "False", "FALSE"):
            return False
        if re.match(r"\A[-+]?[0-9]+\Z", s):
            return int(s)
        return s

    lines = []
    for ln in text.splitlines():
        stripped = re.sub(r"(^|\s)#.*$", "", ln).rstrip()
        if stripped.strip() and stripped.strip() != "---":
            lines.append(stripped)
    if not lines:
        return None
    result = {}
    cur_key = None
    for ln in lines:
        if ln.lstrip().startswith("- ") or ln.strip() == "-":
            if cur_key is None:
                raise ValueError("unexpected list item")
            if not isinstance(result[cur_key], list):
                if result[cur_key] is not None:
                    raise ValueError("unexpected list item")
                result[cur_key] = []
            result[cur_key].append(scalar(ln.lstrip()[1:]))
            continue
        if ln[0].isspace() or ":" not in ln:
            raise ValueError("unsupported YAML")
        k, v = ln.split(":", 1)
        cur_key = scalar(k)
        result[cur_key] = scalar(v)
    return result


def parse_yaml(text):
    try:
        import yaml
    except ImportError:
        return _mini_yaml(text)
    return yaml.safe_load(text)


def _load_yaml_file(path, what):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        raise ForgeError("configuration_error",
                         "cannot read %s '%s': %s" % (what, path, exc))
    try:
        return parse_yaml(text)
    except Exception as exc:  # noqa: BLE001
        raise ForgeError("configuration_error",
                         "invalid YAML in %s '%s': %s" % (what, path, exc))


def extract_flags(argv, names):
    """Remove `--name value` / `--name=value` options; return (dict, rest)."""
    found = {}
    rest = []
    i = 0
    while i < len(argv):
        a = argv[i]
        matched = False
        for n in names:
            flag = "--" + n
            if a == flag:
                if i + 1 >= len(argv):
                    raise ForgeError("validation_error",
                                     "%s requires a value" % flag)
                found[n] = argv[i + 1]
                i += 2
                matched = True
                break
            if a.startswith(flag + "="):
                found[n] = a[len(flag) + 1:]
                i += 1
                matched = True
                break
        if not matched:
            rest.append(a)
            i += 1
    return found, rest


def _peek_data_dir(argv):
    for j, a in enumerate(argv):
        if a == "--data-dir" and j + 1 < len(argv):
            return argv[j + 1]
        if a.startswith("--data-dir="):
            return a[len("--data-dir="):]
    return None


def setup_context(flags, argv):
    """Load config, validate rules_file / enabled_plugins (pre-revision)."""
    CONTEXT.update({"config": {}, "config_dir": None, "rules_file": None,
                    "role": flags.get("role"),
                    "scope": flags.get("scope")})
    config = {}
    if "config" in flags:
        path = flags["config"]
        if not path:
            raise ForgeError("configuration_error", "--config requires a path")
        if not os.path.isfile(path):
            raise ForgeError("configuration_error",
                             "configuration file '%s' not found" % path)
        config = _load_yaml_file(path, "configuration file")
        if config is None:
            config = {}
        if not isinstance(config, dict):
            raise ForgeError("configuration_error",
                             "configuration file must contain a mapping")
        CONTEXT["config_dir"] = os.path.dirname(os.path.abspath(path))
    CONTEXT["config"] = config

    rules_file = None
    if "rules_file" in config:
        rf = config["rules_file"]
        if not isinstance(rf, str) or rf.strip() == "":
            raise ForgeError("configuration_error",
                             "rules_file must be a non-empty string path")
        rules_file = rf
        if (not os.path.isabs(rf) and not os.path.exists(rf)
                and CONTEXT["config_dir"]):
            alt = os.path.join(CONTEXT["config_dir"], rf)
            if os.path.exists(alt):
                rules_file = alt
    if "rules-file" in flags:
        rules_file = flags["rules-file"]
        if rules_file == "":
            raise ForgeError("configuration_error",
                             "--rules-file requires a non-empty path")
    CONTEXT["rules_file"] = rules_file

    if "enabled_plugins" in config:
        plugins = config["enabled_plugins"]
        if not isinstance(plugins, list) or not all(
                isinstance(p, str) for p in plugins):
            raise ForgeError("configuration_error",
                             "enabled_plugins must be a list of strings")
        data_dir = _peek_data_dir(argv)
        for p in plugins:
            ok = (data_dir and p and "/" not in p and p not in (".", "..")
                  and os.path.isdir(os.path.join(data_dir, "plugins", p)))
            if not ok:
                raise ForgeError("configuration_error",
                                 "plugin '%s' is not registered" % p)


def check_access(op):
    if CONTEXT["scope"] == "system":
        raise ForgeError("forbidden",
                         "system scope is not supported for %s" % op)
    path = CONTEXT["rules_file"]
    if path is None:
        return
    if not os.path.isfile(path):
        raise ForgeError("configuration_error",
                         "rules file '%s' not found" % path)
    rules = _load_yaml_file(path, "rules file")
    if rules is None:
        rules = {}
    if not isinstance(rules, dict):
        raise ForgeError("configuration_error",
                         "rules file must contain a mapping")
    if op not in rules:
        return
    required = rules[op]
    role = CONTEXT["role"]
    if role is None:
        raise ForgeError("forbidden", "%s requires a role" % op)
    if not isinstance(required, str) or role != required:
        raise ForgeError("forbidden",
                         "role '%s' is not permitted to perform %s"
                         % (role, op))


# ---------------------------------------------------------------- readiness

def _check_rules_file_format():
    path = CONTEXT["rules_file"]
    name = "rules_file_format"
    if path is None:
        return {"name": name, "result": "pass",
                "detail": "no rules file configured"}
    if not os.path.isfile(path):
        return {"name": name, "result": "fail",
                "detail": "rules file '%s' does not exist" % path}
    ext = os.path.splitext(path)[1].lower()
    if ext == ".json":
        return {"name": name, "result": "fail",
                "detail": "rules file '%s' is JSON; YAML is required" % path}
    if ext in (".yaml", ".yml"):
        return {"name": name, "result": "pass",
                "detail": "rules file '%s' is YAML" % path}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            content = fh.read()
    except OSError as exc:
        return {"name": name, "result": "fail",
                "detail": "cannot read rules file '%s': %s" % (path, exc)}
    if content.lstrip().startswith("{"):
        return {"name": name, "result": "fail",
                "detail": "rules file '%s' appears to be JSON; YAML is "
                          "required" % path}
    return {"name": name, "result": "fail",
            "detail": "rules file '%s' has an unrecognized format" % path}


def cmd_check_readiness(data_dir, args):
    if args:
        raise ForgeError("validation_error",
                         "unexpected arguments: %s" % " ".join(args))
    checks = [_check_rules_file_format()]
    status = "pass" if all(c["result"] == "pass" for c in checks) else "fail"
    return {"status": status, "checks": checks}


CHECK_COMMANDS = {"readiness": cmd_check_readiness}

# ---------------------------------------------------------------- schema

SCHEMA_FILE = "schema.json"
SCHEMA_HEAD = 1


def _schema_path(data_dir):
    return os.path.join(data_dir, SCHEMA_FILE)


def _read_schema_version(data_dir):
    path = _schema_path(data_dir)
    if not os.path.exists(path):
        raise ForgeError("not_found", "schema has not been initialized")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return int(str(data.get("version", "0")))
    except (ValueError, OSError, AttributeError):
        return 0


def _write_schema(data_dir, version):
    os.makedirs(data_dir, exist_ok=True)
    path = _schema_path(data_dir)
    fd, tmp = tempfile.mkstemp(dir=data_dir, prefix=".schema.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"version": str(version)}, fh)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _no_args(args):
    if args:
        raise ForgeError("validation_error",
                         "unexpected arguments: %s" % " ".join(args))


def cmd_schema_init(data_dir, args):
    _no_args(args)
    if os.path.exists(_schema_path(data_dir)):
        raise ForgeError("conflict", "schema already exists")
    _write_schema(data_dir, SCHEMA_HEAD)
    return {"status": "created"}


def cmd_schema_version(data_dir, args):
    _no_args(args)
    return {"version": str(_read_schema_version(data_dir))}


def cmd_schema_upgrade(data_dir, args):
    _no_args(args)
    v = _read_schema_version(data_dir)
    if v >= SCHEMA_HEAD:
        return {"status": "up_to_date", "version": str(v)}
    _write_schema(data_dir, SCHEMA_HEAD)
    return {"status": "upgraded", "version": str(SCHEMA_HEAD)}


SCHEMA_COMMANDS = {
    "init": cmd_schema_init,
    "version": cmd_schema_version,
    "upgrade": cmd_schema_upgrade,
}

RESOURCES = {
    "check": CHECK_COMMANDS,
    "schema": SCHEMA_COMMANDS,
    "blueprint": COMMANDS,
    "allocation": ALLOC_COMMANDS,
    "unit": UNIT_COMMANDS,
    "ledger": LEDGER_COMMANDS,
    "module": MODULE_COMMANDS,
    "tag": TAG_COMMANDS,
}
UNKNOWN_COMMAND_RESOURCES = ("module", "tag")


def parse_global(argv):
    data_dir = None
    rest = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if data_dir is None and not rest and a == "--data-dir":
            if i + 1 >= len(argv):
                raise ForgeError("validation_error", "--data-dir requires a value")
            data_dir = argv[i + 1]
            i += 2
            continue
        if data_dir is None and not rest and a.startswith("--data-dir="):
            data_dir = a[len("--data-dir="):]
            i += 1
            continue
        rest.append(a)
        i += 1
    if data_dir is None:
        # allow --data-dir after the subcommand as well
        for j, a in enumerate(rest):
            if a == "--data-dir" and j + 1 < len(rest):
                data_dir = rest[j + 1]
                rest = rest[:j] + rest[j + 2:]
                break
            if a.startswith("--data-dir="):
                data_dir = a[len("--data-dir="):]
                rest = rest[:j] + rest[j + 1:]
                break
    if not data_dir:
        raise ForgeError("validation_error", "--data-dir is required")
    return data_dir, rest


MIN_REVISION = (1, 0)
MAX_REVISION = (1, 2)
REVISION = MIN_REVISION
REVISION_RE = re.compile(r"\A([0-9]+)\.([0-9]+)\Z")
COLLECTION_KEYS = {
    ("blueprint", "list"): "blueprints",
    ("allocation", "list"): "allocations",
    ("allocation", "create"): "allocations",
    ("unit", "list"): "units",
    ("module", "list"): "modules",
    ("tag", "list"): "tags",
    ("ledger", "capabilities"): "capabilities",
}


def _fmt_rev(rev):
    return "%d.%d" % rev


def extract_revision(argv):
    """Remove --revision options from argv; return (raw_value or None, rest)."""
    raw = None
    rest = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--revision":
            if i + 1 >= len(argv) or argv[i + 1].startswith("--"):
                raise ForgeError("parse_error", "--revision requires a value")
            raw = argv[i + 1]
            i += 2
            continue
        if a.startswith("--revision="):
            raw = a[len("--revision="):]
            i += 1
            continue
        rest.append(a)
        i += 1
    return raw, rest


def negotiate_revision(raw):
    if raw is None:
        return MIN_REVISION
    if raw == "latest":
        return MAX_REVISION
    m = REVISION_RE.match(raw)
    if not m:
        raise ForgeError("parse_error",
                         "invalid revision '%s': expected <major>.<minor>" % raw)
    rev = (int(m.group(1)), int(m.group(2)))
    if not (MIN_REVISION <= rev <= MAX_REVISION):
        raise ForgeError("unsupported_revision",
                         "revision %s is not supported (supported: %s to %s)"
                         % (_fmt_rev(rev), _fmt_rev(MIN_REVISION),
                            _fmt_rev(MAX_REVISION)))
    return rev


def main(argv):
    global REVISION
    REVISION = MIN_REVISION
    try:
        flags, argv = extract_flags(
            argv, ("config", "rules-file", "role", "scope"))
        setup_context(flags, argv)
    except ForgeError as exc:
        emit({"error": exc.category, "detail": exc.detail})
        return 1
    try:
        raw, argv = extract_revision(argv)
        REVISION = negotiate_revision(raw)
    except ForgeError as exc:
        emit({"error": exc.category, "detail": exc.detail,
              "revision": _fmt_rev(MIN_REVISION)})
        return 1
    try:
        return _main(argv)
    except ForgeError as exc:
        emit({"error": exc.category, "detail": exc.detail,
              "revision": _fmt_rev(REVISION)})
        return 1


def _main(argv):
    positional = [a for j, a in enumerate(argv)
                  if not a.startswith("--data-dir")
                  and not (j > 0 and argv[j - 1] == "--data-dir")]
    rev = _fmt_rev(REVISION)
    scope = CONTEXT["scope"]
    if scope is None:
        CONTEXT["scope"] = "project"
    elif scope not in SCOPES:
        emit({"error": "validation_error",
              "detail": "invalid scope '%s': expected one of %s"
                        % (scope, ", ".join(SCOPES)),
              "revision": rev})
        return 1
    if positional and positional[0] == "version":
        emit({"max_revision": _fmt_rev(MAX_REVISION),
              "min_revision": _fmt_rev(MIN_REVISION)})
        return 0
    exit_code = 0
    try:
        if positional[:2] == ["check", "readiness"] and \
                _peek_data_dir(argv) is None:
            argv = ["--data-dir", "."] + argv
        if any(argv[j] == "tag" and argv[j + 1] == "update"
               and (j == 0 or argv[j - 1] != "--data-dir")
               for j in range(len(argv) - 1)):
            raise ForgeError("unknown_command", "unknown command: tag update")
        data_dir, rest = parse_global(argv)
        if not rest or rest[0] not in RESOURCES:
            raise ForgeError("validation_error",
                             "expected resource: %s" % ", ".join(RESOURCES))
        cmds = RESOURCES[rest[0]]
        if (len(rest) >= 2 and rest[1] not in cmds
                and rest[0] in UNKNOWN_COMMAND_RESOURCES):
            raise ForgeError("unknown_command",
                             "unknown command: %s %s" % (rest[0], rest[1]))
        if len(rest) < 2 or rest[1] not in cmds:
            raise ForgeError("validation_error",
                             "expected command: %s" % ", ".join(cmds))
        op = PROTECTED_OPS.get((rest[0], rest[1]))
        if op is not None:
            check_access(op)
        result = cmds[rest[1]](data_dir, rest[2:])
        if (rest[0], rest[1]) == ("check", "readiness") and \
                result.get("status") != "pass":
            exit_code = 1
    except ForgeError as exc:
        emit({"error": exc.category, "detail": exc.detail, "revision": rev})
        return 1
    key = COLLECTION_KEYS.get((rest[0], rest[1]))
    if key is not None:
        result = {"revision": rev, key: result}
    elif isinstance(result, dict):
        result = dict(result)
        result["revision"] = rev
    else:
        result = {"revision": rev, "result": result}
    emit(result)
    return exit_code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
