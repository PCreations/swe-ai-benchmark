"""Forge: command-line blueprint manager with JSON output and local persistence."""

import json
import os
import re
import sys
import tempfile
import uuid as uuidlib
from datetime import datetime, timezone

import minyaml

TYPE_A_MARKER = "category=TYPE_A"
REQ_SET_KEYS = ("resource_type", "resource_count", "capabilities")


MIN_REVISION = (1, 0)
MAX_REVISION = (1, 2)
REVISION_RE = re.compile(r"([0-9]+)\.([0-9]+)")
CURRENT_REVISION = MIN_REVISION
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def fmt_revision(rev):
    return f"{rev[0]}.{rev[1]}"


def require_revision(minimum, feature):
    if CURRENT_REVISION < minimum:
        raise ForgeError(
            "revision_too_low",
            f"{feature} requires revision {fmt_revision(minimum)} or higher "
            f"(negotiated {fmt_revision(CURRENT_REVISION)})",
        )


class ForgeError(Exception):
    def __init__(self, category, detail):
        super().__init__(category)
        self.category = category
        self.detail = detail


# ---------------------------------------------------------------- output

def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


# ---------------------------------------------------------------- storage

class Store:
    def __init__(self, data_dir, key="blueprints"):
        self.data_dir = data_dir
        self.key = key
        self.path = os.path.join(data_dir, f"{key}.json")

    def load(self):
        if not os.path.exists(self.path):
            return []
        with open(self.path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data.get(self.key, [])

    def save(self, records):
        os.makedirs(self.data_dir, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=f".{self.key}-", dir=self.data_dir)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({self.key: records}, fh, ensure_ascii=False)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise


# ---------------------------------------------------------------- validation

def is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def validate_requirement_set(item, prefix, errors):
    if not isinstance(item, dict):
        errors.append(f"{prefix}: must be an object")
        return
    for key in item:
        if key not in REQ_SET_KEYS:
            errors.append(f"{prefix}.{key}: unsupported key")
    if "resource_type" not in item:
        errors.append(f"{prefix}.resource_type: is required")
    elif not isinstance(item["resource_type"], str):
        errors.append(f"{prefix}.resource_type: must be a string")
    if "resource_count" not in item:
        errors.append(f"{prefix}.resource_count: is required")
    elif not is_int(item["resource_count"]) or item["resource_count"] < 1:
        errors.append(f"{prefix}.resource_count: must be a positive integer")
    if "capabilities" in item:
        caps = item["capabilities"]
        if not isinstance(caps, list) or not all(isinstance(c, str) for c in caps):
            errors.append(f"{prefix}.capabilities: must be an array of strings")


def validate_blueprint_input(payload):
    if not isinstance(payload, dict):
        raise ForgeError("validation_error", ["input: must be a JSON object"])
    errors = []
    name = payload.get("name")
    if "name" not in payload:
        errors.append("name: is required")
    elif not isinstance(name, str) or name == "":
        errors.append("name: must be a non-empty string")
    if "requirement_sets" not in payload:
        errors.append("requirement_sets: is required")
    else:
        sets = payload["requirement_sets"]
        if not isinstance(sets, list) or not sets:
            errors.append("requirement_sets: must be a non-empty array")
        else:
            for i, item in enumerate(sets):
                validate_requirement_set(item, f"requirement_sets[{i}]", errors)
    if errors:
        raise ForgeError("validation_error", errors)


# ---------------------------------------------------------------- commands

def now_ts():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sort_key(bp):
    return (bp["created_at"], bp["name"], bp["uuid"])


def cmd_create(store, args):
    if args:
        raise ForgeError("validation_error", "create takes no arguments")
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise ForgeError("validation_error", f"invalid JSON input: {exc}")
    validate_blueprint_input(payload)
    blueprints = store.load()
    name = payload["name"]
    if any(bp["name"] == name for bp in blueprints):
        raise ForgeError("conflict", f"blueprint with name '{name}' already exists")
    requirement_sets = [
        {k: item[k] for k in REQ_SET_KEYS if k in item}
        for item in payload["requirement_sets"]
    ]
    bp = {
        "uuid": str(uuidlib.uuid4()),
        "name": name,
        "requirement_sets": requirement_sets,
        "created_at": now_ts(),
    }
    blueprints.append(bp)
    store.save(blueprints)
    return bp


def cmd_list(store, args):
    if args:
        raise ForgeError("validation_error", "list takes no arguments")
    return sorted(store.load(), key=sort_key)


def cmd_get(store, args):
    if len(args) != 1:
        raise ForgeError("validation_error", "get requires exactly one <uuid> argument")
    ident = args[0]
    field = "uuid"
    if UUID_RE.fullmatch(ident) is None:
        require_revision((1, 2), "blueprint get-by-name")
        field = "name"
    for bp in store.load():
        if bp[field] == ident:
            return bp
    raise ForgeError("not_found", f"blueprint '{ident}' not found")


def cmd_delete(store, args):
    if args and (args[0] == "--names" or args[0].startswith("--names=")):
        if args[0] == "--names":
            if len(args) != 2:
                raise ForgeError("validation_error", "--names requires one comma-separated value")
            csv = args[1]
        else:
            if len(args) != 1:
                raise ForgeError("validation_error", "unexpected extra arguments")
            csv = args[0][len("--names="):]
        return delete_by_names(store, csv.split(","))
    if len(args) != 1:
        raise ForgeError("validation_error", "delete requires a <uuid> or --names <names>")
    ident = args[0]
    blueprints = store.load()
    remaining = [bp for bp in blueprints if bp["uuid"] != ident]
    if len(remaining) == len(blueprints):
        raise ForgeError("not_found", f"blueprint '{ident}' not found")
    store.save(remaining)
    return {"deleted": len(blueprints) - len(remaining)}


def delete_by_names(store, names):
    blueprints = store.load()
    existing = {bp["name"] for bp in blueprints}
    unresolved = []
    for n in names:
        if n not in existing and n not in unresolved:
            unresolved.append(n)
    if unresolved:
        raise ForgeError(
            "not_found",
            {"message": "blueprints not found", "unresolved_names": unresolved},
        )
    wanted = set(names)
    remaining = [bp for bp in blueprints if bp["name"] not in wanted]
    store.save(remaining)
    return {"deleted": len(blueprints) - len(remaining)}


COMMANDS = {
    "create": cmd_create,
    "list": cmd_list,
    "get": cmd_get,
    "delete": cmd_delete,
}


# ---------------------------------------------------------------- allocations

def read_json_stdin():
    raw = sys.stdin.read()
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise ForgeError("validation_error", f"invalid JSON input: {exc}")


def cmd_alloc_create(stores, args):
    if args:
        raise ForgeError("validation_error", "create takes no arguments")
    payload = read_json_stdin()
    if not isinstance(payload, dict):
        raise ForgeError("validation_error", ["input: must be a JSON object"])
    if "blueprint_name" not in payload:
        raise ForgeError("validation_error", ["blueprint_name: is required"])
    name = payload["blueprint_name"]
    if not isinstance(name, str) or name == "":
        raise ForgeError("validation_error", ["blueprint_name: must be a non-empty string"])
    bp = next((b for b in stores["blueprint"].load() if b["name"] == name), None)
    if bp is None:
        raise ForgeError("not_found", f"blueprint '{name}' not found")
    ts = now_ts()
    created = []
    for idx, rs in enumerate(bp["requirement_sets"]):
        copies = 2 if TYPE_A_MARKER in rs.get("capabilities", []) else 1
        for _ in range(copies):
            created.append({
                "uuid": str(uuidlib.uuid4()),
                "blueprint_name": name,
                "requirement_set_index": idx,
                "binding_status": "unbound",
                "assignment_id": None,
                "created_at": ts,
            })
    store = stores["allocation"]
    store.save(store.load() + created)
    return created


def parse_options(args, names):
    opts = {}
    i = 0
    while i < len(args):
        arg = args[i]
        for n in names:
            flag = f"--{n}"
            if arg == flag:
                if i + 1 >= len(args):
                    raise ForgeError("validation_error", f"{flag} requires a value")
                opts[n] = args[i + 1]
                i += 2
                break
            if arg.startswith(flag + "="):
                opts[n] = arg[len(flag) + 1:]
                i += 1
                break
        else:
            raise ForgeError("validation_error", f"unexpected argument '{arg}'")
    return opts


def cmd_alloc_list(stores, args):
    opts = parse_options(args, ("assignment", "status"))
    result = stores["allocation"].load()
    if "assignment" in opts:
        result = [a for a in result if a["assignment_id"] == opts["assignment"]]
    if "status" in opts:
        result = [a for a in result if a["binding_status"] == opts["status"]]
    return sorted(result, key=lambda a: (a["created_at"], a["uuid"]))


def cmd_alloc_get(stores, args):
    if len(args) != 1:
        raise ForgeError("validation_error", "get requires exactly one <uuid> argument")
    ident = args[0]
    for a in stores["allocation"].load():
        if a["uuid"] == ident:
            return a
    raise ForgeError("not_found", f"allocation '{ident}' not found")


BIND_OPS = ("add", "remove")


def cmd_alloc_bind(stores, args):
    if args:
        raise ForgeError("validation_error", "bind takes no arguments")
    payload = read_json_stdin()
    if not isinstance(payload, dict):
        raise ForgeError("validation_error", ["input: must be a JSON object"])
    errors = []
    asg = payload.get("assignment_id")
    if "assignment_id" not in payload:
        errors.append("assignment_id: is required")
    elif not isinstance(asg, str) or asg == "":
        errors.append("assignment_id: must be a non-empty string")
    ops = payload.get("allocations")
    if "allocations" not in payload:
        errors.append("allocations: is required")
    elif not isinstance(ops, dict) or not ops:
        errors.append("allocations: must be a non-empty object")
    has_tenant = "tenant_id" in payload
    tenant = None
    if has_tenant:
        require_revision((1, 1), "tenant_id in allocation bind")
        tenant = payload["tenant_id"]
        if tenant is not None and not isinstance(tenant, str):
            errors.append("tenant_id: must be a string or null")
    if errors:
        raise ForgeError("validation_error", errors)

    invalid = [u for u, op in ops.items() if not isinstance(op, str) or op not in BIND_OPS]
    if invalid:
        raise ForgeError(
            "invalid_operation",
            {"message": "operation must be 'add' or 'remove'", "allocations": invalid},
        )

    store = stores["allocation"]
    allocations = store.load()
    by_id = {a["uuid"]: a for a in allocations}
    missing = [u for u in ops if u not in by_id]
    if missing:
        raise ForgeError(
            "not_found",
            {"message": "allocations not found", "unresolved_ids": missing},
        )

    if any(op == "add" for op in ops.values()) and any(
        a["binding_status"] == "bound" and a["assignment_id"] == asg for a in allocations
    ):
        raise ForgeError(
            "duplicate_assignment",
            f"assignment '{asg}' already has bound allocations",
        )

    changed = False
    for u, op in ops.items():
        a = by_id[u]
        if has_tenant and a.get("tenant_id") != tenant:
            a["tenant_id"] = tenant
            changed = True
        if op == "add":
            a["binding_status"] = "bound"
            a["assignment_id"] = asg
            changed = True
        elif a["binding_status"] != "unbound" or a["assignment_id"] is not None:
            a["binding_status"] = "unbound"
            a["assignment_id"] = None
            changed = True
    if changed:
        store.save(allocations)
    return {"status": "accepted"}


def cmd_alloc_delete(stores, args):
    opts = parse_options(args, ("assignment", "ids"))
    if ("assignment" in opts) == ("ids" in opts):
        raise ForgeError(
            "validation_error", "exactly one of --assignment or --ids is required"
        )
    store = stores["allocation"]
    allocations = store.load()
    if "assignment" in opts:
        asg = opts["assignment"]
        remaining = [a for a in allocations if a["assignment_id"] != asg]
    else:
        wanted = opts["ids"].split(",")
        existing = {a["uuid"] for a in allocations}
        unresolved = []
        for u in wanted:
            if u not in existing and u not in unresolved:
                unresolved.append(u)
        if unresolved:
            raise ForgeError(
                "not_found",
                {"message": "allocations not found", "unresolved_ids": unresolved},
            )
        wanted_set = set(wanted)
        remaining = [a for a in allocations if a["uuid"] not in wanted_set]
    deleted = len(allocations) - len(remaining)
    if deleted:
        store.save(remaining)
    return {"deleted": deleted}


ALLOCATION_COMMANDS = {
    "create": cmd_alloc_create,
    "list": cmd_alloc_list,
    "get": cmd_alloc_get,
    "bind": cmd_alloc_bind,
    "delete": cmd_alloc_delete,
}

# ---------------------------------------------------------------- units

UNIT_STRING_FIELDS = ("category", "manufacturer", "host")
UNIT_SYSTEM_FIELDS = ("uuid", "status", "module_uuids", "created_at", "reserved_capacity")
UNIT_NAMED_FILTERS = ("category", "manufacturer", "host")


def validate_unit_input(payload):
    if not isinstance(payload, dict):
        raise ForgeError("validation_error", ["input: must be a JSON object"])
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
        pu = payload["parent_uuid"]
        if not isinstance(pu, str) or pu == "":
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


def cmd_unit_create(store, args):
    if args:
        raise ForgeError("validation_error", "create takes no arguments")
    payload = read_json_stdin()
    validate_unit_input(payload)
    units = store.load()
    parent = payload.get("parent_uuid")
    if parent is not None and not any(u["uuid"] == parent for u in units):
        raise ForgeError("not_found", f"parent unit '{parent}' not found")
    u = {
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
    units.append(u)
    store.save(units)
    return u


def unit_field_matches(u, field, value):
    """Generic filter semantics: strings exact, ints by string form,
    null matches literal 'null', arrays/unknown fields never match."""
    if field not in u:
        return False
    v = u[field]
    if v is None:
        return value == "null"
    if isinstance(v, bool):
        return False
    if isinstance(v, str):
        return v == value
    if isinstance(v, int):
        return str(v) == value
    return False


def cmd_unit_list(store, args):
    filters = []
    i = 0
    while i < len(args):
        arg = args[i]
        name = val = None
        for n in UNIT_NAMED_FILTERS + ("filter",):
            flag = f"--{n}"
            if arg == flag:
                if i + 1 >= len(args):
                    raise ForgeError("validation_error", f"{flag} requires a value")
                name, val = n, args[i + 1]
                i += 2
                break
            if arg.startswith(flag + "="):
                name, val = n, arg[len(flag) + 1:]
                i += 1
                break
        else:
            raise ForgeError("validation_error", f"unexpected argument '{arg}'")
        if name == "filter":
            if "=" not in val:
                raise ForgeError(
                    "validation_error",
                    f"invalid filter '{val}': expected <key>=<value>",
                )
            key, _, fval = val.partition("=")
            filters.append((key, fval))
        else:
            filters.append((name, val))
    result = [
        u for u in map(normalize_unit, store.load())
        if all(unit_field_matches(u, k, v) for k, v in filters)
    ]
    return sorted(
        result, key=lambda u: (u["host"], u["category"], u["created_at"], u["uuid"])
    )


def cmd_unit_get(store, args):
    if len(args) != 1:
        raise ForgeError("validation_error", "get requires exactly one <uuid> argument")
    ident = args[0]
    for u in store.load():
        if u["uuid"] == ident:
            return normalize_unit(u)
    raise ForgeError("not_found", f"unit '{ident}' not found")


def normalize_unit(u):
    """Fill in fields for units stored before capabilities/reservations existed."""
    u.setdefault("capabilities", [])
    u["reserved_capacity"] = u["capacity"] if u.get("status") == "inactive" else 0
    return u


def transition_unit(store, args, cmd, from_status, to_status):
    if len(args) != 1:
        raise ForgeError("validation_error", f"{cmd} requires exactly one <uuid> argument")
    ident = args[0]
    units = store.load()
    target = next((u for u in units if u["uuid"] == ident), None)
    if target is None:
        raise ForgeError("not_found", f"unit '{ident}' not found")
    normalize_unit(target)
    if target["status"] != from_status:
        raise ForgeError(
            "invalid_transition",
            f"cannot {cmd} unit '{ident}' with status '{target['status']}'",
        )
    target["status"] = to_status
    normalize_unit(target)
    store.save(units)
    return target


def cmd_unit_activate(store, args):
    return transition_unit(store, args, "activate", "inactive", "active")


def cmd_unit_deactivate(store, args):
    return transition_unit(store, args, "deactivate", "active", "inactive")


UNIT_COMMANDS = {
    "create": cmd_unit_create,
    "list": cmd_unit_list,
    "get": cmd_unit_get,
    "activate": cmd_unit_activate,
    "deactivate": cmd_unit_deactivate,
}


def cmd_ledger_capabilities(store, args):
    if args:
        raise ForgeError("validation_error", "capabilities takes no arguments")
    caps = set()
    for u in store.load():
        if u.get("status") == "active":
            caps.update(u.get("capabilities", []))
    return sorted(caps)


LEDGER_COMMANDS = {
    "capabilities": cmd_ledger_capabilities,
}

# ---------------------------------------------------------------- modules

IMAGE_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def is_valid_image(value):
    return isinstance(value, str) and IMAGE_RE.fullmatch(value) is not None


def require_object(payload):
    if not isinstance(payload, dict):
        raise ForgeError("validation_error", ["input: must be a JSON object"])


def check_nonempty_strings(payload, fields):
    errors = []
    for f in fields:
        if f not in payload:
            errors.append(f"{f}: is required")
        elif not isinstance(payload[f], str) or payload[f] == "":
            errors.append(f"{f}: must be a non-empty string")
    if errors:
        raise ForgeError("validation_error", errors)


def single_arg(args, cmd):
    if len(args) != 1:
        raise ForgeError("validation_error", f"{cmd} requires exactly one <uuid> argument")
    return args[0]


def cmd_module_create(stores, args):
    if args:
        raise ForgeError("validation_error", "create takes no arguments")
    payload = read_json_stdin()
    require_object(payload)
    check_nonempty_strings(payload, ("unit_uuid", "component_type"))
    fw = payload.get("firmware_image")
    if fw is not None and not is_valid_image(fw):
        raise ForgeError("invalid_image", f"firmware_image {fw!r} is not a valid lowercase UUID")
    units = stores["unit"].load()
    unit = next((u for u in units if u["uuid"] == payload["unit_uuid"]), None)
    if unit is None:
        raise ForgeError("not_found", f"unit '{payload['unit_uuid']}' not found")
    m = {
        "uuid": str(uuidlib.uuid4()),
        "unit_uuid": unit["uuid"],
        "component_type": payload["component_type"],
        "firmware_image": fw,
        "created_at": now_ts(),
    }
    store = stores["module"]
    store.save(store.load() + [m])
    unit["module_uuids"] = sorted(set(unit.get("module_uuids", [])) | {m["uuid"]})
    stores["unit"].save(units)
    return m


def cmd_module_list(stores, args):
    filters = []
    i = 0
    while i < len(args):
        arg = args[i]
        name = val = None
        for n in ("unit", "filter"):
            flag = f"--{n}"
            if arg == flag:
                if i + 1 >= len(args):
                    raise ForgeError("validation_error", f"{flag} requires a value")
                name, val = n, args[i + 1]
                i += 2
                break
            if arg.startswith(flag + "="):
                name, val = n, arg[len(flag) + 1:]
                i += 1
                break
        else:
            raise ForgeError("validation_error", f"unexpected argument '{arg}'")
        if name == "filter":
            if "=" not in val:
                raise ForgeError(
                    "validation_error", f"invalid filter '{val}': expected <key>=<value>"
                )
            key, _, fval = val.partition("=")
            filters.append((key, fval))
        else:
            filters.append(("unit_uuid", val))
    result = [
        m for m in stores["module"].load()
        if all(unit_field_matches(m, k, v) for k, v in filters)
    ]
    return sorted(result, key=lambda m: (m["unit_uuid"], m["created_at"], m["uuid"]))


def cmd_module_get(stores, args):
    ident = single_arg(args, "get")
    for m in stores["module"].load():
        if m["uuid"] == ident:
            return m
    raise ForgeError("not_found", f"module '{ident}' not found")


def cmd_module_flash(stores, args):
    positional = []
    image = None
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--image":
            if i + 1 >= len(args):
                raise ForgeError("validation_error", "--image requires a value")
            image = args[i + 1]
            i += 2
        elif arg.startswith("--image="):
            image = arg[len("--image="):]
            i += 1
        else:
            positional.append(arg)
            i += 1
    if image is None:
        raise ForgeError("validation_error", "--image is required")
    if not is_valid_image(image):
        raise ForgeError("invalid_image", f"image {image!r} is not a valid lowercase UUID")
    ident = single_arg(positional, "flash")
    store = stores["module"]
    modules = store.load()
    target = next((m for m in modules if m["uuid"] == ident), None)
    if target is None:
        raise ForgeError("not_found", f"module '{ident}' not found")
    known = {m.get("firmware_image") for m in modules} - {None}
    if image not in known:
        raise ForgeError("flash_failed", f"image '{image}' is not a known firmware image")
    if target["firmware_image"] != image:
        target["firmware_image"] = image
        store.save(modules)
    return target


MODULE_COMMANDS = {
    "create": cmd_module_create,
    "list": cmd_module_list,
    "get": cmd_module_get,
    "flash": cmd_module_flash,
}

# ---------------------------------------------------------------- tags


def cmd_tag_create(stores, args):
    if args:
        raise ForgeError("validation_error", "create takes no arguments")
    payload = read_json_stdin()
    require_object(payload)
    check_nonempty_strings(payload, ("module_uuid", "key", "value"))
    mid = payload["module_uuid"]
    if not any(m["uuid"] == mid for m in stores["module"].load()):
        raise ForgeError("not_found", f"module '{mid}' not found")
    store = stores["tag"]
    tags = store.load()
    if any(t["module_uuid"] == mid and t["key"] == payload["key"] for t in tags):
        raise ForgeError(
            "conflict", f"tag '{payload['key']}' already exists on module '{mid}'"
        )
    t = {
        "uuid": str(uuidlib.uuid4()),
        "module_uuid": mid,
        "key": payload["key"],
        "value": payload["value"],
        "created_at": now_ts(),
    }
    store.save(tags + [t])
    return t


def cmd_tag_list(stores, args):
    opts = parse_options(args, ("module", "key"))
    result = stores["tag"].load()
    if "module" in opts:
        result = [t for t in result if t["module_uuid"] == opts["module"]]
    if "key" in opts:
        result = [t for t in result if t["key"] == opts["key"]]
    return sorted(result, key=lambda t: (t["module_uuid"], t["key"], t["uuid"]))


def cmd_tag_get(stores, args):
    ident = single_arg(args, "get")
    for t in stores["tag"].load():
        if t["uuid"] == ident:
            return t
    raise ForgeError("not_found", f"tag '{ident}' not found")


def cmd_tag_delete(stores, args):
    ident = single_arg(args, "delete")
    store = stores["tag"]
    tags = store.load()
    remaining = [t for t in tags if t["uuid"] != ident]
    if len(remaining) == len(tags):
        raise ForgeError("not_found", f"tag '{ident}' not found")
    store.save(remaining)
    return {"deleted": len(tags) - len(remaining)}


def cmd_tag_update(stores, args):
    raise ForgeError("unknown_command", "tag update is not supported")


TAG_COMMANDS = {
    "create": cmd_tag_create,
    "list": cmd_tag_list,
    "get": cmd_tag_get,
    "delete": cmd_tag_delete,
    "update": cmd_tag_update,
}

RESOURCES = {
    "blueprint": COMMANDS,
    "allocation": ALLOCATION_COMMANDS,
    "unit": UNIT_COMMANDS,
    "ledger": LEDGER_COMMANDS,
    "module": MODULE_COMMANDS,
    "tag": TAG_COMMANDS,
}


# ---------------------------------------------------------------- entry

GLOBAL_FLAGS = ("data-dir", "config", "rules-file", "role", "scope")
SCOPES = ("project", "system")
PROTECTED_OPERATIONS = {("blueprint", "create"), ("blueprint", "delete")}


def parse_global(argv, require_data_dir=True):
    """Consume leading global flags; return (options dict, remaining argv)."""
    opts = {}
    i = 0
    while i < len(argv):
        arg = argv[i]
        for name in GLOBAL_FLAGS:
            flag = f"--{name}"
            if arg == flag:
                if i + 1 >= len(argv):
                    raise ForgeError("validation_error", f"{flag} requires a value")
                opts.setdefault(name, argv[i + 1])
                i += 2
                break
            if arg.startswith(flag + "="):
                opts.setdefault(name, arg[len(flag) + 1:])
                i += 1
                break
        else:
            break
    rest = argv[i:]
    if require_data_dir and not opts.get("data-dir"):
        raise ForgeError("validation_error", "--data-dir is required")
    return opts, rest


def peek_global(argv):
    """Best-effort global flag parse that never raises."""
    try:
        return parse_global(argv, require_data_dir=False)
    except ForgeError:
        return {}, argv


# ---------------------------------------------------------------- config

def load_config(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        raise ForgeError("configuration_error", f"cannot read config file {path!r}: {exc}")
    try:
        data = minyaml.loads(text)
    except minyaml.YAMLError as exc:
        raise ForgeError("configuration_error", f"invalid config file {path!r}: {exc}")
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ForgeError("configuration_error", "config file must contain a mapping")
    return data


def validate_config(config, data_dir):
    if "rules_file" in config:
        rf = config["rules_file"]
        if not isinstance(rf, str) or rf == "":
            raise ForgeError(
                "configuration_error", "rules_file: must be a non-empty string path"
            )
    if "enabled_plugins" in config:
        plugins = config["enabled_plugins"]
        if plugins is None:
            plugins = []
        if not isinstance(plugins, list) or not all(isinstance(p, str) for p in plugins):
            raise ForgeError(
                "configuration_error", "enabled_plugins: must be a list of strings"
            )
        plugin_root = os.path.join(data_dir or "", "plugins")
        unknown = [
            p for p in plugins
            if not data_dir or p in ("", ".", "..") or "/" in p or os.sep in p
            or not os.path.isdir(os.path.join(plugin_root, p))
        ]
        if unknown:
            raise ForgeError(
                "configuration_error",
                {"message": "unregistered plugins", "plugins": unknown},
            )


class Context:
    def __init__(self, opts, config):
        self.data_dir = opts["data-dir"]
        self.role = opts.get("role")
        self.scope = opts.get("scope", "project")
        self.rules_file = opts.get("rules-file") or config.get("rules_file")


def load_rules(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        raise ForgeError("configuration_error", f"cannot read rules file {path!r}: {exc}")
    try:
        data = minyaml.loads(text)
    except minyaml.YAMLError as exc:
        raise ForgeError("configuration_error", f"invalid rules file {path!r}: {exc}")
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ForgeError("configuration_error", "rules file must contain a mapping")
    return data


def check_access(ctx, operation):
    if ctx.scope == "system":
        raise ForgeError(
            "forbidden", f"system scope is not supported for {operation}"
        )
    if not ctx.rules_file:
        return
    rules = load_rules(ctx.rules_file)
    if operation not in rules:
        return
    required = rules[operation]
    if not isinstance(required, str):
        raise ForgeError(
            "configuration_error", f"rule for {operation} must be a role string"
        )
    if ctx.role is None:
        raise ForgeError("forbidden", f"{operation} requires role '{required}'")
    if ctx.role != required:
        raise ForgeError(
            "forbidden", f"role '{ctx.role}' is not permitted to perform {operation}"
        )


# ---------------------------------------------------------------- readiness

def rules_file_format_check(ctx):
    name = "rules_file_format"
    path = ctx.rules_file
    if not path:
        return {"detail": "no rules file configured", "name": name, "result": "pass"}
    if not os.path.isfile(path):
        return {"detail": f"rules file {path!r} does not exist", "name": name,
                "result": "fail"}
    ext = os.path.splitext(path)[1].lower()
    if ext == ".json":
        return {"detail": "rules file uses JSON format; YAML is required",
                "name": name, "result": "fail"}
    if ext in (".yaml", ".yml"):
        return {"detail": "rules file is YAML", "name": name, "result": "pass"}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            content = fh.read()
    except OSError as exc:
        return {"detail": f"cannot read rules file: {exc}", "name": name, "result": "fail"}
    if content.lstrip()[:1] == "{":
        return {"detail": "rules file content appears to be JSON; YAML is required",
                "name": name, "result": "fail"}
    return {"detail": f"rules file extension {ext or '(none)'!r} is not a recognized "
            "YAML extension", "name": name, "result": "fail"}


def cmd_check_readiness(ctx, args):
    if args:
        raise ForgeError("validation_error", "readiness takes no arguments")
    checks = [rules_file_format_check(ctx)]
    status = "pass" if all(c["result"] == "pass" for c in checks) else "fail"
    return {"status": status, "checks": checks}


CHECK_COMMANDS = {"readiness": cmd_check_readiness}


# ---------------------------------------------------------------- schema

SCHEMA_HEAD = 1


def schema_path(ctx):
    return os.path.join(ctx.data_dir, "schema.json")


def read_schema_version(ctx):
    path = schema_path(ctx)
    if not os.path.exists(path):
        raise ForgeError("not_found", "schema has not been initialized")
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    return int(data["version"])


def write_schema_version(ctx, version):
    os.makedirs(ctx.data_dir, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".schema-", dir=ctx.data_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"version": str(version)}, fh)
        os.replace(tmp, schema_path(ctx))
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def cmd_schema_init(ctx, args):
    if args:
        raise ForgeError("validation_error", "init takes no arguments")
    if os.path.exists(schema_path(ctx)):
        raise ForgeError("conflict", "schema already exists")
    write_schema_version(ctx, SCHEMA_HEAD)
    return {"status": "created"}


def cmd_schema_version(ctx, args):
    if args:
        raise ForgeError("validation_error", "version takes no arguments")
    return {"version": str(read_schema_version(ctx))}


def cmd_schema_upgrade(ctx, args):
    if args:
        raise ForgeError("validation_error", "upgrade takes no arguments")
    version = read_schema_version(ctx)
    if version >= SCHEMA_HEAD:
        return {"status": "up_to_date", "version": str(version)}
    write_schema_version(ctx, SCHEMA_HEAD)
    return {"status": "upgraded", "version": str(SCHEMA_HEAD)}


SCHEMA_COMMANDS = {
    "init": cmd_schema_init,
    "version": cmd_schema_version,
    "upgrade": cmd_schema_upgrade,
}

ADMIN_RESOURCES = {"check": CHECK_COMMANDS, "schema": SCHEMA_COMMANDS}


def run(ctx, rest):
    data_dir = ctx.data_dir
    all_resources = dict(RESOURCES, **ADMIN_RESOURCES)
    if not rest or rest[0] not in all_resources:
        raise ForgeError(
            "validation_error",
            f"expected resource: one of {', '.join(sorted(all_resources))}",
        )
    commands = all_resources[rest[0]]
    if len(rest) < 2 or rest[1] not in commands:
        raise ForgeError(
            "validation_error",
            f"expected command: one of {', '.join(sorted(commands))}",
        )
    if rest[0] in ADMIN_RESOURCES:
        return commands[rest[1]](ctx, rest[2:])
    if (rest[0], rest[1]) in PROTECTED_OPERATIONS:
        check_access(ctx, f"{rest[0]}:{rest[1]}")
    if rest[0] == "blueprint":
        return commands[rest[1]](Store(data_dir, "blueprints"), rest[2:])
    if rest[0] in ("unit", "ledger"):
        return commands[rest[1]](Store(data_dir, "units"), rest[2:])
    stores = {
        "blueprint": Store(data_dir, "blueprints"),
        "allocation": Store(data_dir, "allocations"),
        "unit": Store(data_dir, "units"),
        "module": Store(data_dir, "modules"),
        "tag": Store(data_dir, "tags"),
    }
    return commands[rest[1]](stores, rest[2:])


COLLECTION_KEYS = {
    "blueprint": "blueprints",
    "allocation": "allocations",
    "unit": "units",
    "module": "modules",
    "tag": "tags",
    "ledger": "capabilities",
}


def parse_revision(value):
    if value == "latest":
        return MAX_REVISION
    m = REVISION_RE.fullmatch(value)
    if m is None or not value.isascii():
        raise ForgeError(
            "parse_error",
            f"invalid revision {value!r}: expected <major>.<minor> or 'latest'",
        )
    rev = (int(m.group(1)), int(m.group(2)))
    if not (MIN_REVISION <= rev <= MAX_REVISION):
        raise ForgeError(
            "unsupported_revision",
            f"revision {fmt_revision(rev)} is not supported "
            f"(supported: {fmt_revision(MIN_REVISION)} to {fmt_revision(MAX_REVISION)})",
        )
    return rev


def extract_revision(argv):
    """Remove every --revision occurrence from argv; return (raw value or None, rest)."""
    value = None
    rest = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--revision":
            if i + 1 >= len(argv):
                raise ForgeError("parse_error", "--revision requires a value")
            value = argv[i + 1]
            i += 2
            continue
        if arg.startswith("--revision="):
            value = arg[len("--revision="):]
            i += 1
            continue
        rest.append(arg)
        i += 1
    return value, rest


def is_version_command(argv):
    _, rest = peek_global(argv)
    return bool(rest) and rest[0] == "version"


def present_allocation(a):
    a = dict(a)
    if CURRENT_REVISION >= (1, 1):
        a["tenant_id"] = a.get("tenant_id")
    else:
        a.pop("tenant_id", None)
    return a


def envelope(rest, result):
    resource = rest[0]
    if resource == "allocation":
        if isinstance(result, list):
            result = [present_allocation(a) for a in result]
        elif isinstance(result, dict) and "uuid" in result:
            result = present_allocation(result)
    rev = fmt_revision(CURRENT_REVISION)
    if isinstance(result, list):
        return {"revision": rev, COLLECTION_KEYS[resource]: result}
    out = {"revision": rev}
    out.update(result)
    return out


def main(argv=None):
    global CURRENT_REVISION
    argv = sys.argv[1:] if argv is None else argv
    CURRENT_REVISION = MIN_REVISION
    version = False
    try:
        raw_rev, argv = extract_revision(argv)
    except ForgeError as err:
        emit({"revision": fmt_revision(MIN_REVISION), "error": err.category,
              "detail": err.detail})
        return 1
    # Startup configuration (before revision negotiation): errors carry no revision.
    config = {}
    early_opts, _ = peek_global(argv)
    try:
        if early_opts.get("config"):
            config = load_config(early_opts["config"])
            validate_config(config, early_opts.get("data-dir"))
    except ForgeError as err:
        emit({"error": err.category, "detail": err.detail})
        return 1
    try:
        version = is_version_command(argv)
        if raw_rev is not None:
            CURRENT_REVISION = parse_revision(raw_rev)
    except ForgeError as err:
        emit({"revision": fmt_revision(MIN_REVISION), "error": err.category,
              "detail": err.detail})
        return 1
    if version:
        emit({
            "max_revision": fmt_revision(MAX_REVISION),
            "min_revision": fmt_revision(MIN_REVISION),
        })
        return 0
    try:
        opts, rest = parse_global(argv)
        if "scope" in opts and opts["scope"] not in SCOPES:
            raise ForgeError(
                "validation_error",
                f"invalid scope {opts['scope']!r}: expected one of {', '.join(SCOPES)}",
            )
        ctx = Context(opts, config)
        result = run(ctx, rest)
    except ForgeError as err:
        emit({
            "revision": fmt_revision(CURRENT_REVISION),
            "error": err.category,
            "detail": err.detail,
        })
        return 1
    emit(envelope(rest, result))
    if rest[0] == "check" and result.get("status") != "pass":
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
