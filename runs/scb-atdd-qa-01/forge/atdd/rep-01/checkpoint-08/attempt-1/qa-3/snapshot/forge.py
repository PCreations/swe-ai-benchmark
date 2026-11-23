"""Forge: manage hardware-requirement blueprints from the command line."""

import json
import os
import re
import sys
import tempfile
import uuid as uuidlib
from datetime import datetime, timezone

STORE_FILE = "blueprints.json"
REQ_SET_KEYS = {"resource_type", "resource_count", "capabilities"}


MIN_REVISION = (1, 0)
MAX_REVISION = (1, 2)
SUPPORTED_REVISIONS = {(1, 0), (1, 1), (1, 2)}
REVISION = MIN_REVISION
REVISION_RE = re.compile(r"^([0-9]+)\.([0-9]+)$")
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def fmt_revision(rev):
    return f"{rev[0]}.{rev[1]}"


def parse_revision(value):
    if value is None:
        raise ForgeError("parse_error", "--revision requires a value")
    if value == "latest":
        return MAX_REVISION
    m = REVISION_RE.fullmatch(value)
    if not m:
        raise ForgeError(
            "parse_error",
            f"invalid revision '{value}' (expected <major>.<minor> with non-negative integers)",
        )
    rev = (int(m.group(1)), int(m.group(2)))
    if rev not in SUPPORTED_REVISIONS:
        raise ForgeError(
            "unsupported_revision",
            f"revision '{fmt_revision(rev)}' is not supported; supported range is "
            f"{fmt_revision(MIN_REVISION)} through {fmt_revision(MAX_REVISION)}",
        )
    return rev


def require_revision(minimum, feature):
    if REVISION < minimum:
        raise ForgeError(
            "revision_too_low",
            f"{feature} requires revision {fmt_revision(minimum)} or higher "
            f"(negotiated {fmt_revision(REVISION)})",
        )


class ForgeError(Exception):
    def __init__(self, category, detail):
        super().__init__(category)
        self.category = category
        self.detail = detail


def emit(obj):
    sys.stdout.write(json.dumps(obj, separators=(",", ":"), ensure_ascii=False))
    sys.stdout.flush()


# ---------------------------------------------------------------- storage

def load(data_dir, store=STORE_FILE):
    path = os.path.join(data_dir, store)
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def save(data_dir, blueprints, store=STORE_FILE):
    os.makedirs(data_dir, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=data_dir, prefix=".bp-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(blueprints, fh, separators=(",", ":"), ensure_ascii=False)
        os.replace(tmp, os.path.join(data_dir, store))
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


# ---------------------------------------------------------------- validation

def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def validate(payload):
    errors = []
    if not isinstance(payload, dict):
        return ["input must be a JSON object"]

    name = payload.get("name")
    if "name" not in payload:
        errors.append("name must be a non-empty string (missing)")
    elif not isinstance(name, str) or name == "":
        errors.append("name must be a non-empty string")

    sets = payload.get("requirement_sets")
    if "requirement_sets" not in payload:
        errors.append("requirement_sets must be a non-empty array (missing)")
    elif not isinstance(sets, list) or len(sets) == 0:
        errors.append("requirement_sets must be a non-empty array")
    else:
        for i, rs in enumerate(sets):
            p = f"requirement_sets[{i}]"
            if not isinstance(rs, dict):
                errors.append(f"{p} must be an object")
                continue
            for key in sorted(k for k in rs if k not in REQ_SET_KEYS):
                errors.append(f"{p}.{key} is not a supported key")
            if "resource_type" not in rs:
                errors.append(f"{p}.resource_type must be a string (missing)")
            elif not isinstance(rs["resource_type"], str):
                errors.append(f"{p}.resource_type must be a string")
            if "resource_count" not in rs:
                errors.append(f"{p}.resource_count must be a positive integer (missing)")
            elif not is_int(rs["resource_count"]) or rs["resource_count"] < 1:
                errors.append(f"{p}.resource_count must be a positive integer")
            if "capabilities" in rs:
                caps = rs["capabilities"]
                if not isinstance(caps, list) or not all(isinstance(c, str) for c in caps):
                    errors.append(f"{p}.capabilities must be an array of strings")
    return errors


# ---------------------------------------------------------------- commands

def sort_key(bp):
    return (bp["created_at"], bp["name"], bp["uuid"])


def cmd_create(data_dir, args):
    if args:
        raise ForgeError("validation_error", "create takes no arguments")
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise ForgeError("validation_error", f"invalid JSON input: {exc}")
    errors = validate(payload)
    if errors:
        raise ForgeError("validation_error", errors)

    blueprints = load(data_dir)
    name = payload["name"]
    if any(b["name"] == name for b in blueprints):
        raise ForgeError("conflict", f"blueprint with name '{name}' already exists")

    existing = {b["uuid"] for b in blueprints}
    new_id = str(uuidlib.uuid4())
    while new_id in existing:
        new_id = str(uuidlib.uuid4())

    bp = {
        "uuid": new_id,
        "name": name,
        "requirement_sets": [
            {k: v for k, v in rs.items() if k in REQ_SET_KEYS}
            for rs in payload["requirement_sets"]
        ],
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    blueprints.append(bp)
    save(data_dir, blueprints)
    return bp


def cmd_list(data_dir, args):
    if args:
        raise ForgeError("validation_error", "list takes no arguments")
    return sorted(load(data_dir), key=sort_key)


def cmd_get(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", "usage: blueprint get <uuid|name>")
    ident = args[0]
    field = "uuid"
    if not UUID_RE.fullmatch(ident):
        require_revision((1, 2), "blueprint get-by-name")
        field = "name"
    for bp in load(data_dir):
        if bp[field] == ident:
            return bp
    raise ForgeError("not_found", ident)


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
    remaining = [b for b in blueprints if b["uuid"] != ident]
    if len(remaining) == len(blueprints):
        raise ForgeError("not_found", f"blueprint '{ident}' not found")
    save(data_dir, remaining)
    return {"deleted": 1}


def delete_by_names(data_dir, csv):
    names = csv.split(",")
    blueprints = load(data_dir)
    known = {b["name"] for b in blueprints}
    unresolved = []
    for n in names:
        if n not in known and n not in unresolved:
            unresolved.append(n)
    if unresolved:
        raise ForgeError("not_found", {"unresolved_names": unresolved})
    targets = set(names)
    remaining = [b for b in blueprints if b["name"] not in targets]
    save(data_dir, remaining)
    return {"deleted": len(blueprints) - len(remaining)}


COMMANDS = {
    "create": cmd_create,
    "list": cmd_list,
    "get": cmd_get,
    "delete": cmd_delete,
}


# ---------------------------------------------------------------- allocations

ALLOC_STORE = "allocations.json"
TYPE_A_CAPABILITY = "category=TYPE_A"


def alloc_view(a):
    v = dict(a)
    if REVISION >= (1, 1):
        v["tenant_id"] = a.get("tenant_id")
    else:
        v.pop("tenant_id", None)
    return v


def alloc_sort_key(a):
    return (a["created_at"], a["uuid"])


def cmd_alloc_create(data_dir, args):
    if args:
        raise ForgeError("validation_error", "allocation create takes no arguments")
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise ForgeError("validation_error", f"invalid JSON input: {exc}")
    if not isinstance(payload, dict):
        raise ForgeError("validation_error", ["input must be a JSON object"])
    name = payload.get("blueprint_name")
    if "blueprint_name" not in payload:
        raise ForgeError("validation_error", ["blueprint_name must be a non-empty string (missing)"])
    if not isinstance(name, str) or name == "":
        raise ForgeError("validation_error", ["blueprint_name must be a non-empty string"])

    blueprint = next((b for b in load(data_dir) if b["name"] == name), None)
    if blueprint is None:
        raise ForgeError("not_found", f"blueprint with name '{name}' not found")

    allocations = load(data_dir, ALLOC_STORE)
    used = {a["uuid"] for a in allocations}

    def fresh_uuid():
        while True:
            u = str(uuidlib.uuid4())
            if u not in used:
                used.add(u)
                return u

    created_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    created = []
    for index, rs in enumerate(blueprint["requirement_sets"]):
        copies = 2 if TYPE_A_CAPABILITY in rs.get("capabilities", []) else 1
        for _ in range(copies):
            created.append({
                "uuid": fresh_uuid(),
                "blueprint_name": name,
                "requirement_set_index": index,
                "binding_status": "unbound",
                "assignment_id": None,
                "created_at": created_at,
            })
    allocations.extend(created)
    save(data_dir, allocations, ALLOC_STORE)
    return [alloc_view(a) for a in created]


def cmd_alloc_list(data_dir, args):
    filters = {}
    flags = {"--assignment": "assignment_id", "--status": "binding_status"}
    i = 0
    while i < len(args):
        a = args[i]
        key, value = a, None
        if "=" in a and a.split("=", 1)[0] in flags:
            key, value = a.split("=", 1)
        if key not in flags:
            raise ForgeError(
                "validation_error",
                "usage: allocation list [--assignment <id>] [--status <status>]",
            )
        if value is None:
            if i + 1 >= len(args):
                raise ForgeError("validation_error", f"{key} requires a value")
            value = args[i + 1]
            i += 1
        filters[flags[key]] = value
        i += 1
    result = [
        a for a in load(data_dir, ALLOC_STORE)
        if all(a.get(field) == value for field, value in filters.items())
    ]
    return [alloc_view(a) for a in sorted(result, key=alloc_sort_key)]


def cmd_alloc_get(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", "usage: allocation get <uuid>")
    ident = args[0]
    for a in load(data_dir, ALLOC_STORE):
        if a["uuid"] == ident:
            return alloc_view(a)
    raise ForgeError("not_found", f"allocation '{ident}' not found")


BIND_OPS = ("add", "remove")


def cmd_alloc_bind(data_dir, args):
    if args:
        raise ForgeError("validation_error", "allocation bind takes no arguments")
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise ForgeError("validation_error", f"invalid JSON input: {exc}")
    if not isinstance(payload, dict):
        raise ForgeError("validation_error", ["input must be a JSON object"])
    has_tenant = "tenant_id" in payload
    if has_tenant:
        require_revision((1, 1), "tenant_id in allocation bind")
    tenant = payload.get("tenant_id")
    errors = []
    if has_tenant and tenant is not None and not isinstance(tenant, str):
        errors.append("tenant_id must be a string")
    assignment = payload.get("assignment_id")
    if "assignment_id" not in payload:
        errors.append("assignment_id must be a non-empty string (missing)")
    elif not isinstance(assignment, str) or assignment == "":
        errors.append("assignment_id must be a non-empty string")
    ops = payload.get("allocations")
    if "allocations" not in payload:
        errors.append("allocations must be a non-empty object (missing)")
    elif not isinstance(ops, dict) or len(ops) == 0:
        errors.append("allocations must be a non-empty object")
    if errors:
        raise ForgeError("validation_error", errors)

    invalid = [k for k, v in ops.items() if not isinstance(v, str) or v not in BIND_OPS]
    if invalid:
        raise ForgeError(
            "invalid_operation",
            {
                "message": "invalid operation value(s): "
                + ", ".join(json.dumps(ops[k]) for k in invalid)
                + "; allowed: add, remove",
                "invalid_allocations": invalid,
                "invalid_operations": {k: ops[k] for k in invalid},
                "invalid_values": [ops[k] for k in invalid],
                "allowed": list(BIND_OPS),
            },
        )

    allocations = load(data_dir, ALLOC_STORE)
    by_id = {a["uuid"]: a for a in allocations}
    missing = [k for k in ops if k not in by_id]
    if missing:
        raise ForgeError("not_found", {"unresolved_uuids": missing})

    if any(v == "add" for v in ops.values()) and any(
        a.get("binding_status") == "bound" and a.get("assignment_id") == assignment
        for a in allocations
    ):
        raise ForgeError(
            "duplicate_assignment",
            f"assignment '{assignment}' already has bound allocations",
        )

    changed = False
    for uid, op in ops.items():
        a = by_id[uid]
        if has_tenant and a.get("tenant_id") != tenant:
            a["tenant_id"] = tenant
            changed = True
        if op == "add":
            a["binding_status"] = "bound"
            a["assignment_id"] = assignment
            changed = True
        elif a.get("binding_status") != "unbound" or a.get("assignment_id") is not None:
            a["binding_status"] = "unbound"
            a["assignment_id"] = None
            changed = True
    if changed:
        save(data_dir, allocations, ALLOC_STORE)
    return {"status": "accepted"}


def cmd_alloc_delete(data_dir, args):
    usage = "usage: allocation delete --assignment <uuid> | allocation delete --ids <u1,u2,...>"
    flags = {}
    i = 0
    while i < len(args):
        a = args[i]
        key, value = a, None
        if "=" in a:
            key, value = a.split("=", 1)
        if key not in ("--assignment", "--ids") or key in flags:
            raise ForgeError("validation_error", usage)
        if value is None:
            if i + 1 >= len(args):
                raise ForgeError("validation_error", f"{key} requires a value")
            value = args[i + 1]
            i += 1
        flags[key] = value
        i += 1
    if len(flags) != 1:
        raise ForgeError("validation_error", usage)

    allocations = load(data_dir, ALLOC_STORE)
    if "--assignment" in flags:
        target = flags["--assignment"]
        remaining = [a for a in allocations if a.get("assignment_id") != target]
    else:
        ids = flags["--ids"].split(",")
        known = {a["uuid"] for a in allocations}
        unresolved = []
        for u in ids:
            if u not in known and u not in unresolved:
                unresolved.append(u)
        if unresolved:
            raise ForgeError("not_found", {"unresolved_uuids": unresolved})
        targets = set(ids)
        remaining = [a for a in allocations if a["uuid"] not in targets]
    deleted = len(allocations) - len(remaining)
    if deleted:
        save(data_dir, remaining, ALLOC_STORE)
    return {"deleted": deleted}


# ---------------------------------------------------------------- units

UNIT_STORE = "units.json"
UNIT_SYSTEM_FIELDS = ("uuid", "status", "module_uuids", "created_at")


def unit_sort_key(u):
    return (u["host"], u["category"], u["created_at"], u["uuid"])


def read_json_object(raw):
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise ForgeError("validation_error", f"invalid JSON input: {exc}")
    if not isinstance(payload, dict):
        raise ForgeError("validation_error", ["input must be a JSON object"])
    return payload


def validate_unit(payload):
    errors = []
    for field in ("category", "manufacturer", "host"):
        if field not in payload:
            errors.append(f"{field} must be a non-empty string (missing)")
        elif not isinstance(payload[field], str) or payload[field] == "":
            errors.append(f"{field} must be a non-empty string")
    if "capacity" not in payload:
        errors.append("capacity must be a non-negative integer (missing)")
    elif not is_int(payload["capacity"]) or payload["capacity"] < 0:
        errors.append("capacity must be a non-negative integer")
    if "parent_uuid" in payload:
        p = payload["parent_uuid"]
        if not isinstance(p, str) or p == "":
            errors.append("parent_uuid must be a non-empty string")
    if "capabilities" in payload:
        caps = payload["capabilities"]
        if not isinstance(caps, list) or not all(isinstance(c, str) for c in caps):
            errors.append("capabilities must be an array of strings")
    for field in UNIT_SYSTEM_FIELDS:
        if field in payload:
            errors.append(f"{field} is system-assigned and must not be provided")
    return errors


def cmd_unit_create(data_dir, args):
    if args:
        raise ForgeError("validation_error", "unit create takes no arguments")
    payload = read_json_object(sys.stdin.read())
    errors = validate_unit(payload)
    if errors:
        raise ForgeError("validation_error", errors)

    units = load(data_dir, UNIT_STORE)
    existing = {u["uuid"] for u in units}
    parent = payload.get("parent_uuid")
    if parent is not None and parent not in existing:
        raise ForgeError("not_found", parent)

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
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "capabilities": sorted(payload.get("capabilities", [])),
        "reserved_capacity": 0,
    }
    units.append(unit)
    save(data_dir, units, UNIT_STORE)
    return normalize_unit(unit)


def normalize_unit(unit):
    """Return the unit with derived/defaulted fields filled in consistently."""
    u = dict(unit)
    u["capabilities"] = sorted(u.get("capabilities") or [])
    u["reserved_capacity"] = u["capacity"] if u.get("status") == "inactive" else 0
    return u


def load_units(data_dir):
    return [normalize_unit(u) for u in load(data_dir, UNIT_STORE)]


def unit_matches(unit, field, value):
    if field not in unit:
        return False
    actual = unit[field]
    if actual is None:
        return value == "null"
    if isinstance(actual, bool):
        return value == json.dumps(actual)
    if isinstance(actual, int):
        return value == str(actual)
    if isinstance(actual, str):
        return value == actual
    return False


def cmd_unit_list(data_dir, args):
    named = {"--category": "category", "--manufacturer": "manufacturer", "--host": "host"}
    usage = ("usage: unit list [--category <v>] [--manufacturer <v>] [--host <v>] "
             "[--filter <key=value>]...")
    filters = []
    i = 0
    while i < len(args):
        a = args[i]
        key, value = a, None
        if a.startswith("--") and "=" in a:
            head, tail = a.split("=", 1)
            if head in named or head == "--filter":
                key, value = head, tail
        if key not in named and key != "--filter":
            raise ForgeError("validation_error", usage)
        if value is None:
            if i + 1 >= len(args):
                raise ForgeError("validation_error", f"{key} requires a value")
            value = args[i + 1]
            i += 1
        if key == "--filter":
            if "=" not in value:
                raise ForgeError(
                    "validation_error", f"invalid filter '{value}': expected key=value"
                )
            field, val = value.split("=", 1)
            filters.append((field, val))
        else:
            filters.append((named[key], value))
        i += 1
    units = [
        u for u in load_units(data_dir)
        if all(unit_matches(u, f, v) for f, v in filters)
    ]
    return sorted(units, key=unit_sort_key)


def cmd_unit_get(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", "usage: unit get <uuid>")
    ident = args[0]
    for u in load_units(data_dir):
        if u["uuid"] == ident:
            return u
    raise ForgeError("not_found", f"unit '{ident}' not found")


def unit_transition(data_dir, args, action, source, target):
    if len(args) != 1:
        raise ForgeError("validation_error", f"usage: unit {action} <uuid>")
    ident = args[0]
    units = load_units(data_dir)
    unit = next((u for u in units if u["uuid"] == ident), None)
    if unit is None:
        raise ForgeError("not_found", f"unit '{ident}' not found")
    if unit.get("status") != source:
        raise ForgeError(
            "invalid_transition",
            f"cannot {action} unit '{ident}' with status '{unit.get('status')}'",
        )
    unit["status"] = target
    unit.update(normalize_unit(unit))
    save(data_dir, units, UNIT_STORE)
    return unit


def cmd_unit_activate(data_dir, args):
    return unit_transition(data_dir, args, "activate", "inactive", "active")


def cmd_unit_deactivate(data_dir, args):
    return unit_transition(data_dir, args, "deactivate", "active", "inactive")


def cmd_ledger_capabilities(data_dir, args):
    if args:
        raise ForgeError("validation_error", "ledger capabilities takes no arguments")
    caps = set()
    for u in load_units(data_dir):
        if u.get("status") == "active":
            caps.update(u["capabilities"])
    return sorted(caps)


# ---------------------------------------------------------------- modules & tags


MODULE_STORE = "modules.json"
TAG_STORE = "tags.json"
IMAGE_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def now_ts():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fresh_uuid(existing):
    new_id = str(uuidlib.uuid4())
    while new_id in existing:
        new_id = str(uuidlib.uuid4())
    return new_id


def parse_options(args, allowed, usage, multi=()):
    """Parse --opt value / --opt=value pairs. Returns dict (lists for multi opts)."""
    opts = {k: [] for k in multi}
    i = 0
    while i < len(args):
        a = args[i]
        key, value = a, None
        if a.startswith("--") and "=" in a:
            key, value = a.split("=", 1)
        if key not in allowed:
            raise ForgeError("validation_error", usage)
        if value is None:
            if i + 1 >= len(args):
                raise ForgeError("validation_error", f"{key} requires a value")
            value = args[i + 1]
            i += 1
        if key in multi:
            opts[key].append(value)
        else:
            opts[key] = value
        i += 1
    return opts


def module_sort_key(m):
    return (m["unit_uuid"], m["created_at"], m["uuid"])


def cmd_module_create(data_dir, args):
    if args:
        raise ForgeError("validation_error", "module create takes no arguments")
    payload = read_json_object(sys.stdin.read())
    errors = []
    for field in ("unit_uuid", "component_type"):
        if field not in payload:
            errors.append(f"{field} must be a non-empty string (missing)")
        elif not isinstance(payload[field], str) or payload[field] == "":
            errors.append(f"{field} must be a non-empty string")
    if errors:
        raise ForgeError("validation_error", errors)
    image = payload.get("firmware_image")
    if image is not None and (not isinstance(image, str) or not IMAGE_RE.fullmatch(image)):
        raise ForgeError("invalid_image", image)

    units = load(data_dir, UNIT_STORE)
    unit = next((u for u in units if u["uuid"] == payload["unit_uuid"]), None)
    if unit is None:
        raise ForgeError("not_found", payload["unit_uuid"])

    modules = load(data_dir, MODULE_STORE)
    module = {
        "uuid": fresh_uuid({m["uuid"] for m in modules}),
        "unit_uuid": unit["uuid"],
        "component_type": payload["component_type"],
        "firmware_image": image,
        "created_at": now_ts(),
    }
    modules.append(module)
    unit["module_uuids"] = sorted(set(unit.get("module_uuids") or []) | {module["uuid"]})
    save(data_dir, modules, MODULE_STORE)
    save(data_dir, units, UNIT_STORE)
    return module


def cmd_module_list(data_dir, args):
    usage = "usage: module list [--unit <uuid>] [--filter <key=value>]..."
    opts = parse_options(args, {"--unit", "--filter"}, usage, multi=("--filter",))
    filters = []
    if "--unit" in opts:
        filters.append(("unit_uuid", opts["--unit"]))
    for expr in opts["--filter"]:
        if "=" not in expr:
            raise ForgeError("validation_error", f"invalid filter '{expr}': expected key=value")
        filters.append(tuple(expr.split("=", 1)))
    modules = [
        m for m in load(data_dir, MODULE_STORE)
        if all(unit_matches(m, f, v) for f, v in filters)
    ]
    return sorted(modules, key=module_sort_key)


def cmd_module_get(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", "usage: module get <uuid>")
    for m in load(data_dir, MODULE_STORE):
        if m["uuid"] == args[0]:
            return m
    raise ForgeError("not_found", args[0])


def cmd_module_flash(data_dir, args):
    usage = "usage: module flash <uuid> --image <image_id>"
    rest = list(args)
    ident = None
    for idx, a in enumerate(rest):
        if not a.startswith("--") and (idx == 0 or rest[idx - 1] != "--image"):
            ident = rest.pop(idx)
            break
    opts = parse_options(rest, {"--image"}, usage)
    if ident is None or "--image" not in opts:
        raise ForgeError("validation_error", usage)
    image = opts["--image"]
    if not IMAGE_RE.fullmatch(image):
        raise ForgeError("invalid_image", image)
    modules = load(data_dir, MODULE_STORE)
    module = next((m for m in modules if m["uuid"] == ident), None)
    if module is None:
        raise ForgeError("not_found", ident)
    known = {m["firmware_image"] for m in modules if m.get("firmware_image") is not None}
    if image not in known:
        raise ForgeError("flash_failed", image)
    module["firmware_image"] = image
    save(data_dir, modules, MODULE_STORE)
    return module


def tag_sort_key(t):
    return (t["module_uuid"], t["key"], t["uuid"])


def cmd_tag_create(data_dir, args):
    if args:
        raise ForgeError("validation_error", "tag create takes no arguments")
    payload = read_json_object(sys.stdin.read())
    errors = []
    for field in ("module_uuid", "key", "value"):
        if field not in payload:
            errors.append(f"{field} must be a non-empty string (missing)")
        elif not isinstance(payload[field], str) or payload[field] == "":
            errors.append(f"{field} must be a non-empty string")
    if errors:
        raise ForgeError("validation_error", errors)
    if not any(m["uuid"] == payload["module_uuid"] for m in load(data_dir, MODULE_STORE)):
        raise ForgeError("not_found", payload["module_uuid"])
    tags = load(data_dir, TAG_STORE)
    if any(t["module_uuid"] == payload["module_uuid"] and t["key"] == payload["key"] for t in tags):
        raise ForgeError(
            "conflict",
            f"tag '{payload['key']}' already exists on module '{payload['module_uuid']}'",
        )
    tag = {
        "uuid": fresh_uuid({t["uuid"] for t in tags}),
        "module_uuid": payload["module_uuid"],
        "key": payload["key"],
        "value": payload["value"],
        "created_at": now_ts(),
    }
    tags.append(tag)
    save(data_dir, tags, TAG_STORE)
    return tag


def cmd_tag_list(data_dir, args):
    opts = parse_options(args, {"--module", "--key"}, "usage: tag list [--module <uuid>] [--key <key>]")
    tags = load(data_dir, TAG_STORE)
    if "--module" in opts:
        tags = [t for t in tags if t["module_uuid"] == opts["--module"]]
    if "--key" in opts:
        tags = [t for t in tags if t["key"] == opts["--key"]]
    return sorted(tags, key=tag_sort_key)


def cmd_tag_get(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", "usage: tag get <uuid>")
    for t in load(data_dir, TAG_STORE):
        if t["uuid"] == args[0]:
            return t
    raise ForgeError("not_found", args[0])


def cmd_tag_delete(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", "usage: tag delete <uuid>")
    tags = load(data_dir, TAG_STORE)
    remaining = [t for t in tags if t["uuid"] != args[0]]
    if len(remaining) == len(tags):
        raise ForgeError("not_found", args[0])
    save(data_dir, remaining, TAG_STORE)
    return {"deleted": 1}


def cmd_tag_update(data_dir, args):
    raise ForgeError("unknown_command", "tag update is not a supported command")


RESOURCES = {
    "blueprint": COMMANDS,
    "unit": {
        "create": cmd_unit_create,
        "list": cmd_unit_list,
        "get": cmd_unit_get,
        "activate": cmd_unit_activate,
        "deactivate": cmd_unit_deactivate,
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
        "update": cmd_tag_update,
    },
    "ledger": {
        "capabilities": cmd_ledger_capabilities,
    },
    "allocation": {
        "create": cmd_alloc_create,
        "list": cmd_alloc_list,
        "get": cmd_alloc_get,
        "bind": cmd_alloc_bind,
        "delete": cmd_alloc_delete,
    },
}

# ---------------------------------------------------------------- access control, config, admin

CONTEXT = {"rules_file": None, "role": None, "scope": "project"}
SCOPES = ("project", "system")
SCHEMA_FILE = "schema.json"
SCHEMA_HEAD = 1


class ReadinessFailed(Exception):
    def __init__(self, body):
        super().__init__("readiness failed")
        self.body = body


def load_yaml_file(path, what):
    import yaml

    try:
        with open(path, "r", encoding="utf-8") as fh:
            return yaml.safe_load(fh)
    except OSError as exc:
        raise ForgeError("configuration_error", f"cannot read {what} '{path}': {exc.strerror or exc}")
    except yaml.YAMLError as exc:
        raise ForgeError("configuration_error", f"{what} '{path}' is not valid YAML: {exc}")


def load_config(path):
    cfg = load_yaml_file(path, "configuration file")
    if cfg is None:
        return {}
    if not isinstance(cfg, dict):
        raise ForgeError("configuration_error", "configuration file must contain a mapping")
    if "rules_file" in cfg:
        rf = cfg["rules_file"]
        if not isinstance(rf, str) or rf == "":
            raise ForgeError("configuration_error", "rules_file must be a non-empty string path")
    if "enabled_plugins" in cfg:
        plugins = cfg["enabled_plugins"]
        if not isinstance(plugins, list) or not all(isinstance(p, str) for p in plugins):
            raise ForgeError("configuration_error", "enabled_plugins must be a list of strings")
    return cfg


def validate_plugins(data_dir, plugins):
    for name in plugins:
        ok = (
            data_dir
            and name not in ("", ".", "..")
            and "/" not in name
            and os.sep not in name
            and os.path.isdir(os.path.join(data_dir, "plugins", name))
        )
        if not ok:
            raise ForgeError("configuration_error", f"plugin '{name}' is not registered")


def check_access(operation):
    if CONTEXT["scope"] == "system":
        raise ForgeError("forbidden", f"system scope is not permitted for {operation}")
    path = CONTEXT["rules_file"]
    if path is None:
        return
    rules = load_yaml_file(path, "rules file")
    if rules is None:
        rules = {}
    if not isinstance(rules, dict):
        raise ForgeError("configuration_error", "rules file must contain a mapping")
    if operation not in rules:
        return
    required = rules[operation]
    role = CONTEXT["role"]
    if role is None:
        raise ForgeError("forbidden", f"{operation} requires role '{required}' (no role given)")
    if not isinstance(required, str) or role != required:
        raise ForgeError("forbidden", f"{operation} requires role '{required}'")


def guarded(operation, func):
    def run(data_dir, args):
        check_access(operation)
        return func(data_dir, args)
    return run


def rules_file_format_check():
    path = CONTEXT["rules_file"]
    if path is None:
        return "pass", "no rules file configured"
    if not os.path.isfile(path):
        return "fail", f"rules file '{path}' does not exist"
    ext = os.path.splitext(path)[1].lower()
    if ext == ".json":
        return "fail", "rules file is JSON; YAML is required"
    if ext in (".yaml", ".yml"):
        return "pass", "rules file is YAML"
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            content = fh.read()
    except OSError as exc:
        return "fail", f"cannot read rules file: {exc.strerror or exc}"
    stripped = content.lstrip()
    if stripped.startswith("{"):
        return "fail", "rules file content looks like JSON; YAML is required"
    return "fail", "rules file format is not recognized (expected .yaml or .yml)"


def cmd_check_readiness(data_dir, args):
    if args:
        raise ForgeError("validation_error", "check readiness takes no arguments")
    result, detail = rules_file_format_check()
    checks = [{"detail": detail, "name": "rules_file_format", "result": result}]
    status = "pass" if all(c["result"] == "pass" for c in checks) else "fail"
    body = {"status": status, "checks": checks}
    if status != "pass":
        raise ReadinessFailed(body)
    return body


def read_schema_version(data_dir):
    path = os.path.join(data_dir, SCHEMA_FILE)
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as fh:
        return int(json.load(fh)["version"])


def write_schema_version(data_dir, version):
    save(data_dir, {"version": str(version)}, store=SCHEMA_FILE)


def cmd_schema_init(data_dir, args):
    if args:
        raise ForgeError("validation_error", "schema init takes no arguments")
    if read_schema_version(data_dir) is not None:
        raise ForgeError("conflict", "schema already exists")
    write_schema_version(data_dir, SCHEMA_HEAD)
    return {"status": "created"}


def cmd_schema_version(data_dir, args):
    if args:
        raise ForgeError("validation_error", "schema version takes no arguments")
    version = read_schema_version(data_dir)
    if version is None:
        raise ForgeError("not_found", "schema has not been initialized")
    return {"version": str(version)}


def cmd_schema_upgrade(data_dir, args):
    if args:
        raise ForgeError("validation_error", "schema upgrade takes no arguments")
    version = read_schema_version(data_dir)
    if version is None:
        raise ForgeError("not_found", "schema has not been initialized")
    if version >= SCHEMA_HEAD:
        return {"status": "up_to_date", "version": str(version)}
    write_schema_version(data_dir, SCHEMA_HEAD)
    return {"status": "upgraded", "version": str(SCHEMA_HEAD)}


RESOURCES["blueprint"] = dict(COMMANDS)
RESOURCES["blueprint"]["create"] = guarded("blueprint:create", COMMANDS["create"])
RESOURCES["blueprint"]["delete"] = guarded("blueprint:delete", COMMANDS["delete"])
RESOURCES["check"] = {"readiness": cmd_check_readiness}
RESOURCES["schema"] = {
    "init": cmd_schema_init,
    "version": cmd_schema_version,
    "upgrade": cmd_schema_upgrade,
}

VALUE_FLAGS = ("--data-dir", "--config", "--rules-file", "--role", "--scope")


def parse_argv(argv):
    opts = {}
    revision_given = False
    revision_value = None
    rest = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--revision" and not revision_given:
            revision_given = True
            if i + 1 < len(argv):
                revision_value = argv[i + 1]
            i += 2
            continue
        if a.startswith("--revision=") and not revision_given:
            revision_given = True
            revision_value = a[len("--revision="):]
            i += 1
            continue
        matched = False
        for flag in VALUE_FLAGS:
            if flag in opts:
                continue
            if a == flag:
                if i + 1 >= len(argv):
                    opts[flag] = (None, f"{flag} requires a value")
                    i += 2
                else:
                    opts[flag] = (argv[i + 1], None)
                    i += 2
                matched = True
                break
            if a.startswith(flag + "="):
                opts[flag] = (a[len(flag) + 1:], None)
                i += 1
                matched = True
                break
        if matched:
            continue
        rest.append(a)
        i += 1
    return opts, revision_given, revision_value, rest


def flag_value(opts, flag, phase_error="validation_error"):
    if flag not in opts:
        return None
    value, err = opts[flag]
    if err:
        raise ForgeError(phase_error, err)
    return value


USAGE = (
    "usage: forge.py --data-dir <path> [--config <path>] [--rules-file <path>] "
    "[--role <role>] [--scope project|system] "
    "{version | blueprint {create,list,get,delete} | allocation {create,list,get,bind,delete} "
    "| unit {create,list,get,activate,deactivate} | module {create,list,get,flash} "
    "| tag {create,list,get,delete} | ledger {capabilities} | check {readiness} "
    "| schema {init,version,upgrade}} [args]"
)


COLLECTION_KEYS = {
    "blueprint": "blueprints",
    "allocation": "allocations",
    "unit": "units",
    "module": "modules",
    "tag": "tags",
    "ledger": "capabilities",
}


def startup(opts):
    """Configuration loading and plugin validation (before revision negotiation)."""
    config_path = flag_value(opts, "--config", "configuration_error")
    cfg = load_config(config_path) if config_path is not None else {}
    data_dir = opts.get("--data-dir", (None, None))[0]
    validate_plugins(data_dir, cfg.get("enabled_plugins") or [])
    rules_file = cfg.get("rules_file")
    if "--rules-file" in opts:
        rules_file = flag_value(opts, "--rules-file")
    CONTEXT["rules_file"] = rules_file


def main(argv):
    global REVISION
    REVISION = MIN_REVISION
    CONTEXT.update({"rules_file": None, "role": None, "scope": "project"})
    opts, revision_given, revision_value, rest = parse_argv(argv)
    try:
        startup(opts)
    except ForgeError as err:
        emit({"error": err.category, "detail": err.detail})
        return 1
    try:
        if revision_given:
            REVISION = parse_revision(revision_value)
        data_dir = flag_value(opts, "--data-dir")
        CONTEXT["role"] = flag_value(opts, "--role")
        scope = flag_value(opts, "--scope")
        if scope is not None:
            if scope not in SCOPES:
                raise ForgeError(
                    "validation_error",
                    f"unrecognized scope '{scope}' (expected one of: project, system)",
                )
            CONTEXT["scope"] = scope
        if rest == ["version"]:
            emit({
                "max_revision": fmt_revision(MAX_REVISION),
                "min_revision": fmt_revision(MIN_REVISION),
            })
            return 0
        if not data_dir:
            raise ForgeError("validation_error", "--data-dir is required")
        if len(rest) < 2 or rest[0] not in RESOURCES or rest[1] not in RESOURCES[rest[0]]:
            raise ForgeError("validation_error", USAGE)
        resource = rest[0]
        result = RESOURCES[resource][rest[1]](data_dir, rest[2:])
    except ReadinessFailed as failed:
        body = dict(failed.body)
        body["revision"] = fmt_revision(REVISION)
        emit(body)
        return 1
    except ForgeError as err:
        rev = MIN_REVISION if err.category in ("parse_error", "unsupported_revision") else REVISION
        emit({"error": err.category, "detail": err.detail, "revision": fmt_revision(rev)})
        return 1
    if isinstance(result, list):
        result = {"revision": fmt_revision(REVISION), COLLECTION_KEYS[resource]: result}
    else:
        result = dict(result)
        result["revision"] = fmt_revision(REVISION)
    emit(result)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
