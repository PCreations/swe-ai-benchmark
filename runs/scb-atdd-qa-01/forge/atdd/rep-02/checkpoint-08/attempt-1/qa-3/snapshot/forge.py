#!/usr/bin/env python3
"""Forge: manage hardware-requirement blueprints from the command line."""

import argparse
import datetime
import json
import os
import re
import sys
import tempfile
import uuid

STORE_FILE = "blueprints.json"
REQUIREMENT_SET_KEYS = ("resource_type", "resource_count", "capabilities")


class ForgeError(Exception):
    def __init__(self, category, detail):
        super().__init__(category)
        self.category = category
        self.detail = detail


# ---------------------------------------------------------------- output

def emit(obj):
    sys.stdout.write(json.dumps(obj, separators=(",", ":"), sort_keys=True) + "\n")
    sys.stdout.flush()


def fail(category, detail):
    emit({"error": category, "detail": detail, "revision": format_revision(CURRENT_REVISION)})
    sys.exit(1)


# ---------------------------------------------------------------- revisions

MIN_REVISION = (1, 0)
MAX_REVISION = (1, 2)
CURRENT_REVISION = MIN_REVISION
REVISION_RE = re.compile(r"^([0-9]+)\.([0-9]+)$")
GET_BY_NAME_REVISION = (1, 2)
TENANT_ID_REVISION = (1, 1)


def format_revision(rev):
    return f"{rev[0]}.{rev[1]}"


def negotiate_revision(value):
    if value == "latest":
        return MAX_REVISION
    match = REVISION_RE.match(value)
    if match is None:
        raise ForgeError("parse_error", f"invalid revision '{value}': expected <major>.<minor>")
    rev = (int(match.group(1)), int(match.group(2)))
    if not MIN_REVISION <= rev <= MAX_REVISION:
        raise ForgeError(
            "unsupported_revision",
            f"revision '{value}' is not supported (supported: "
            f"{format_revision(MIN_REVISION)} to {format_revision(MAX_REVISION)})",
        )
    return rev


def require_revision(minimum, feature):
    if CURRENT_REVISION < minimum:
        raise ForgeError(
            "revision_too_low",
            f"{feature} requires revision {format_revision(minimum)} or higher "
            f"(negotiated {format_revision(CURRENT_REVISION)})",
        )


def extract_revision(raw):
    """Remove --revision from argv; return (remaining argv, raw value or None).

    Raises ForgeError('parse_error') when the flag has no value token.
    """
    rest = []
    value = None
    i = 0
    while i < len(raw):
        arg = raw[i]
        if arg == "--revision":
            if i + 1 >= len(raw):
                raise ForgeError("parse_error", "--revision requires a value")
            value = raw[i + 1]
            i += 2
            continue
        if arg.startswith("--revision="):
            value = arg[len("--revision="):]
            i += 1
            continue
        rest.append(arg)
        i += 1
    return rest, value


# ---------------------------------------------------------------- storage

class Store:
    def __init__(self, data_dir, filename=STORE_FILE, legacy_key="blueprints"):
        self.data_dir = data_dir
        self.path = os.path.join(data_dir, filename)
        self.legacy_key = legacy_key

    def load(self):
        if not os.path.exists(self.path):
            return []
        with open(self.path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):  # legacy layout: {"blueprints": [...]}
            data = data.get(self.legacy_key, [])
        if not isinstance(data, list):
            return []
        return [bp for bp in data if isinstance(bp, dict)]

    def save(self, blueprints):
        os.makedirs(self.data_dir, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.data_dir, prefix=".store-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(blueprints, fh, separators=(",", ":"))
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise


# ---------------------------------------------------------------- validation

def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def validate_requirement_set(index, rs):
    prefix = f"requirement_sets[{index}]"
    if not isinstance(rs, dict):
        return [f"{prefix} must be an object"]
    errors = []
    for key in rs:
        if key not in REQUIREMENT_SET_KEYS:
            errors.append(f"{prefix}.{key} is an unsupported key")
    if "resource_type" not in rs:
        errors.append(f"{prefix}.resource_type is required")
    elif not isinstance(rs["resource_type"], str):
        errors.append(f"{prefix}.resource_type must be a string")
    if "resource_count" not in rs:
        errors.append(f"{prefix}.resource_count is required")
    elif not _is_int(rs["resource_count"]) or rs["resource_count"] < 1:
        errors.append(f"{prefix}.resource_count must be a positive integer")
    if "capabilities" in rs:
        caps = rs["capabilities"]
        if not isinstance(caps, list) or not all(isinstance(c, str) for c in caps):
            errors.append(f"{prefix}.capabilities must be an array of strings")
    return errors


def validate_blueprint_input(payload):
    if not isinstance(payload, dict):
        return ["input must be a JSON object"]
    errors = []
    name = payload.get("name")
    if "name" not in payload:
        errors.append("name is required")
    elif not isinstance(name, str) or name == "":
        errors.append("name must be a non-empty string")
    if "requirement_sets" not in payload:
        errors.append("requirement_sets is required")
    else:
        sets = payload["requirement_sets"]
        if not isinstance(sets, list) or not sets:
            errors.append("requirement_sets must be a non-empty array")
        else:
            for i, rs in enumerate(sets):
                errors.extend(validate_requirement_set(i, rs))
    return errors


# ---------------------------------------------------------------- commands

def now_utc():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sort_key(bp):
    return (bp["created_at"], bp["name"], bp["uuid"])


def cmd_create(store, args):
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise ForgeError("validation_error", [f"input invalid JSON ({exc.msg})"])
    errors = validate_blueprint_input(payload)
    if errors:
        raise ForgeError("validation_error", errors)
    blueprints = store.load()
    name = payload["name"]
    if any(bp["name"] == name for bp in blueprints):
        raise ForgeError("conflict", f"blueprint with name '{name}' already exists")
    blueprint = {
        "uuid": str(uuid.uuid4()),
        "name": name,
        "requirement_sets": [
            {k: rs[k] for k in REQUIREMENT_SET_KEYS if k in rs}
            for rs in payload["requirement_sets"]
        ],
        "created_at": now_utc(),
    }
    blueprints.append(blueprint)
    store.save(blueprints)
    return blueprint


def cmd_list(store, args):
    return sorted(store.load(), key=sort_key)


def cmd_get(store, args):
    if args.target is None:
        raise ForgeError("validation_error", ["uuid is required"])
    if not IMAGE_RE.match(args.target):
        require_revision(GET_BY_NAME_REVISION, "blueprint get-by-name")
        for bp in store.load():
            if bp["name"] == args.target:
                return bp
        raise ForgeError("not_found", f"blueprint '{args.target}' not found")
    for bp in store.load():
        if bp["uuid"] == args.target:
            return bp
    raise ForgeError("not_found", f"blueprint '{args.target}' not found (uuid)")


def cmd_delete(store, args):
    blueprints = store.load()
    if args.names is not None:
        if args.target is not None:
            raise ForgeError("validation_error", ["delete accepts either a uuid or --names, not both"])
        names = args.names.split(",")
        existing = {bp["name"] for bp in blueprints}
        unresolved = [n for n in names if n not in existing]
        if unresolved:
            raise ForgeError("not_found", {"unresolved_names": unresolved})
        wanted = set(names)
        remaining = [bp for bp in blueprints if bp["name"] not in wanted]
        deleted = len(blueprints) - len(remaining)
        store.save(remaining)
        return {"deleted": deleted}
    if args.target is None:
        raise ForgeError("validation_error", ["uuid or --names is required"])
    remaining = [bp for bp in blueprints if bp["uuid"] != args.target]
    if len(remaining) == len(blueprints):
        raise ForgeError("not_found", f"blueprint '{args.target}' not found (uuid)")
    store.save(remaining)
    return {"deleted": len(blueprints) - len(remaining)}


COMMANDS = {
    "create": cmd_create,
    "list": cmd_list,
    "get": cmd_get,
    "delete": cmd_delete,
}


# ---------------------------------------------------------------- allocations

ALLOCATION_STORE_FILE = "allocations.json"
MULTIPLIED_CAPABILITY = "category=TYPE_A"
MULTIPLIER = 2


def allocation_store(data_dir):
    return Store(data_dir, ALLOCATION_STORE_FILE, legacy_key="allocations")


def present_allocation(a):
    out = dict(a)
    if CURRENT_REVISION >= TENANT_ID_REVISION:
        out["tenant_id"] = a.get("tenant_id")
    else:
        out.pop("tenant_id", None)
    return out


def allocation_sort_key(a):
    return (a["created_at"], a["uuid"])


def expansion_count(rs):
    caps = rs.get("capabilities") or []
    return MULTIPLIER if MULTIPLIED_CAPABILITY in caps else 1


def cmd_allocation_create(store, args):
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise ForgeError("validation_error", [f"input invalid JSON ({exc.msg})"])
    if not isinstance(payload, dict):
        raise ForgeError("validation_error", ["input must be a JSON object"])
    if "blueprint_name" not in payload:
        raise ForgeError("validation_error", ["blueprint_name is required"])
    name = payload["blueprint_name"]
    if not isinstance(name, str) or name == "":
        raise ForgeError("validation_error", ["blueprint_name must be a non-empty string"])
    blueprint = next((bp for bp in store.load() if bp.get("name") == name), None)
    if blueprint is None:
        raise ForgeError("not_found", f"blueprint '{name}' not found")
    created_at = now_utc()
    created = []
    for index, rs in enumerate(blueprint.get("requirement_sets", [])):
        for _ in range(expansion_count(rs)):
            created.append({
                "uuid": str(uuid.uuid4()),
                "blueprint_name": name,
                "requirement_set_index": index,
                "binding_status": "unbound",
                "assignment_id": None,
                "created_at": created_at,
            })
    allocs = allocation_store(store.data_dir)
    allocs.save(allocs.load() + created)
    return [present_allocation(a) for a in created]


def cmd_allocation_list(store, args):
    result = allocation_store(store.data_dir).load()
    if args.assignment is not None:
        result = [a for a in result if a.get("assignment_id") == args.assignment]
    if args.status is not None:
        result = [a for a in result if a.get("binding_status") == args.status]
    return [present_allocation(a) for a in sorted(result, key=allocation_sort_key)]


def cmd_allocation_get(store, args):
    if args.target is None:
        raise ForgeError("validation_error", ["uuid is required"])
    for a in allocation_store(store.data_dir).load():
        if a.get("uuid") == args.target:
            return present_allocation(a)
    raise ForgeError("not_found", f"allocation '{args.target}' not found (uuid)")


BIND_OPERATIONS = ("add", "remove")


def cmd_allocation_bind(store, args):
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise ForgeError("validation_error", [f"input invalid JSON ({exc.msg})"])
    if not isinstance(payload, dict):
        raise ForgeError("validation_error", ["input must be a JSON object"])
    has_tenant = "tenant_id" in payload
    if has_tenant:
        require_revision(TENANT_ID_REVISION, "tenant_id in allocation bind")
    tenant_id = payload.get("tenant_id")
    errors = []
    if tenant_id is not None and not isinstance(tenant_id, str):
        errors.append("tenant_id must be a string or null")
    assignment_id = payload.get("assignment_id")
    if "assignment_id" not in payload or assignment_id is None:
        errors.append("assignment_id is required")
    elif not isinstance(assignment_id, str) or assignment_id == "":
        errors.append("assignment_id must be a non-empty string")
    operations = payload.get("allocations")
    if "allocations" not in payload or operations is None:
        errors.append("allocations is required")
    elif not isinstance(operations, dict) or not operations:
        errors.append("allocations must be a non-empty object")
    if errors:
        raise ForgeError("validation_error", errors)

    invalid = {uid: op for uid, op in operations.items() if op not in BIND_OPERATIONS}
    if invalid:
        raise ForgeError("invalid_operation", {
            "invalid_operations": invalid,
            "allowed": list(BIND_OPERATIONS),
        })

    allocs = allocation_store(store.data_dir)
    records = allocs.load()
    by_uuid = {a.get("uuid"): a for a in records}
    unresolved = [uid for uid in operations if uid not in by_uuid]
    if unresolved:
        raise ForgeError("not_found", {"unresolved_ids": unresolved})

    if any(op == "add" for op in operations.values()):
        already_bound = any(
            a.get("assignment_id") == assignment_id and a.get("binding_status") == "bound"
            for a in records
        )
        if already_bound:
            raise ForgeError(
                "duplicate_assignment",
                f"assignment '{assignment_id}' already has bound allocations",
            )

    changed = False
    for uid, op in operations.items():
        record = by_uuid[uid]
        if has_tenant and record.get("tenant_id") != tenant_id:
            record["tenant_id"] = tenant_id
            changed = True
        if op == "add":
            record["binding_status"] = "bound"
            record["assignment_id"] = assignment_id
            changed = True
        elif record.get("binding_status") != "unbound" or record.get("assignment_id") is not None:
            record["binding_status"] = "unbound"
            record["assignment_id"] = None
            changed = True
    if changed:
        allocs.save(records)
    return {"status": "accepted"}


def cmd_allocation_delete(store, args):
    if (args.assignment is None) == (args.ids is None):
        raise ForgeError("validation_error", ["exactly one of --assignment or --ids is required"])
    allocs = allocation_store(store.data_dir)
    records = allocs.load()
    if args.assignment is not None:
        remaining = [a for a in records if a.get("assignment_id") != args.assignment]
    else:
        ids = args.ids.split(",")
        existing = {a.get("uuid") for a in records}
        unresolved = [i for i in ids if i not in existing]
        if unresolved:
            raise ForgeError("not_found", {"unresolved_ids": unresolved})
        wanted = set(ids)
        remaining = [a for a in records if a.get("uuid") not in wanted]
    deleted = len(records) - len(remaining)
    if deleted:
        allocs.save(remaining)
    return {"deleted": deleted}


# ---------------------------------------------------------------- units

UNIT_STORE_FILE = "units.json"
UNIT_STRING_FIELDS = ("category", "manufacturer", "host")
UNIT_SYSTEM_FIELDS = ("uuid", "status", "module_uuids", "created_at")


def unit_store(data_dir):
    return Store(data_dir, UNIT_STORE_FILE, legacy_key="units")


def unit_sort_key(u):
    return (u.get("host", ""), u.get("category", ""), u.get("created_at", ""), u.get("uuid", ""))


def validate_unit_input(payload):
    if not isinstance(payload, dict):
        return ["input must be a JSON object"]
    errors = []
    for field in UNIT_STRING_FIELDS:
        if field not in payload:
            errors.append(f"{field} is required")
        elif not isinstance(payload[field], str) or payload[field] == "":
            errors.append(f"{field} must be a non-empty string")
    if "capacity" not in payload:
        errors.append("capacity is required")
    elif not _is_int(payload["capacity"]) or payload["capacity"] < 0:
        errors.append("capacity must be a non-negative integer")
    if "parent_uuid" in payload:
        parent = payload["parent_uuid"]
        if not isinstance(parent, str) or parent == "":
            errors.append("parent_uuid must be a non-empty string")
    if "capabilities" in payload:
        caps = payload["capabilities"]
        if not isinstance(caps, list) or not all(isinstance(c, str) for c in caps):
            errors.append("capabilities must be an array of strings")
    for field in UNIT_SYSTEM_FIELDS:
        if field in payload:
            errors.append(f"{field} is system-assigned and must not be provided")
    return errors


def cmd_unit_create(store, args):
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise ForgeError("validation_error", [f"input invalid JSON ({exc.msg})"])
    errors = validate_unit_input(payload)
    if errors:
        raise ForgeError("validation_error", errors)
    units = unit_store(store.data_dir)
    records = units.load()
    parent = payload.get("parent_uuid")
    if parent is not None and not any(u.get("uuid") == parent for u in records):
        raise ForgeError("not_found", f"parent unit '{parent}' not found (parent_uuid)")
    unit = {
        "uuid": str(uuid.uuid4()),
        "category": payload["category"],
        "manufacturer": payload["manufacturer"],
        "host": payload["host"],
        "status": "active",
        "parent_uuid": parent,
        "module_uuids": [],
        "capacity": payload["capacity"],
        "created_at": now_utc(),
        "capabilities": sorted(payload.get("capabilities") or []),
        "reserved_capacity": 0,
    }
    records.append(unit)
    units.save(records)
    return present_unit(unit)


def present_unit(u):
    out = dict(u)
    out["module_uuids"] = sorted(u.get("module_uuids") or [])
    out["capabilities"] = sorted(u.get("capabilities") or [])
    out["reserved_capacity"] = (
        u.get("capacity", 0) if u.get("status") == "inactive" else 0
    )
    return out


def _transition(store, args, from_status, to_status):
    if args.target is None:
        raise ForgeError("validation_error", ["uuid is required"])
    units = unit_store(store.data_dir)
    records = units.load()
    for u in records:
        if u.get("uuid") == args.target:
            current = u.get("status", "active")
            if current != from_status:
                raise ForgeError(
                    "invalid_transition",
                    f"unit '{args.target}' is {current}; cannot transition to {to_status}",
                )
            u["status"] = to_status
            u["reserved_capacity"] = u.get("capacity", 0) if to_status == "inactive" else 0
            units.save(records)
            return present_unit(u)
    raise ForgeError("not_found", f"unit '{args.target}' not found (uuid)")


def cmd_unit_activate(store, args):
    return _transition(store, args, "inactive", "active")


def cmd_unit_deactivate(store, args):
    return _transition(store, args, "active", "inactive")


def cmd_ledger_capabilities(store, args):
    caps = set()
    for u in unit_store(store.data_dir).load():
        if u.get("status", "active") == "active":
            caps.update(u.get("capabilities") or [])
    return sorted(caps)


def parse_generic_filters(exprs):
    filters = []
    invalid = []
    for expr in exprs or []:
        if "=" not in expr:
            invalid.append(f"filter '{expr}' must have the form key=value")
            continue
        key, value = expr.split("=", 1)
        filters.append((key, value))
    if invalid:
        raise ForgeError("validation_error", invalid)
    return filters


def generic_match(record, key, value):
    if key not in record:
        return False
    field = record[key]
    if field is None:
        return value == "null"
    if isinstance(field, bool):
        return False
    if isinstance(field, str):
        return field == value
    if isinstance(field, int):
        return str(field) == value
    return False


def cmd_unit_list(store, args):
    filters = parse_generic_filters(args.filter)
    for field in UNIT_STRING_FIELDS:
        value = getattr(args, field)
        if value is not None:
            filters.append((field, value))
    result = [u for u in (present_unit(r) for r in unit_store(store.data_dir).load())
              if all(generic_match(u, k, v) for k, v in filters)]
    return sorted(result, key=unit_sort_key)


def cmd_unit_get(store, args):
    if args.target is None:
        raise ForgeError("validation_error", ["uuid is required"])
    for u in unit_store(store.data_dir).load():
        if u.get("uuid") == args.target:
            return present_unit(u)
    raise ForgeError("not_found", f"unit '{args.target}' not found (uuid)")


# ---------------------------------------------------------------- modules

MODULE_STORE_FILE = "modules.json"
TAG_STORE_FILE = "tags.json"
IMAGE_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
MODULE_FIELDS = ("uuid", "unit_uuid", "component_type", "firmware_image", "created_at")
TAG_FIELDS = ("uuid", "module_uuid", "key", "value", "created_at")


def module_store(data_dir):
    return Store(data_dir, MODULE_STORE_FILE, legacy_key="modules")


def tag_store(data_dir):
    return Store(data_dir, TAG_STORE_FILE, legacy_key="tags")


def read_json_object():
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise ForgeError("validation_error", [f"input invalid JSON ({exc.msg})"])
    if not isinstance(payload, dict):
        raise ForgeError("validation_error", ["input must be a JSON object"])
    return payload


def valid_image(value):
    return isinstance(value, str) and IMAGE_RE.match(value) is not None


def present_module(m):
    return {k: m.get(k) for k in MODULE_FIELDS}


def module_sort_key(m):
    return (m.get("unit_uuid") or "", m.get("created_at") or "", m.get("uuid") or "")


def cmd_module_create(store, args):
    payload = read_json_object()
    errors = []
    for field in ("unit_uuid", "component_type"):
        if field not in payload:
            errors.append(f"{field} is required")
        elif not isinstance(payload[field], str) or payload[field] == "":
            errors.append(f"{field} must be a non-empty string")
    if errors:
        raise ForgeError("validation_error", errors)
    image = payload.get("firmware_image")
    if image is not None and not valid_image(image):
        raise ForgeError("invalid_image", [f"invalid image {image} for firmware_image: not a lowercase UUID"])
    units = unit_store(store.data_dir)
    unit_records = units.load()
    parent = next((u for u in unit_records if u.get("uuid") == payload["unit_uuid"]), None)
    if parent is None:
        raise ForgeError("not_found", [f"unit {payload['unit_uuid']} not found (unit_uuid)"])
    module = {
        "uuid": str(uuid.uuid4()),
        "unit_uuid": payload["unit_uuid"],
        "component_type": payload["component_type"],
        "firmware_image": image,
        "created_at": now_utc(),
    }
    modules = module_store(store.data_dir)
    records = modules.load()
    records.append(module)
    modules.save(records)
    parent["module_uuids"] = sorted((parent.get("module_uuids") or []) + [module["uuid"]])
    units.save(unit_records)
    return present_module(module)


def cmd_module_list(store, args):
    filters = parse_generic_filters(args.filter)
    if args.unit is not None:
        filters.append(("unit_uuid", args.unit))
    result = [m for m in (present_module(r) for r in module_store(store.data_dir).load())
              if all(generic_match(m, k, v) for k, v in filters)]
    return sorted(result, key=module_sort_key)


def cmd_module_get(store, args):
    if args.target is None:
        raise ForgeError("validation_error", ["uuid is required"])
    for m in module_store(store.data_dir).load():
        if m.get("uuid") == args.target:
            return present_module(m)
    raise ForgeError("not_found", [f"module {args.target} not found (uuid)"])


def cmd_module_flash(store, args):
    image = args.image
    if not valid_image(image):
        raise ForgeError("invalid_image", [f"invalid image {image}: not a lowercase UUID"])
    modules = module_store(store.data_dir)
    records = modules.load()
    target = next((m for m in records if m.get("uuid") == args.target), None)
    if target is None:
        raise ForgeError("not_found", [f"module {args.target} not found (uuid)"])
    known = {m.get("firmware_image") for m in records if m.get("firmware_image") is not None}
    if image not in known:
        raise ForgeError("flash_failed", [f"flash failed: image {image} not found in data store"])
    target["firmware_image"] = image
    modules.save(records)
    return present_module(target)


# ---------------------------------------------------------------- tags

def present_tag(t):
    return {k: t.get(k) for k in TAG_FIELDS}


def tag_sort_key(t):
    return (t.get("module_uuid") or "", t.get("key") or "", t.get("uuid") or "")


def cmd_tag_create(store, args):
    payload = read_json_object()
    errors = []
    for field in ("module_uuid", "key", "value"):
        if field not in payload:
            errors.append(f"{field} is required")
        elif not isinstance(payload[field], str) or payload[field] == "":
            errors.append(f"{field} must be a non-empty string")
    if errors:
        raise ForgeError("validation_error", errors)
    if not any(m.get("uuid") == payload["module_uuid"]
               for m in module_store(store.data_dir).load()):
        raise ForgeError("not_found", [f"module {payload['module_uuid']} not found (module_uuid)"])
    tags = tag_store(store.data_dir)
    records = tags.load()
    if any(t.get("module_uuid") == payload["module_uuid"] and t.get("key") == payload["key"]
           for t in records):
        raise ForgeError(
            "conflict",
            f"tag '{payload['key']}' already exists on module '{payload['module_uuid']}'",
        )
    tag = {
        "uuid": str(uuid.uuid4()),
        "module_uuid": payload["module_uuid"],
        "key": payload["key"],
        "value": payload["value"],
        "created_at": now_utc(),
    }
    records.append(tag)
    tags.save(records)
    return present_tag(tag)


def cmd_tag_list(store, args):
    result = [present_tag(t) for t in tag_store(store.data_dir).load()
              if (args.module is None or t.get("module_uuid") == args.module)
              and (args.key is None or t.get("key") == args.key)]
    return sorted(result, key=tag_sort_key)


def cmd_tag_get(store, args):
    if args.target is None:
        raise ForgeError("validation_error", ["uuid is required"])
    for t in tag_store(store.data_dir).load():
        if t.get("uuid") == args.target:
            return present_tag(t)
    raise ForgeError("not_found", [f"tag {args.target} not found (uuid)"])


def cmd_tag_delete(store, args):
    if args.target is None:
        raise ForgeError("validation_error", ["uuid is required"])
    tags = tag_store(store.data_dir)
    records = tags.load()
    remaining = [t for t in records if t.get("uuid") != args.target]
    if len(remaining) == len(records):
        raise ForgeError("not_found", [f"tag {args.target} not found (uuid)"])
    tags.save(remaining)
    return {"deleted": 1}


# ---------------------------------------------------------------- YAML subset

class YamlError(Exception):
    pass


_KEY_RE = re.compile(r"^(.+?):(?:\s+(.*))?$")


def _strip_comment(line):
    out = []
    quote = None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            break
        out.append(ch)
    return "".join(out).rstrip()


def _split_flow(text):
    items, depth, quote, cur = [], 0, None, []
    for ch in text:
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        elif ch == "," and depth == 0:
            items.append("".join(cur).strip())
            cur = []
            continue
        cur.append(ch)
    tail = "".join(cur).strip()
    if tail or items:
        items.append(tail)
    return items


def _unquote_key(key):
    key = key.strip()
    if len(key) >= 2 and key[0] == key[-1] and key[0] in "\"'":
        return _scalar(key)
    return key


def _scalar(text):
    text = text.strip()
    if text == "" or text in ("~", "null", "Null", "NULL"):
        return None
    if text.startswith('"'):
        try:
            return json.loads(text)
        except ValueError:
            raise YamlError(f"invalid quoted string: {text}")
    if text.startswith("'"):
        if len(text) < 2 or not text.endswith("'"):
            raise YamlError(f"invalid quoted string: {text}")
        return text[1:-1].replace("''", "'")
    if text.startswith("["):
        if not text.endswith("]"):
            raise YamlError(f"invalid flow sequence: {text}")
        return [_scalar(i) for i in _split_flow(text[1:-1])]
    if text.startswith("{"):
        if not text.endswith("}"):
            raise YamlError(f"invalid flow mapping: {text}")
        out = {}
        for item in _split_flow(text[1:-1]):
            m = re.match(r'^("(?:[^"\\]|\\.)*"|\'[^\']*\'|[^:]+(?::[^\s][^:]*)*)\s*:\s*(.*)$', item)
            if not m:
                raise YamlError(f"invalid flow mapping entry: {item}")
            out[_unquote_key(m.group(1))] = _scalar(m.group(2))
        return out
    if text in ("true", "True", "TRUE"):
        return True
    if text in ("false", "False", "FALSE"):
        return False
    if re.match(r"^[-+]?[0-9]+$", text):
        return int(text)
    if re.match(r"^[-+]?([0-9]+\.[0-9]*|\.[0-9]+)([eE][-+]?[0-9]+)?$", text):
        return float(text)
    return text


def _parse_block(lines, start, indent):
    """Parse a block of lines at exactly `indent`; return (value, next index)."""
    if lines[start][1].startswith("- ") or lines[start][1] == "-":
        result = []
        i = start
        while i < len(lines) and lines[i][0] == indent and (
                lines[i][1].startswith("- ") or lines[i][1] == "-"):
            rest = lines[i][1][1:].strip()
            i += 1
            if rest == "":
                if i < len(lines) and lines[i][0] > indent:
                    value, i = _parse_block(lines, i, lines[i][0])
                else:
                    value = None
            elif _KEY_RE.match(rest) and not rest.startswith(("\"", "'", "[", "{")):
                raise YamlError("nested mappings in sequences are not supported")
            else:
                value = _scalar(rest)
            result.append(value)
        return result, i
    result = {}
    i = start
    while i < len(lines) and lines[i][0] == indent:
        text = lines[i][1]
        if text.startswith("- "):
            raise YamlError("unexpected sequence item")
        m = _KEY_RE.match(text)
        if not m:
            raise YamlError(f"invalid line: {text}")
        key = _unquote_key(m.group(1))
        rest = m.group(2)
        i += 1
        if rest is None or rest.strip() == "":
            if i < len(lines) and (lines[i][0] > indent or (
                    lines[i][0] == indent and lines[i][1].startswith("- "))):
                value, i = _parse_block(lines, i, lines[i][0])
            else:
                value = None
        else:
            value = _scalar(rest)
        result[key] = value
    return result, i


def parse_yaml(text):
    lines = []
    for raw in text.splitlines():
        if raw.strip() in ("---", "..."):
            continue
        if "\t" in raw[:len(raw) - len(raw.lstrip())]:
            raise YamlError("tabs are not allowed for indentation")
        line = _strip_comment(raw)
        if line.strip() == "":
            continue
        lines.append((len(line) - len(line.lstrip(" ")), line.strip()))
    if not lines:
        return None
    if len(lines) == 1 or lines[0][1][0] in "[{\"'":
        joined = " ".join(t for _, t in lines)
        if joined[0] in "[{":
            return _scalar(joined)
    value, i = _parse_block(lines, 0, lines[0][0])
    if i != len(lines):
        raise YamlError(f"unexpected indentation near: {lines[i][1]}")
    return value


def load_yaml_file(path, what):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        raise ForgeError("configuration_error", f"cannot read {what} '{path}': {exc.strerror}")
    try:
        return parse_yaml(text)
    except YamlError as exc:
        raise ForgeError("configuration_error", f"invalid {what} '{path}': {exc}")


# ---------------------------------------------------------------- context

SCOPES = ("project", "system")
GLOBAL_FLAGS = {"--config": "config", "--rules-file": "rules_file",
                "--role": "role", "--scope": "scope"}
CONTEXT = {"rules_file": None, "role": None, "scope": "project"}


def extract_global_flags(raw):
    rest, flags = [], {}
    i = 0
    while i < len(raw):
        arg = raw[i]
        name, _, inline = arg.partition("=")
        if name in GLOBAL_FLAGS:
            if "=" in arg:
                flags[GLOBAL_FLAGS[name]] = inline
                i += 1
                continue
            if i + 1 >= len(raw):
                raise ForgeError("validation_error", [f"usage: {name} requires a value"])
            flags[GLOBAL_FLAGS[name]] = raw[i + 1]
            i += 2
            continue
        rest.append(arg)
        i += 1
    return rest, flags


def find_data_dir(raw):
    for i, arg in enumerate(raw):
        if arg == "--data-dir" and i + 1 < len(raw):
            return raw[i + 1]
        if arg.startswith("--data-dir="):
            return arg[len("--data-dir="):]
    return None


def load_context(raw, flags):
    config = {}
    if flags.get("config") is not None:
        loaded = load_yaml_file(flags["config"], "configuration file")
        if loaded is None:
            loaded = {}
        if not isinstance(loaded, dict):
            raise ForgeError("configuration_error", "configuration file must be a mapping")
        config = loaded
    rules_file = None
    if "rules_file" in config:
        value = config["rules_file"]
        if not isinstance(value, str) or value == "":
            raise ForgeError("configuration_error", "rules_file must be a non-empty string path")
        rules_file = value
    if flags.get("rules_file") is not None:
        rules_file = flags["rules_file"]
    if "enabled_plugins" in config:
        plugins = config["enabled_plugins"]
        if plugins is None:
            plugins = []
        if not isinstance(plugins, list) or not all(isinstance(p, str) for p in plugins):
            raise ForgeError("configuration_error", "enabled_plugins must be a list of strings")
        data_dir = find_data_dir(raw)
        unknown = [p for p in plugins
                   if data_dir is None or p in ("", ".", "..") or "/" in p or os.sep in p
                   or not os.path.isdir(os.path.join(data_dir, "plugins", p))]
        if unknown:
            raise ForgeError("configuration_error",
                             f"unregistered plugin(s): {', '.join(unknown)}")
    return {
        "rules_file": rules_file,
        "role": flags.get("role"),
        "scope": flags.get("scope", "project"),
    }


def authorize(operation):
    if CONTEXT["scope"] == "system":
        raise ForgeError("forbidden", f"system scope is not permitted for {operation}")
    path = CONTEXT["rules_file"]
    if path is None:
        return
    rules = load_yaml_file(path, "rules file")
    if rules is None:
        rules = {}
    if not isinstance(rules, dict):
        raise ForgeError("configuration_error", f"rules file '{path}' must be a mapping")
    if operation not in rules:
        return
    required = rules[operation]
    role = CONTEXT["role"]
    if role is None:
        raise ForgeError("forbidden", f"{operation} requires role '{required}'; no role given")
    if not isinstance(required, str) or role != required:
        raise ForgeError("forbidden", f"{operation} requires role '{required}'")


# ---------------------------------------------------------------- readiness

def check_rules_file_format():
    path = CONTEXT["rules_file"]
    name = "rules_file_format"
    if path is None:
        return {"name": name, "result": "pass", "detail": "no rules file configured"}
    if not os.path.isfile(path):
        return {"name": name, "result": "fail", "detail": f"rules file '{path}' does not exist"}
    ext = os.path.splitext(path)[1].lower()
    if ext == ".json":
        return {"name": name, "result": "fail",
                "detail": f"rules file '{path}' is JSON; YAML is required"}
    if ext in (".yaml", ".yml"):
        return {"name": name, "result": "pass", "detail": f"rules file '{path}' is YAML"}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            content = fh.read().lstrip()
    except OSError as exc:
        return {"name": name, "result": "fail",
                "detail": f"cannot read rules file '{path}': {exc.strerror}"}
    if content.startswith("{"):
        return {"name": name, "result": "fail",
                "detail": f"rules file '{path}' appears to be JSON; YAML is required"}
    return {"name": name, "result": "fail",
            "detail": f"rules file '{path}' has an unrecognized format; use .yaml or .yml"}


def cmd_check_readiness(store, args):
    checks = [check_rules_file_format()]
    status = "pass" if all(c["result"] == "pass" for c in checks) else "fail"
    return {"status": status, "checks": checks}


# ---------------------------------------------------------------- schema

SCHEMA_FILE = "schema.json"
SCHEMA_HEAD = 1


def _schema_path(store):
    return os.path.join(store.data_dir, SCHEMA_FILE)


def _read_schema_version(store):
    path = _schema_path(store)
    if not os.path.exists(path):
        raise ForgeError("not_found", "schema has not been initialized")
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    try:
        return int(data.get("version"))
    except (TypeError, ValueError, AttributeError):
        return 0


def _write_schema_version(store, version):
    os.makedirs(store.data_dir, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=store.data_dir, prefix=".schema-", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"version": str(version)}, fh, separators=(",", ":"))
    os.replace(tmp, _schema_path(store))


def cmd_schema_init(store, args):
    if os.path.exists(_schema_path(store)):
        raise ForgeError("conflict", "schema already exists")
    _write_schema_version(store, SCHEMA_HEAD)
    return {"status": "created"}


def cmd_schema_version(store, args):
    return {"version": str(_read_schema_version(store))}


def cmd_schema_upgrade(store, args):
    current = _read_schema_version(store)
    if current >= SCHEMA_HEAD:
        return {"status": "up_to_date", "version": str(SCHEMA_HEAD)}
    _write_schema_version(store, SCHEMA_HEAD)
    return {"status": "upgraded", "version": str(SCHEMA_HEAD)}


RESOURCES = {
    "check": {
        "readiness": cmd_check_readiness,
    },
    "schema": {
        "init": cmd_schema_init,
        "version": cmd_schema_version,
        "upgrade": cmd_schema_upgrade,
    },
    "module": {
        "create": cmd_module_create,
        "list": cmd_module_list,
        "get": cmd_module_get,
        "flash": cmd_module_flash,
    },
    "tag": {
        "create": cmd_tag_create,
        "list": cmd_tag_list,
        "get": cmd_tag_get,
        "delete": cmd_tag_delete,
    },
    "unit": {
        "create": cmd_unit_create,
        "list": cmd_unit_list,
        "get": cmd_unit_get,
        "activate": cmd_unit_activate,
        "deactivate": cmd_unit_deactivate,
    },
    "ledger": {
        "capabilities": cmd_ledger_capabilities,
    },
    "blueprint": COMMANDS,
    "allocation": {
        "create": cmd_allocation_create,
        "list": cmd_allocation_list,
        "get": cmd_allocation_get,
        "bind": cmd_allocation_bind,
        "delete": cmd_allocation_delete,
    },
}


# ---------------------------------------------------------------- CLI

class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        fail("validation_error", [f"usage: {message}"])


def build_parser():
    parser = JsonArgumentParser(prog="forge", add_help=False)
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("resource", choices=sorted(RESOURCES))
    parser.add_argument("command")
    parser.add_argument("target", nargs="?")
    parser.add_argument("--names")
    parser.add_argument("--assignment")
    parser.add_argument("--status")
    parser.add_argument("--ids")
    parser.add_argument("--category")
    parser.add_argument("--manufacturer")
    parser.add_argument("--host")
    parser.add_argument("--filter", action="append")
    parser.add_argument("--unit")
    parser.add_argument("--image")
    parser.add_argument("--module")
    parser.add_argument("--key")
    return parser


COLLECTION_KEYS = {
    "blueprint": "blueprints",
    "allocation": "allocations",
    "unit": "units",
    "module": "modules",
    "tag": "tags",
    "ledger": "capabilities",
}


def envelope(resource, result):
    rev = format_revision(CURRENT_REVISION)
    if isinstance(result, list):
        return {"revision": rev, COLLECTION_KEYS[resource]: result}
    out = dict(result)
    out["revision"] = rev
    return out


def main(argv=None):
    global CURRENT_REVISION, CONTEXT
    CURRENT_REVISION = MIN_REVISION
    raw = list(sys.argv[1:] if argv is None else argv)
    try:
        raw, flags = extract_global_flags(raw)
    except ForgeError as exc:
        fail(exc.category, exc.detail)
    try:
        CONTEXT = load_context(raw, flags)
    except ForgeError as exc:
        emit({"error": exc.category, "detail": exc.detail})
        sys.exit(1)
    try:
        raw, rev_value = extract_revision(raw)
        if rev_value is not None:
            CURRENT_REVISION = negotiate_revision(rev_value)
    except ForgeError as exc:
        fail(exc.category, exc.detail)
    positionals = [a for i, a in enumerate(raw)
                   if not a.startswith("-") and (i == 0 or raw[i - 1] != "--data-dir")]
    if positionals[:1] == ["version"]:
        emit({"max_revision": format_revision(MAX_REVISION),
              "min_revision": format_revision(MIN_REVISION)})
        return 0
    if CONTEXT["scope"] not in SCOPES:
        fail("validation_error",
             [f"invalid scope '{CONTEXT['scope']}' (choose from {', '.join(SCOPES)})"])
    if positionals[:2] == ["tag", "update"]:
        fail("unknown_command", "tag update is not supported")
    args = build_parser().parse_args(raw)
    store = Store(args.data_dir)
    try:
        if CONTEXT["scope"] not in SCOPES:
            raise ForgeError(
                "validation_error",
                [f"invalid scope '{CONTEXT['scope']}' (choose from {', '.join(SCOPES)})"],
            )
        commands = RESOURCES[args.resource]
        if args.command not in commands:
            raise ForgeError(
                "validation_error",
                [f"usage: invalid command '{args.command}' for {args.resource} "
                 f"(choose from {', '.join(sorted(commands))})"],
            )
        if args.resource == "blueprint" and args.command in ("create", "delete"):
            authorize(f"blueprint:{args.command}")
        result = commands[args.command](store, args)
    except ForgeError as exc:
        fail(exc.category, exc.detail)
    emit(envelope(args.resource, result))
    if args.resource == "check" and result.get("status") != "pass":
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
