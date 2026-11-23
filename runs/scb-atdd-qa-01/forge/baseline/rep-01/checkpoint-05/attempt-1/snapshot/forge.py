#!/usr/bin/env python3
"""Forge: blueprint management CLI."""
import json
import os
import sys
import tempfile
import uuid as uuidlib
from datetime import datetime, timezone

STORE_FILE = "blueprints.json"
ALLOC_FILE = "allocations.json"
MULTIPLY_CAPABILITY = "category=TYPE_A"
RS_KEYS = ("resource_type", "resource_count", "capabilities")


class ForgeError(Exception):
    def __init__(self, category, detail):
        super().__init__(detail)
        self.category = category
        self.detail = detail


def emit(obj):
    sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\n")
    sys.stdout.flush()


# ---------------------------------------------------------------- storage

def load(data_dir):
    path = os.path.join(data_dir, STORE_FILE)
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        content = f.read()
    if not content.strip():
        return []
    data = json.loads(content)
    if isinstance(data, dict):
        if isinstance(data.get("blueprints"), list):
            data = data["blueprints"]
        else:
            data = [v for v in data.values() if isinstance(v, dict)]
    if not isinstance(data, list):
        return []
    return [bp for bp in data if isinstance(bp, dict)]


def save(data_dir, blueprints, store_file=STORE_FILE):
    os.makedirs(data_dir, exist_ok=True)
    path = os.path.join(data_dir, store_file)
    fd, tmp = tempfile.mkstemp(dir=data_dir, prefix="." + store_file + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(blueprints, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


# ---------------------------------------------------------------- validation

def type_name(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, int):
        return "integer"
    if isinstance(v, float):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    if isinstance(v, dict):
        return "object"
    return type(v).__name__


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def validate_blueprint(doc):
    errors = []
    if not isinstance(doc, dict):
        return ["input must be a JSON object, got %s" % type_name(doc)]

    if "name" not in doc:
        errors.append("name is required (name must be a non-empty string)")
    elif not isinstance(doc["name"], str):
        errors.append("name must be a non-empty string, got %s" % type_name(doc["name"]))
    elif doc["name"] == "":
        errors.append("name must be a non-empty string")

    if "requirement_sets" not in doc:
        errors.append("requirement_sets is required (requirement_sets must be a non-empty array)")
    else:
        rss = doc["requirement_sets"]
        if not isinstance(rss, list):
            errors.append("requirement_sets must be a non-empty array, got %s" % type_name(rss))
        elif len(rss) == 0:
            errors.append("requirement_sets must be a non-empty array")
        else:
            for i, rs in enumerate(rss):
                errors.extend(validate_rs(i, rs))
    return errors


def validate_rs(i, rs):
    p = "requirement_sets[%d]" % i
    if not isinstance(rs, dict):
        return ["%s must be an object, got %s" % (p, type_name(rs))]
    errors = []
    for key in rs:
        if key not in RS_KEYS:
            errors.append("%s.%s is an unsupported key (unsupported key: %s)" % (p, key, key))

    if "resource_type" not in rs:
        errors.append("%s.resource_type is required (resource_type must be a string)" % p)
    elif not isinstance(rs["resource_type"], str):
        errors.append("%s.resource_type must be a string, got %s"
                      % (p, type_name(rs["resource_type"])))

    if "resource_count" not in rs:
        errors.append("%s.resource_count is required (resource_count must be a positive integer)" % p)
    else:
        rc = rs["resource_count"]
        if not is_int(rc):
            errors.append("%s.resource_count must be a positive integer, got %s"
                          % (p, type_name(rc)))
        elif rc < 1:
            errors.append("%s.resource_count must be a positive integer (>= 1), got %d"
                          % (p, rc))

    if "capabilities" in rs:
        caps = rs["capabilities"]
        if not isinstance(caps, list):
            errors.append("%s.capabilities must be an array of strings, got %s"
                          % (p, type_name(caps)))
        else:
            for j, c in enumerate(caps):
                if not isinstance(c, str):
                    errors.append("%s.capabilities[%d] must be a string (capabilities must be an array of strings), got %s"
                                  % (p, j, type_name(c)))
    return errors


# ---------------------------------------------------------------- commands

def sort_key(bp):
    return (bp["created_at"], bp["name"], bp["uuid"])


def cmd_create(data_dir, args):
    if args:
        raise ForgeError("validation_error", "create takes no arguments")
    raw = sys.stdin.read()
    try:
        doc = json.loads(raw)
    except (ValueError, TypeError) as e:
        raise ForgeError("validation_error", "invalid JSON input: %s" % e)
    errors = validate_blueprint(doc)
    if errors:
        raise ForgeError("validation_error", "; ".join(errors))

    blueprints = load(data_dir)
    name = doc["name"]
    for bp in blueprints:
        if bp["name"] == name:
            raise ForgeError("conflict", "blueprint with name '%s' already exists" % name)

    rsets = []
    for rs in doc["requirement_sets"]:
        out = {}
        for key in RS_KEYS:
            if key in rs:
                out[key] = list(rs[key]) if key == "capabilities" else rs[key]
        rsets.append(out)

    bp = {
        "uuid": str(uuidlib.uuid4()),
        "name": name,
        "requirement_sets": rsets,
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
        raise ForgeError("validation_error", "usage: blueprint get <uuid>")
    ident = args[0]
    for bp in load(data_dir):
        if bp["uuid"] == ident:
            return bp
    raise ForgeError("not_found", "blueprint '%s' not found" % ident)


def cmd_delete(data_dir, args):
    names_arg = None
    rest = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--names":
            if i + 1 >= len(args):
                raise ForgeError("validation_error", "--names requires a value")
            names_arg = args[i + 1]
            i += 2
            continue
        if a.startswith("--names="):
            names_arg = a[len("--names="):]
            i += 1
            continue
        rest.append(a)
        i += 1

    blueprints = load(data_dir)

    if names_arg is not None:
        if rest:
            raise ForgeError("validation_error",
                             "cannot combine a uuid with --names")
        names = names_arg.split(",")
        existing = {bp["name"] for bp in blueprints}
        unresolved = []
        for n in names:
            if n not in existing and n not in unresolved:
                unresolved.append(n)
        if unresolved:
            raise ForgeError("not_found", "blueprints not found for names: %s"
                             % json.dumps(unresolved))
        targets = set(names)
        remaining = [bp for bp in blueprints if bp["name"] not in targets]
        count = len(blueprints) - len(remaining)
        save(data_dir, remaining)
        return {"deleted": count}

    if len(rest) != 1:
        raise ForgeError("validation_error",
                         "usage: blueprint delete <uuid> | --names <n1,n2,...>")
    ident = rest[0]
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

def load_allocations(data_dir):
    path = os.path.join(data_dir, ALLOC_FILE)
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        content = f.read()
    if not content.strip():
        return []
    data = json.loads(content)
    if not isinstance(data, list):
        return []
    return [a for a in data if isinstance(a, dict)]


def alloc_sort_key(a):
    return (a.get("created_at", ""), a.get("uuid", ""))


def cmd_alloc_create(data_dir, args):
    if args:
        raise ForgeError("validation_error", "allocation create takes no arguments")
    raw = sys.stdin.read()
    try:
        doc = json.loads(raw)
    except (ValueError, TypeError) as e:
        raise ForgeError("validation_error", "invalid JSON input: %s" % e)
    if not isinstance(doc, dict):
        raise ForgeError("validation_error",
                         "input must be a JSON object, got %s" % type_name(doc))
    if "blueprint_name" not in doc:
        raise ForgeError("validation_error",
                         "blueprint_name is required (blueprint_name must be a non-empty string)")
    name = doc["blueprint_name"]
    if not isinstance(name, str):
        raise ForgeError("validation_error",
                         "blueprint_name must be a non-empty string, got %s" % type_name(name))
    if name == "":
        raise ForgeError("validation_error", "blueprint_name must be a non-empty string")

    bp = None
    for b in load(data_dir):
        if b.get("name") == name:
            bp = b
            break
    if bp is None:
        raise ForgeError("not_found", "blueprint '%s' not found" % name)

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    created = []
    for idx, rs in enumerate(bp.get("requirement_sets") or []):
        caps = rs.get("capabilities") if isinstance(rs, dict) else None
        n = 2 if isinstance(caps, list) and MULTIPLY_CAPABILITY in caps else 1
        for _ in range(n):
            created.append({
                "uuid": str(uuidlib.uuid4()),
                "blueprint_name": name,
                "requirement_set_index": idx,
                "binding_status": "unbound",
                "assignment_id": None,
                "created_at": now,
            })
    allocs = load_allocations(data_dir)
    allocs.extend(created)
    save(data_dir, allocs, ALLOC_FILE)
    return created


def cmd_alloc_list(data_dir, args):
    filters = {}
    i = 0
    while i < len(args):
        a = args[i]
        matched = False
        for flag, field in (("--assignment", "assignment_id"), ("--status", "binding_status")):
            if a == flag:
                if i + 1 >= len(args):
                    raise ForgeError("validation_error", "%s requires a value" % flag)
                filters[field] = args[i + 1]
                i += 2
                matched = True
                break
            if a.startswith(flag + "="):
                filters[field] = a[len(flag) + 1:]
                i += 1
                matched = True
                break
        if not matched:
            raise ForgeError("validation_error", "unexpected argument: %s" % a)
    result = [a for a in load_allocations(data_dir)
              if all(a.get(k) == v for k, v in filters.items())]
    return sorted(result, key=alloc_sort_key)


def cmd_alloc_get(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", "usage: allocation get <uuid>")
    ident = args[0]
    for a in load_allocations(data_dir):
        if a.get("uuid") == ident:
            return a
    raise ForgeError("not_found", "allocation '%s' not found" % ident)


def cmd_alloc_bind(data_dir, args):
    if args:
        raise ForgeError("validation_error", "allocation bind takes no arguments")
    raw = sys.stdin.read()
    try:
        doc = json.loads(raw)
    except (ValueError, TypeError) as e:
        raise ForgeError("validation_error", "invalid JSON input: %s" % e)
    if not isinstance(doc, dict):
        raise ForgeError("validation_error",
                         "input must be a JSON object, got %s" % type_name(doc))
    errors = []
    target = doc.get("assignment_id")
    if "assignment_id" not in doc or target is None:
        errors.append("assignment_id is required")
    elif not isinstance(target, str) or target == "":
        errors.append("assignment_id must be a non-empty string, got %s" % type_name(target))
    ops = doc.get("allocations")
    if "allocations" not in doc or ops is None:
        errors.append("allocations is required")
    elif not isinstance(ops, dict):
        errors.append("allocations must be an object, got %s" % type_name(ops))
    elif len(ops) == 0:
        errors.append("allocations must contain at least one entry")
    if errors:
        raise ForgeError("validation_error", "; ".join(errors))

    bad = [k for k, v in ops.items() if v not in ("add", "remove") or not isinstance(v, str)]
    if bad:
        parts = ["%s: %s" % (k, v if isinstance(v, str) else json.dumps(v)) for k, v in
                 ((k, ops[k]) for k in bad)]
        raise ForgeError("invalid_operation",
                         "invalid operation %s; expected 'add' or 'remove'"
                         % ", ".join(parts))

    allocs = load_allocations(data_dir)
    by_id = {a.get("uuid"): a for a in allocs}
    missing = [k for k in ops if k not in by_id]
    if missing:
        raise ForgeError("not_found", "allocations not found: %s" % json.dumps(missing))

    if any(v == "add" for v in ops.values()):
        if any(a.get("assignment_id") == target and a.get("binding_status") == "bound"
               for a in allocs):
            raise ForgeError("duplicate_assignment",
                             "assignment '%s' already has bound allocations" % target)

    changed = False
    for k, op in ops.items():
        a = by_id[k]
        if op == "add":
            a["binding_status"] = "bound"
            a["assignment_id"] = target
            changed = True
        else:
            if a.get("binding_status") == "unbound" and a.get("assignment_id") is None:
                continue
            a["binding_status"] = "unbound"
            a["assignment_id"] = None
            changed = True
    if changed:
        save(data_dir, allocs, ALLOC_FILE)
    return {"status": "accepted"}


def cmd_alloc_delete(data_dir, args):
    opts = {}
    i = 0
    while i < len(args):
        a = args[i]
        matched = False
        for flag in ("--assignment", "--ids"):
            if a == flag:
                if i + 1 >= len(args):
                    raise ForgeError("validation_error", "%s requires a value" % flag)
                if flag in opts:
                    raise ForgeError("validation_error", "%s specified more than once" % flag)
                opts[flag] = args[i + 1]
                i += 2
                matched = True
                break
            if a.startswith(flag + "="):
                if flag in opts:
                    raise ForgeError("validation_error", "%s specified more than once" % flag)
                opts[flag] = a[len(flag) + 1:]
                i += 1
                matched = True
                break
        if not matched:
            raise ForgeError("validation_error", "unexpected argument: %s" % a)
    if len(opts) != 1:
        raise ForgeError("validation_error",
                         "exactly one of --assignment or --ids must be provided")

    allocs = load_allocations(data_dir)
    if "--assignment" in opts:
        target = opts["--assignment"]
        remaining = [a for a in allocs if a.get("assignment_id") != target]
    else:
        ids = opts["--ids"].split(",")
        existing = {a.get("uuid") for a in allocs}
        unresolved = []
        for x in ids:
            if x not in existing and x not in unresolved:
                unresolved.append(x)
        if unresolved:
            raise ForgeError("not_found", "allocations not found: %s" % json.dumps(unresolved))
        targets = set(ids)
        remaining = [a for a in allocs if a.get("uuid") not in targets]
    count = len(allocs) - len(remaining)
    if count:
        save(data_dir, remaining, ALLOC_FILE)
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
UNIT_STR_FIELDS = ("category", "manufacturer", "host")
UNIT_SYSTEM_FIELDS = ("uuid", "status", "module_uuids", "created_at")


def load_units(data_dir):
    path = os.path.join(data_dir, UNIT_FILE)
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        content = f.read()
    if not content.strip():
        return []
    data = json.loads(content)
    if not isinstance(data, list):
        return []
    return [u for u in data if isinstance(u, dict)]


def unit_sort_key(u):
    return (str(u.get("host", "")), str(u.get("category", "")),
            str(u.get("created_at", "")), str(u.get("uuid", "")))


def unit_view(u):
    out = dict(u)
    out["module_uuids"] = sorted(out.get("module_uuids") or [])
    caps = out.get("capabilities")
    out["capabilities"] = sorted(set(c for c in caps if isinstance(c, str))) \
        if isinstance(caps, list) else []
    cap = out.get("capacity")
    if out.get("status") == "inactive":
        out["reserved_capacity"] = cap if is_int(cap) else 0
    else:
        out["reserved_capacity"] = 0
    return out


def cmd_unit_create(data_dir, args):
    if args:
        raise ForgeError("validation_error", "unit create takes no arguments")
    raw = sys.stdin.read()
    try:
        doc = json.loads(raw)
    except (ValueError, TypeError) as e:
        raise ForgeError("validation_error", "invalid JSON input: %s" % e)
    if not isinstance(doc, dict):
        raise ForgeError("validation_error",
                         "input must be a JSON object, got %s" % type_name(doc))
    errors = []
    for f in UNIT_STR_FIELDS:
        if f not in doc:
            errors.append("%s is required (%s must be a non-empty string)" % (f, f))
        elif not isinstance(doc[f], str):
            errors.append("%s must be a non-empty string, got %s" % (f, type_name(doc[f])))
        elif doc[f] == "":
            errors.append("%s must be a non-empty string" % f)
    if "capacity" not in doc:
        errors.append("capacity is required (capacity must be a non-negative integer)")
    elif not is_int(doc["capacity"]):
        errors.append("capacity must be a non-negative integer, got %s"
                      % type_name(doc["capacity"]))
    elif doc["capacity"] < 0:
        errors.append("capacity must be a non-negative integer, got %d" % doc["capacity"])
    if "parent_uuid" in doc:
        p = doc["parent_uuid"]
        if not isinstance(p, str):
            errors.append("parent_uuid must be a non-empty string, got %s" % type_name(p))
        elif p == "":
            errors.append("parent_uuid must be a non-empty string")
    if "capabilities" in doc:
        caps = doc["capabilities"]
        if not isinstance(caps, list):
            errors.append("capabilities must be an array of strings, got %s"
                          % type_name(caps))
        else:
            for j, c in enumerate(caps):
                if not isinstance(c, str):
                    errors.append("capabilities[%d] must be a string (capabilities must be an array of strings), got %s"
                                  % (j, type_name(c)))
    for f in UNIT_SYSTEM_FIELDS:
        if f in doc:
            errors.append("%s is system-assigned and must not be provided" % f)
    if errors:
        raise ForgeError("validation_error", "; ".join(errors))

    units = load_units(data_dir)
    parent = doc.get("parent_uuid")
    if parent is not None and not any(u.get("uuid") == parent for u in units):
        raise ForgeError("not_found", "parent unit '%s' not found" % parent)

    unit = {
        "uuid": str(uuidlib.uuid4()),
        "category": doc["category"],
        "manufacturer": doc["manufacturer"],
        "host": doc["host"],
        "status": "active",
        "parent_uuid": parent,
        "module_uuids": [],
        "capacity": doc["capacity"],
        "capabilities": sorted(set(doc.get("capabilities") or [])),
        "reserved_capacity": 0,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    units.append(unit)
    save(data_dir, units, UNIT_FILE)
    return unit_view(unit)


_MISSING = object()


def unit_matches(u, field, value):
    v = u.get(field, _MISSING)
    if v is _MISSING:
        return False
    if v is None:
        return value == "null"
    if isinstance(v, bool):
        return value == ("true" if v else "false")
    if isinstance(v, int):
        return str(v) == value
    if isinstance(v, str):
        return v == value
    return False


def cmd_unit_list(data_dir, args):
    filters = []
    named = ("--category", "--manufacturer", "--host", "--filter")
    i = 0
    while i < len(args):
        a = args[i]
        flag = val = None
        for fl in named:
            if a == fl:
                if i + 1 >= len(args):
                    raise ForgeError("validation_error", "%s requires a value" % fl)
                flag, val = fl, args[i + 1]
                i += 2
                break
            if a.startswith(fl + "="):
                flag, val = fl, a[len(fl) + 1:]
                i += 1
                break
        if flag is None:
            raise ForgeError("validation_error", "unexpected argument: %s" % a)
        if flag == "--filter":
            if "=" not in val:
                raise ForgeError("validation_error",
                                 "invalid filter '%s': expected key=value" % val)
            k, v = val.split("=", 1)
            filters.append((k, v))
        else:
            filters.append((flag[2:], val))
    result = [v for v in (unit_view(u) for u in load_units(data_dir))
              if all(unit_matches(v, k, val) for k, val in filters)]
    return sorted(result, key=unit_sort_key)


def cmd_unit_get(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", "usage: unit get <uuid>")
    ident = args[0]
    for u in load_units(data_dir):
        if u.get("uuid") == ident:
            return unit_view(u)
    raise ForgeError("not_found", "unit '%s' not found" % ident)


def _unit_transition(data_dir, args, action, from_status, to_status):
    if len(args) != 1:
        raise ForgeError("validation_error", "usage: unit %s <uuid>" % action)
    ident = args[0]
    units = load_units(data_dir)
    for u in units:
        if u.get("uuid") == ident:
            break
    else:
        raise ForgeError("not_found", "unit '%s' not found" % ident)
    current = u.get("status")
    if current != from_status:
        raise ForgeError("invalid_transition",
                         "cannot %s unit '%s': status is '%s', expected '%s'"
                         % (action, ident, current, from_status))
    u["status"] = to_status
    cap = u.get("capacity")
    u["reserved_capacity"] = (cap if is_int(cap) else 0) if to_status == "inactive" else 0
    if not isinstance(u.get("capabilities"), list):
        u["capabilities"] = []
    save(data_dir, units, UNIT_FILE)
    return unit_view(u)


def cmd_unit_activate(data_dir, args):
    return _unit_transition(data_dir, args, "activate", "inactive", "active")


def cmd_unit_deactivate(data_dir, args):
    return _unit_transition(data_dir, args, "deactivate", "active", "inactive")


def cmd_ledger_capabilities(data_dir, args):
    if args:
        raise ForgeError("validation_error", "ledger capabilities takes no arguments")
    caps = set()
    for u in load_units(data_dir):
        if u.get("status") == "active":
            caps.update(unit_view(u)["capabilities"])
    return sorted(caps)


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
            raise ForgeError("validation_error",
                             "usage: forge.py --data-dir <path> {blueprint|allocation|unit|ledger} <command>")
        group = GROUPS[rest[0]]
        if len(rest) < 2 or rest[1] not in group:
            raise ForgeError("validation_error",
                             "unknown command; expected one of: %s" % ", ".join(group))
        result = group[rest[1]](data_dir, rest[2:])
    except ForgeError as e:
        emit({"error": e.category, "detail": e.detail})
        return 1
    emit(result)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
