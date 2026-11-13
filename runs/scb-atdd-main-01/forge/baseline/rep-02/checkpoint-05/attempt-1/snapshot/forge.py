#!/usr/bin/env python3
"""Forge: blueprint management CLI."""

import json
import os
import sys
import tempfile
import uuid as uuidlib
from datetime import datetime, timezone

STORE_FILE = "blueprints.json"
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
    return [present(bp) for bp in sorted(load(data_dir), key=sort_key)]


def cmd_get(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", "usage: blueprint get <uuid>")
    ident = args[0]
    for bp in load(data_dir):
        if bp["uuid"] == ident:
            return present(bp)
    raise ForgeError("not_found", "blueprint %s not found" % ident)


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
    return {k: a.get(k) for k in ALLOC_FIELDS}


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
    return [present_alloc(a) for a in created]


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
    return [present_alloc(a) for a in result]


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

    # 1. validation
    errors = []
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
    return result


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
    return sorted(caps)


LEDGER_COMMANDS = {
    "capabilities": ledger_capabilities,
}

GROUPS = {
    "blueprint": COMMANDS,
    "allocation": ALLOC_COMMANDS,
    "unit": UNIT_COMMANDS,
    "ledger": LEDGER_COMMANDS,
}


def parse_argv(argv):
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
    if not data_dir:
        raise ForgeError("validation_error", "--data-dir is required")
    return data_dir, rest


def main(argv):
    try:
        data_dir, rest = parse_argv(argv)
        if not rest or rest[0] not in GROUPS:
            raise ForgeError(
                "validation_error",
                "usage: forge.py --data-dir <path> {blueprint|allocation|unit|ledger} <command>",
            )
        cmds = GROUPS[rest[0]]
        if len(rest) < 2 or rest[1] not in cmds:
            raise ForgeError(
                "validation_error",
                "unknown %s command; expected one of: %s" % (rest[0], ", ".join(cmds)),
            )
        result = cmds[rest[1]](data_dir, rest[2:])
    except ForgeError as err:
        emit({"error": err.error, "detail": err.detail})
        return 1
    emit(result)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
