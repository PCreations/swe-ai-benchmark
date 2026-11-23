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
ALLOC_FILE = "allocations.json"
MULTIPLY_CAPABILITY = "category=TYPE_A"
RS_KEYS = ("resource_type", "resource_count", "capabilities")


MIN_REVISION = (1, 0)
MAX_REVISION = (1, 2)
REVISION = MIN_REVISION
REVISION_RE = re.compile(r"^([0-9]+)\.([0-9]+)$")


def rev_str(r):
    return "%d.%d" % r


def require_revision(minimum, feature):
    if REVISION < minimum:
        raise ForgeError("revision_too_low",
                         "%s requires revision %s or higher (negotiated revision %s)"
                         % (feature, rev_str(minimum), rev_str(REVISION)))


def parse_revision(value):
    if value is None:
        raise ForgeError("parse_error", "--revision requires a value")
    if value == "latest":
        return MAX_REVISION
    m = REVISION_RE.fullmatch(value)
    if not m:
        raise ForgeError("parse_error",
                         "invalid revision '%s' (expected <major>.<minor>)" % value)
    r = (int(m.group(1)), int(m.group(2)))
    if not (MIN_REVISION <= r <= MAX_REVISION) or r[0] != 1:
        raise ForgeError("unsupported_revision",
                         "revision '%s' is not supported (supported range is %s to %s)"
                         % (value, rev_str(MIN_REVISION), rev_str(MAX_REVISION)))
    return r


class ForgeError(Exception):
    def __init__(self, category, detail):
        super().__init__(detail)
        self.category = category
        self.detail = detail


def emit(obj):
    # Compact JSON: no insignificant whitespace; field order preserved.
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
            json.dump(blueprints, f, separators=(",", ":"))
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
    args, _ = split_ident_args(args)
    if len(args) != 1:
        raise ForgeError("validation_error", "usage: blueprint get <uuid|name>")
    ident = args[0]
    # Only canonical (lowercase) UUIDs use uuid lookup; anything else,
    # including uppercase UUID-shaped strings, is treated as a name.
    if not is_uuid(ident):
        require_revision((1, 2), "blueprint get-by-name")
        for bp in load(data_dir):
            if bp.get("name") == ident:
                return bp
        raise ForgeError("not_found", "blueprint with name %s not found" % ident)
    for bp in load(data_dir):
        if bp["uuid"] == ident:
            return bp
    raise ForgeError("not_found", "blueprint with uuid %s not found" % ident)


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
                             % json.dumps(unresolved, separators=(",", ":")))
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
        raise ForgeError("not_found", "blueprint %s not found" % ident)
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


def alloc_view(a):
    out = dict(a)
    if REVISION >= (1, 1):
        out["tenant_id"] = a.get("tenant_id")
    else:
        out.pop("tenant_id", None)
    return out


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
        raise ForgeError("not_found", "blueprint %s not found" % name)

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
    return [alloc_view(a) for a in created]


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
    return [alloc_view(a) for a in sorted(result, key=alloc_sort_key)]


def cmd_alloc_get(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", "usage: allocation get <uuid>")
    ident = args[0]
    for a in load_allocations(data_dir):
        if a.get("uuid") == ident:
            return alloc_view(a)
    raise ForgeError("not_found", "allocation %s not found" % ident)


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
    has_tenant = "tenant_id" in doc
    if has_tenant:
        require_revision((1, 1), "tenant_id in allocation bind")
    errors = []
    tenant = doc.get("tenant_id")
    if has_tenant and tenant is not None and not isinstance(tenant, str):
        errors.append("tenant_id must be a string, got %s" % type_name(tenant))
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
        raise ForgeError("not_found", "allocations not found: %s" % json.dumps(missing, separators=(",", ":")))

    if any(v == "add" for v in ops.values()):
        if any(a.get("assignment_id") == target and a.get("binding_status") == "bound"
               for a in allocs):
            raise ForgeError("duplicate_assignment",
                             "assignment '%s' already has bound allocations" % target)

    changed = False
    for k, op in ops.items():
        a = by_id[k]
        if has_tenant and a.get("tenant_id") != tenant:
            a["tenant_id"] = tenant
            changed = True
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
            raise ForgeError("not_found", "allocations not found: %s" % json.dumps(unresolved, separators=(",", ":")))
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
    out["capabilities"] = sorted(c for c in caps if isinstance(c, str)) \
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
    if doc.get("parent_uuid") is not None:
        p = doc["parent_uuid"]
        if not isinstance(p, str):
            errors.append("parent_uuid must be a non-empty string, got %s" % type_name(p))
        elif p == "":
            errors.append("parent_uuid must be a non-empty string")
    if doc.get("capabilities") is not None:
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
        raise ForgeError("not_found", "parent unit %s not found" % parent)

    unit = {
        "uuid": str(uuidlib.uuid4()),
        "category": doc["category"],
        "manufacturer": doc["manufacturer"],
        "host": doc["host"],
        "status": "active",
        "parent_uuid": parent,
        "module_uuids": [],
        "capacity": doc["capacity"],
        "capabilities": sorted(doc.get("capabilities") or []),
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
    args, _ = split_ident_args(args)
    if len(args) != 1:
        raise ForgeError("validation_error", "usage: unit get <uuid>")
    ident = args[0]
    for u in load_units(data_dir):
        if u.get("uuid") == ident:
            return unit_view(u)
    raise ForgeError("not_found", "unit %s not found" % ident)


def _unit_transition(data_dir, args, action, from_status, to_status):
    if len(args) != 1:
        raise ForgeError("validation_error", "usage: unit %s <uuid>" % action)
    ident = args[0]
    units = load_units(data_dir)
    for u in units:
        if u.get("uuid") == ident:
            break
    else:
        raise ForgeError("not_found", "unit %s not found" % ident)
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

# ---------------------------------------------------------------- modules / tags

import re

MODULE_FILE = "modules.json"
TAG_FILE = "tags.json"
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_list(data_dir, fname):
    path = os.path.join(data_dir, fname)
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        content = f.read()
    if not content.strip():
        return []
    data = json.loads(content)
    if isinstance(data, dict):
        key = fname.rsplit(".", 1)[0]
        if isinstance(data.get(key), list):
            data = data[key]
        else:
            data = [v for v in data.values() if isinstance(v, dict)]
    if not isinstance(data, list):
        return []
    return [x for x in data if isinstance(x, dict)]


def read_json_object():
    raw = sys.stdin.read()
    try:
        doc = json.loads(raw)
    except (ValueError, TypeError) as e:
        raise ForgeError("validation_error", "invalid JSON input: %s" % e)
    if not isinstance(doc, dict):
        raise ForgeError("validation_error",
                         "input must be a JSON object, got %s" % type_name(doc))
    return doc


def require_nonempty_str(doc, fields):
    errors = []
    for f in fields:
        if f not in doc or doc[f] is None:
            errors.append("%s is required (%s must be a non-empty string)" % (f, f))
        elif not isinstance(doc[f], str):
            errors.append("%s must be a non-empty string, got %s" % (f, type_name(doc[f])))
        elif doc[f] == "":
            errors.append("%s must be a non-empty string" % f)
    return errors


def is_uuid(v):
    return isinstance(v, str) and UUID_RE.fullmatch(v) is not None


def parse_flags(args, flags):
    """Parse --flag value / --flag=value pairs; returns list of (flag, value)."""
    out = []
    i = 0
    while i < len(args):
        a = args[i]
        found = False
        for fl in flags:
            if a == fl:
                if i + 1 >= len(args):
                    raise ForgeError("validation_error", "%s requires a value" % fl)
                out.append((fl, args[i + 1]))
                i += 2
                found = True
                break
            if a.startswith(fl + "="):
                out.append((fl, a[len(fl) + 1:]))
                i += 1
                found = True
                break
        if not found:
            raise ForgeError("validation_error", "unexpected argument: %s" % a)
    return out


def split_ident_args(args, value_flags=()):
    """Split args into positionals and a dict of recognised --flag values.

    Identifier flags (--uuid/--id) are folded into the positional list so
    that `get <uuid>`, `get --uuid <uuid>` and `get --id=<uuid>` are equivalent.
    """
    flags = ("--uuid", "--id") + tuple(value_flags)
    positionals = []
    opts = {}
    i = 0
    while i < len(args):
        a = args[i]
        matched = False
        for fl in flags:
            if a == fl:
                if i + 1 >= len(args):
                    raise ForgeError("validation_error", "%s requires a value" % fl)
                val = args[i + 1]
                i += 2
                matched = True
            elif a.startswith(fl + "="):
                val = a[len(fl) + 1:]
                i += 1
                matched = True
            if matched:
                if fl in ("--uuid", "--id"):
                    positionals.insert(0, val)
                else:
                    opts.setdefault(fl, val)
                break
        if not matched:
            positionals.append(a)
            i += 1
    return positionals, opts


def module_sort_key(m):
    return (str(m.get("unit_uuid", "")), str(m.get("created_at", "")), str(m.get("uuid", "")))


def module_view(m):
    return {
        "uuid": m.get("uuid"),
        "unit_uuid": m.get("unit_uuid"),
        "component_type": m.get("component_type"),
        "firmware_image": m.get("firmware_image"),
        "created_at": m.get("created_at"),
    }


def cmd_module_create(data_dir, args):
    if args:
        raise ForgeError("validation_error", "module create takes no arguments")
    doc = read_json_object()
    errors = require_nonempty_str(doc, ("unit_uuid", "component_type"))
    if errors:
        raise ForgeError("validation_error", "; ".join(errors))
    img = doc.get("firmware_image")
    if img is not None and not is_uuid(img):
        raise ForgeError("invalid_image",
                         "invalid image %s (firmware_image must be a lowercase UUID in 8-4-4-4-12 hex form)"
                         % (img if isinstance(img, str) else json.dumps(img)))
    units = load_units(data_dir)
    unit = None
    for u in units:
        if u.get("uuid") == doc["unit_uuid"]:
            unit = u
            break
    if unit is None:
        raise ForgeError("not_found", "unit %s not found" % doc["unit_uuid"])
    mod = {
        "uuid": str(uuidlib.uuid4()),
        "unit_uuid": doc["unit_uuid"],
        "component_type": doc["component_type"],
        "firmware_image": img,
        "created_at": _now(),
    }
    modules = load_list(data_dir, MODULE_FILE)
    modules.append(mod)
    save(data_dir, modules, MODULE_FILE)
    mu = unit.get("module_uuids")
    if not isinstance(mu, list):
        mu = []
    mu.append(mod["uuid"])
    unit["module_uuids"] = sorted(mu)
    save(data_dir, units, UNIT_FILE)
    return module_view(mod)


def cmd_module_list(data_dir, args):
    filters = []
    for fl, val in parse_flags(args, ("--unit", "--filter")):
        if fl == "--unit":
            filters.append(("unit_uuid", val))
        else:
            if "=" not in val:
                raise ForgeError("validation_error",
                                 "invalid filter '%s': expected key=value" % val)
            k, v = val.split("=", 1)
            filters.append((k, v))
    result = [v for v in (module_view(m) for m in load_list(data_dir, MODULE_FILE))
              if all(unit_matches(v, k, val) for k, val in filters)]
    return sorted(result, key=module_sort_key)


def cmd_module_get(data_dir, args):
    args, _ = split_ident_args(args)
    if len(args) != 1:
        raise ForgeError("validation_error", "usage: module get <uuid>")
    ident = args[0]
    for m in load_list(data_dir, MODULE_FILE):
        if m.get("uuid") == ident:
            return module_view(m)
    raise ForgeError("not_found", "module %s not found" % ident)


def cmd_module_flash(data_dir, args):
    image = None
    has_image = False
    image_flags = ("--image", "--image-id", "--firmware-image")
    rest = []
    i = 0
    while i < len(args):
        a = args[i]
        hit = False
        for fl in image_flags:
            if a == fl:
                if i + 1 >= len(args):
                    raise ForgeError("invalid_image", "%s requires a value" % fl)
                image, has_image = args[i + 1], True
                i += 2
                hit = True
                break
            if a.startswith(fl + "="):
                image, has_image = a[len(fl) + 1:], True
                i += 1
                hit = True
                break
        if not hit:
            rest.append(a)
            i += 1
    rest, _ = split_ident_args(rest)
    if not has_image and len(rest) == 2:
        # positional form: module flash <uuid> <image_id>
        image, has_image = rest[1], True
        rest = rest[:1]
    if has_image and not is_uuid(image):
        raise ForgeError("invalid_image",
                         "invalid image %s (image must be a lowercase UUID in 8-4-4-4-12 hex form)" % image)
    if len(rest) != 1:
        raise ForgeError("validation_error", "usage: module flash <uuid> --image <image_id>")
    if not has_image:
        raise ForgeError("invalid_image", "--image is required")
    ident = rest[0]
    modules = load_list(data_dir, MODULE_FILE)
    # Image validation (format and existence) takes precedence over module lookup.
    known = {m.get("firmware_image") for m in modules if m.get("firmware_image") is not None}
    img_dir = os.path.join(data_dir, "images")
    if image not in known and not (
            os.path.isdir(img_dir) and any(
                os.path.splitext(e)[0] == image for e in os.listdir(img_dir))):
        raise ForgeError("invalid_image",
                         "invalid image %s: not a stored firmware image; module %s was not flashed"
                         % (image, ident))
    target = None
    for m in modules:
        if m.get("uuid") == ident:
            target = m
            break
    if target is None:
        raise ForgeError("not_found", "module %s not found" % ident)
    target["firmware_image"] = image
    save(data_dir, modules, MODULE_FILE)
    return module_view(target)


def tag_sort_key(t):
    return (str(t.get("module_uuid", "")), str(t.get("key", "")), str(t.get("uuid", "")))


def tag_view(t):
    return {k: t.get(k) for k in ("uuid", "module_uuid", "key", "value", "created_at")}


def cmd_tag_create(data_dir, args):
    if args:
        raise ForgeError("validation_error", "tag create takes no arguments")
    doc = read_json_object()
    errors = require_nonempty_str(doc, ("module_uuid", "key", "value"))
    if errors:
        raise ForgeError("validation_error", "; ".join(errors))
    if not any(m.get("uuid") == doc["module_uuid"]
               for m in load_list(data_dir, MODULE_FILE)):
        raise ForgeError("not_found", "module %s not found" % doc["module_uuid"])
    tags = load_list(data_dir, TAG_FILE)
    for t in tags:
        if t.get("module_uuid") == doc["module_uuid"] and t.get("key") == doc["key"]:
            raise ForgeError("conflict", "tag with key '%s' already exists on module '%s'"
                             % (doc["key"], doc["module_uuid"]))
    tag = {
        "uuid": str(uuidlib.uuid4()),
        "module_uuid": doc["module_uuid"],
        "key": doc["key"],
        "value": doc["value"],
        "created_at": _now(),
    }
    tags.append(tag)
    save(data_dir, tags, TAG_FILE)
    return tag_view(tag)


def cmd_tag_list(data_dir, args):
    filters = []
    for fl, val in parse_flags(args, ("--module", "--key")):
        filters.append(("module_uuid" if fl == "--module" else "key", val))
    result = [t for t in (tag_view(t) for t in load_list(data_dir, TAG_FILE))
              if all(t.get(k) == v for k, v in filters)]
    return sorted(result, key=tag_sort_key)


def _tag_selector(args, action):
    """Resolve tag addressing: <uuid> | <module_uuid> <key> | --module M --key K."""
    pos, opts = split_ident_args(args, ("--module", "--key"))
    if len(pos) == 1 and not opts:
        ident = pos[0]
        return (lambda t: t.get("uuid") == ident), "tag %s not found" % ident
    module = opts.get("--module")
    key = opts.get("--key")
    pos = list(pos)
    if module is None and pos:
        module = pos.pop(0)
    if key is None and pos:
        key = pos.pop(0)
    if pos or module is None or key is None:
        raise ForgeError("validation_error",
                         "usage: tag %s <uuid> | <module_uuid> <key>" % action)
    return ((lambda t: t.get("module_uuid") == module and t.get("key") == key),
            "tag with key %s on module %s not found" % (key, module))


def cmd_tag_get(data_dir, args):
    match, missing = _tag_selector(args, "get")
    for t in load_list(data_dir, TAG_FILE):
        if match(t):
            return tag_view(t)
    raise ForgeError("not_found", missing)


def cmd_tag_delete(data_dir, args):
    match, missing = _tag_selector(args, "delete")
    tags = load_list(data_dir, TAG_FILE)
    remaining = [t for t in tags if not match(t)]
    if len(remaining) == len(tags):
        raise ForgeError("not_found", missing)
    save(data_dir, remaining, TAG_FILE)
    return {"deleted": len(tags) - len(remaining)}


def cmd_tag_update(data_dir, args):
    raise ForgeError("unknown_command", "tag update is not supported")


MODULE_COMMANDS = {
    "create": cmd_module_create,
    "list": cmd_module_list,
    "get": cmd_module_get,
    "flash": cmd_module_flash,
}

TAG_COMMANDS = {
    "create": cmd_tag_create,
    "list": cmd_tag_list,
    "get": cmd_tag_get,
    "delete": cmd_tag_delete,
    "update": cmd_tag_update,
}

# ---------------------------------------------------------------- config / access

class ConfigError(Exception):
    """Configuration error raised before revision negotiation (no revision field)."""

    def __init__(self, detail):
        super().__init__(detail)
        self.detail = detail


def _yaml_scalar(s):
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "'\"":
        return s[1:-1]
    if s in ("", "~", "null", "Null", "NULL"):
        return None
    if s in ("true", "True", "TRUE"):
        return True
    if s in ("false", "False", "FALSE"):
        return False
    if re.fullmatch(r"[-+]?[0-9]+", s):
        return int(s)
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        return [_yaml_scalar(x) for x in inner.split(",")] if inner else []
    if s.startswith("{") and s.endswith("}"):
        return json.loads(s)
    return s


def _fallback_yaml(text):
    """Minimal YAML subset parser used only if PyYAML is unavailable."""
    result = {}
    current = None
    for raw in text.splitlines():
        line = raw.split(" #", 1)[0].rstrip() if not raw.lstrip().startswith("#") else ""
        if not line.strip() or line.strip() == "---":
            continue
        stripped = line.strip()
        if stripped.startswith("- ") or stripped == "-":
            if current is None or not isinstance(result.get(current), list):
                raise ValueError("unexpected list item")
            result[current].append(_yaml_scalar(stripped[1:]))
            continue
        if line[0].isspace() or ":" not in stripped:
            raise ValueError("unsupported YAML construct: %s" % stripped)
        k, v = stripped.split(":", 1)
        k = _yaml_scalar(k)
        if v.strip() == "":
            result[k] = []
            current = k
        else:
            result[k] = _yaml_scalar(v)
            current = None
    for k, v in list(result.items()):
        if v == [] and k is not None:
            pass
    return result


def load_yaml(path):
    with open(path, "r", encoding="utf-8") as f:
        text = f.read()
    try:
        import yaml
    except ImportError:
        return _fallback_yaml(text)
    return yaml.safe_load(text)


def load_config(path):
    if path is None:
        return {}
    if not os.path.isfile(path):
        raise ConfigError("configuration file %s not found" % path)
    try:
        data = load_yaml(path)
    except Exception as e:
        raise ConfigError("configuration file '%s' is not valid YAML: %s" % (path, e))
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError("configuration file '%s' must contain a mapping" % path)
    return data


def resolve_rules_file(cli_value, config, config_path):
    cfg_value = None
    if "rules_file" in config:
        v = config["rules_file"]
        if not isinstance(v, str) or v.strip() == "":
            raise ConfigError("rules_file must be a non-empty string path, got %s"
                              % (type_name(v) if not isinstance(v, str) else "empty string"))
        cfg_value = v
        if not os.path.isabs(v) and not os.path.exists(v) and config_path:
            alt = os.path.join(os.path.dirname(os.path.abspath(config_path)), v)
            if os.path.exists(alt):
                cfg_value = alt
    if cli_value is not None:
        return cli_value
    return cfg_value


def validate_plugins(config, data_dir):
    if "enabled_plugins" not in config:
        return
    plugins = config["enabled_plugins"]
    if plugins is None:
        return
    if not isinstance(plugins, list) or not all(isinstance(p, str) for p in plugins):
        raise ConfigError("enabled_plugins must be a list of strings")
    for p in plugins:
        ok = (data_dir and p not in ("", ".", "..") and "/" not in p and os.sep not in p
              and os.path.isdir(os.path.join(data_dir, "plugins", p)))
        if not ok:
            raise ConfigError("plugin '%s' is not registered" % p)


PROTECTED = {("blueprint", "create"): "blueprint:create",
             ("blueprint", "delete"): "blueprint:delete"}


def load_rules(path):
    if not os.path.isfile(path):
        raise ForgeError("configuration_error", "rules file %s not found" % path)
    try:
        data = load_yaml(path)
    except Exception as e:
        raise ForgeError("configuration_error", "rules file '%s' is not valid YAML: %s" % (path, e))
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ForgeError("configuration_error", "rules file '%s' must contain a mapping" % path)
    return data


def check_access(op, ctx):
    if ctx["scope"] == "system":
        raise ForgeError("forbidden", "system scope is not permitted for %s" % op)
    path = ctx["rules_file"]
    if path is None:
        return
    rules = load_rules(path)
    if op not in rules:
        return
    required = rules[op]
    role = ctx["role"]
    if role is None:
        raise ForgeError("forbidden", "%s requires role '%s' but no role was provided"
                         % (op, required))
    if not isinstance(required, str) or role != required:
        raise ForgeError("forbidden", "%s requires role '%s' (caller role '%s')"
                         % (op, required, role))


# ---------------------------------------------------------------- readiness

def check_rules_file_format(path):
    if path is None:
        return "pass", "no rules file configured"
    if not os.path.isfile(path):
        return "fail", "rules file '%s' does not exist" % path
    ext = os.path.splitext(path)[1].lower()
    if ext == ".json":
        return "fail", "rules file '%s' is JSON; YAML format is required" % path
    if ext in (".yaml", ".yml"):
        return "pass", "rules file '%s' is YAML" % path
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
    except OSError as e:
        return "fail", "rules file '%s' could not be read: %s" % (path, e)
    stripped = content.lstrip()
    if stripped.startswith("{"):
        return "fail", "rules file '%s' appears to be JSON; YAML format is required" % path
    return "fail", "rules file '%s' format could not be determined as YAML" % path


def cmd_check_readiness(data_dir, args, ctx):
    if args:
        raise ForgeError("validation_error", "check readiness takes no arguments")
    result, detail = check_rules_file_format(ctx["rules_file"])
    checks = [{"detail": detail, "name": "rules_file_format", "result": result}]
    status = "pass" if all(c["result"] == "pass" for c in checks) else "fail"
    return {"status": status, "checks": checks}


# ---------------------------------------------------------------- schema

SCHEMA_FILE = "schema.json"
SCHEMA_HEAD = 1


def _schema_path(data_dir):
    return os.path.join(data_dir, SCHEMA_FILE)


def read_schema_version(data_dir):
    path = _schema_path(data_dir)
    if not os.path.exists(path):
        raise ForgeError("not_found", "schema has not been initialized")
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.loads(f.read() or "{}")
    except ValueError:
        data = {}
    v = data.get("version") if isinstance(data, dict) else data
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return 0


def write_schema(data_dir, version):
    os.makedirs(data_dir, exist_ok=True)
    path = _schema_path(data_dir)
    fd, tmp = tempfile.mkstemp(dir=data_dir, prefix="." + SCHEMA_FILE + ".", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"version": str(version)}, f, separators=(",", ":"))
    os.replace(tmp, path)


def cmd_schema_init(data_dir, args):
    if args:
        raise ForgeError("validation_error", "schema init takes no arguments")
    if os.path.exists(_schema_path(data_dir)):
        raise ForgeError("conflict", "schema already exists")
    write_schema(data_dir, SCHEMA_HEAD)
    return {"status": "created"}


def cmd_schema_version(data_dir, args):
    if args:
        raise ForgeError("validation_error", "schema version takes no arguments")
    v = read_schema_version(data_dir)
    return {"version": str(max(v, 1))}


def cmd_schema_upgrade(data_dir, args):
    if args:
        raise ForgeError("validation_error", "schema upgrade takes no arguments")
    v = read_schema_version(data_dir)
    if v >= SCHEMA_HEAD:
        return {"status": "up_to_date", "version": str(SCHEMA_HEAD)}
    write_schema(data_dir, SCHEMA_HEAD)
    return {"status": "upgraded", "version": str(SCHEMA_HEAD)}


SCHEMA_COMMANDS = {
    "init": cmd_schema_init,
    "version": cmd_schema_version,
    "upgrade": cmd_schema_upgrade,
}

CHECK_COMMANDS = {
    "readiness": cmd_check_readiness,
}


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


GLOBAL_VALUE_FLAGS = ("--config", "--rules-file", "--role", "--scope")


def parse_argv(argv):
    data_dir = None
    rest = []
    i = 0
    seen_dd = False
    rev_values = []
    opts = {}
    missing = []
    while i < len(argv):
        a = argv[i]
        if a == "--revision":
            if i + 1 >= len(argv):
                rev_values.append(None)
                i += 1
            else:
                rev_values.append(argv[i + 1])
                i += 2
            continue
        if a.startswith("--revision="):
            rev_values.append(a[len("--revision="):])
            i += 1
            continue
        if a == "--":
            # end-of-options marker: everything after is positional
            rest.extend(argv[i + 1:])
            break
        if a == "--data-dir":
            if i + 1 >= len(argv):
                missing.append(a)
                i += 1
                continue
            if not seen_dd:
                data_dir = argv[i + 1]
            seen_dd = True
            i += 2
            continue
        if a.startswith("--data-dir="):
            if not seen_dd:
                data_dir = a[len("--data-dir="):]
            seen_dd = True
            i += 1
            continue
        matched = False
        for fl in GLOBAL_VALUE_FLAGS:
            if a == fl:
                if i + 1 >= len(argv):
                    missing.append(fl)
                    i += 1
                else:
                    opts.setdefault(fl, argv[i + 1])
                    i += 2
                matched = True
                break
            if a.startswith(fl + "="):
                opts.setdefault(fl, a[len(fl) + 1:])
                i += 1
                matched = True
                break
        if matched:
            continue
        rest.append(a)
        i += 1
    if not seen_dd and os.environ.get("FORGE_DATA_DIR"):
        data_dir = os.environ["FORGE_DATA_DIR"]
    return data_dir, rest, rev_values, opts, missing


def negotiate(rev_values):
    global REVISION
    for v in rev_values:
        parse_revision(v)
    if rev_values:
        REVISION = parse_revision(rev_values[0])


COLLECTION_KEYS = {
    "blueprint": "blueprints",
    "allocation": "allocations",
    "unit": "units",
    "module": "modules",
    "tag": "tags",
    "ledger": "capabilities",
}


def main(argv):
    global REVISION
    REVISION = MIN_REVISION
    data_dir, rest, rev_values, opts, missing = parse_argv(argv)
    config_path = opts.get("--config")
    try:
        if "--config" in missing:
            raise ConfigError("--config requires a value")
        config = load_config(config_path)
        rules_file = resolve_rules_file(opts.get("--rules-file"), config, config_path)
        validate_plugins(config, data_dir)
    except ConfigError as e:
        emit({"error": "configuration_error", "detail": e.detail})
        return 1
    ctx = {"rules_file": rules_file, "role": opts.get("--role"),
           "scope": opts.get("--scope", "project")}
    try:
        negotiate(rev_values)
        if missing:
            raise ForgeError("validation_error", "%s requires a value" % missing[0])
        if ctx["scope"] not in ("project", "system"):
            raise ForgeError("validation_error",
                             "invalid scope '%s' (expected 'project' or 'system')" % ctx["scope"])
        if rest and rest[0] == "version":
            if len(rest) > 1:
                raise ForgeError("validation_error", "version takes no arguments")
            emit({"max_revision": rev_str(MAX_REVISION),
                  "min_revision": rev_str(MIN_REVISION)})
            return 0
        if not data_dir and not (rest and rest[0] == "check"):
            raise ForgeError("validation_error", "--data-dir is required")
        if not rest or rest[0] not in GROUPS:
            raise ForgeError("validation_error",
                             "usage: forge.py --data-dir <path> [--revision <rev>] {version|check|schema|blueprint|allocation|unit|ledger|module|tag} <command>")
        group = GROUPS[rest[0]]
        if len(rest) < 2 or rest[1] not in group:
            raise ForgeError("unknown_command" if rest[0] in ("module", "tag") and len(rest) >= 2
                             else "validation_error",
                             "unknown command; expected one of: %s" % ", ".join(c for c in group if not (rest[0] == "tag" and c == "update")))
        if rest[0] == "check":
            result = group[rest[1]](data_dir, rest[2:], ctx)
        else:
            op = PROTECTED.get((rest[0], rest[1]))
            if op:
                check_access(op, ctx)
            result = group[rest[1]](data_dir, rest[2:])
    except ForgeError as e:
        rev = MIN_REVISION if e.category in ("parse_error", "unsupported_revision") else REVISION
        emit({"error": e.category, "detail": e.detail, "revision": rev_str(rev)})
        return 1
    if isinstance(result, list):
        result = {COLLECTION_KEYS[rest[0]]: result, "revision": rev_str(REVISION)}
    else:
        result = dict(result)
        result.pop("revision", None)
        result["revision"] = rev_str(REVISION)
    emit(result)
    if rest[0] == "check" and result.get("status") != "pass":
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
