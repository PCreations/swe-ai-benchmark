#!/usr/bin/env python3
"""Forge: blueprint and allocation management CLI."""
import json
import os
import re
import sys
import tempfile
import uuid as uuidlib
from datetime import datetime, timezone

STORE_FILE = "blueprints.json"
REQ_KEYS = ("resource_type", "resource_count", "capabilities")


def json_err(e):
    return str(e).replace(": ", " at ").replace(", ", " ")


class ForgeError(Exception):
    def __init__(self, error, detail):
        super().__init__(detail)
        self.error = error
        self.detail = detail


def emit(obj, code=0):
    sys.stdout.write(json.dumps(obj, separators=(",", ":"), sort_keys=True) + "\n")
    sys.stdout.flush()
    sys.exit(code)


# ---------------------------------------------------------------- revisions

MIN_REVISION = (1, 0)
MAX_REVISION = (1, 2)
CURRENT_REVISION = MIN_REVISION
REVISION_RE = re.compile(r"^([0-9]+)\.([0-9]+)$")


def fmt_rev(r):
    return "%d.%d" % r


def parse_revision(value):
    if value == "latest":
        return MAX_REVISION
    m = REVISION_RE.fullmatch(value) if isinstance(value, str) else None
    if not m:
        raise ForgeError("parse_error",
                         "invalid revision '%s' (expected format <major>.<minor> "
                         "with non-negative integers)" % value)
    rev = (int(m.group(1)), int(m.group(2)))
    if not (MIN_REVISION <= rev <= MAX_REVISION):
        raise ForgeError("unsupported_revision",
                         "unsupported revision '%s' (supported range is %s to %s)"
                         % (fmt_rev(rev), fmt_rev(MIN_REVISION), fmt_rev(MAX_REVISION)))
    return rev


def require_revision(minimum, feature):
    if CURRENT_REVISION < minimum:
        raise ForgeError("revision_too_low",
                         "%s requires revision %s or higher (negotiated revision %s)"
                         % (feature, fmt_rev(minimum), fmt_rev(CURRENT_REVISION)))


def extract_revision(argv):
    """Remove --revision options from argv; return (revision_tuple, rest)."""
    value = None
    rest = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--revision":
            if i + 1 >= len(argv):
                raise ForgeError("parse_error", "--revision requires a value")
            value = argv[i + 1]
            i += 2
            continue
        if a.startswith("--revision="):
            value = a[len("--revision="):]
            i += 1
            continue
        rest.append(a)
        i += 1
    return (MIN_REVISION if value is None else parse_revision(value)), rest


# ---------------------------------------------------------------- storage

def load(data_dir, store=STORE_FILE, key="blueprints"):
    path = os.path.join(data_dir, store)
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, dict):
        data = data.get(key, [])
    if not isinstance(data, list):
        return []
    return [bp for bp in data if isinstance(bp, dict)]


def save(data_dir, blueprints, store=STORE_FILE):
    os.makedirs(data_dir, exist_ok=True)
    path = os.path.join(data_dir, store)
    fd, tmp = tempfile.mkstemp(dir=data_dir, prefix="." + store + ".", suffix=".tmp")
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


def validate_blueprint(doc):
    errors = []
    if not isinstance(doc, dict):
        return ["input must be a JSON object; got %s" % type_name(doc)]

    if "name" not in doc:
        errors.append("name is required")
    elif not isinstance(doc["name"], str):
        errors.append("name must be a string; got %s" % type_name(doc["name"]))
    elif doc["name"] == "":
        errors.append("name must be a non-empty string")

    if "requirement_sets" not in doc:
        errors.append("requirement_sets is required")
    elif not isinstance(doc["requirement_sets"], list):
        errors.append("requirement_sets must be an array; got %s"
                      % type_name(doc["requirement_sets"]))
    elif len(doc["requirement_sets"]) == 0:
        errors.append("requirement_sets must be a non-empty array")
    else:
        for i, rs in enumerate(doc["requirement_sets"]):
            p = "requirement_sets[%d]" % i
            if not isinstance(rs, dict):
                errors.append("%s must be an object; got %s" % (p, type_name(rs)))
                continue
            for k in rs:
                if k not in REQ_KEYS:
                    errors.append("%s contains unsupported key %s" % (p, k))
            if "resource_type" not in rs:
                errors.append("%s.resource_type is required" % p)
            elif not isinstance(rs["resource_type"], str):
                errors.append("%s.resource_type must be a string; got %s"
                              % (p, type_name(rs["resource_type"])))
            if "resource_count" not in rs:
                errors.append("%s.resource_count is required" % p)
            else:
                rc = rs["resource_count"]
                if isinstance(rc, bool) or not isinstance(rc, int):
                    errors.append("%s.resource_count must be a positive integer; got %s"
                                  % (p, type_name(rc)))
                elif rc < 1:
                    errors.append("%s.resource_count must be a positive integer (>= 1); got %d"
                                  % (p, rc))
            if "capabilities" in rs:
                caps = rs["capabilities"]
                if not isinstance(caps, list):
                    errors.append("%s.capabilities must be an array of strings; got %s"
                                  % (p, type_name(caps)))
                else:
                    for j, c in enumerate(caps):
                        if not isinstance(c, str):
                            errors.append("%s.capabilities[%d] must be a string; got %s"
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
    except (ValueError, RecursionError) as e:
        raise ForgeError("validation_error", "invalid JSON input (%s)" % json_err(e))
    errors = validate_blueprint(doc)
    if errors:
        raise ForgeError("validation_error", "; ".join(errors))

    blueprints = load(data_dir)
    name = doc["name"]
    if any(bp["name"] == name for bp in blueprints):
        raise ForgeError("conflict", "blueprint with name '%s' already exists" % name)

    req_sets = []
    for rs in doc["requirement_sets"]:
        out = {}
        for k in REQ_KEYS:
            if k in rs:
                out[k] = list(rs[k]) if k == "capabilities" else rs[k]
        req_sets.append(out)

    bp = {
        "uuid": str(uuidlib.uuid4()),
        "name": name,
        "requirement_sets": req_sets,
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
        raise ForgeError("validation_error", "get requires exactly one <uuid> argument")
    ident = args[0]
    if UUID_RE.fullmatch(ident):
        for bp in load(data_dir):
            if bp["uuid"] == ident:
                return bp
        raise ForgeError("not_found", not_found_msg("blueprint", ident))
    require_revision((1, 2), "blueprint get-by-name")
    for bp in load(data_dir):
        if bp.get("name") == ident:
            return bp
    raise ForgeError("not_found", "blueprint '%s' not found (no blueprint has name '%s')" % (ident, ident))


def cmd_delete(data_dir, args):
    names_arg = None
    positional = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--names":
            if i + 1 >= len(args):
                raise ForgeError("validation_error", "--names requires a value")
            if names_arg is not None:
                raise ForgeError("validation_error", "--names specified more than once")
            names_arg = args[i + 1]
            i += 2
            continue
        if a.startswith("--names="):
            if names_arg is not None:
                raise ForgeError("validation_error", "--names specified more than once")
            names_arg = a[len("--names="):]
            i += 1
            continue
        positional.append(a)
        i += 1

    blueprints = load(data_dir)

    if names_arg is not None:
        if positional:
            raise ForgeError("validation_error",
                             "cannot combine <uuid> with --names")
        names = names_arg.split(",")
        existing = {bp["name"] for bp in blueprints}
        unresolved = []
        for n in names:
            if n not in existing and n not in unresolved:
                unresolved.append(n)
        if unresolved:
            raise ForgeError("not_found", "blueprints not found for names %s"
                             % ",".join("'%s'" % n for n in unresolved))
        target = set(names)
        remaining = [bp for bp in blueprints if bp["name"] not in target]
        count = len(blueprints) - len(remaining)
        save(data_dir, remaining)
        return {"deleted": count}

    if len(positional) != 1:
        raise ForgeError("validation_error",
                         "delete requires exactly one <uuid> argument or --names")
    ident = positional[0]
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
MULTIPLY_CAP = "category=TYPE_A"


def load_allocs(data_dir):
    return load(data_dir, ALLOC_FILE, "allocations")


def save_allocs(data_dir, allocs):
    save(data_dir, allocs, ALLOC_FILE)


def alloc_view(a):
    a = dict(a)
    if CURRENT_REVISION >= (1, 1):
        a["tenant_id"] = a.get("tenant_id")
    else:
        a.pop("tenant_id", None)
    return a


def cmd_alloc_create(data_dir, args):
    if args:
        raise ForgeError("validation_error", "allocation create takes no arguments")
    raw = sys.stdin.read()
    try:
        doc = json.loads(raw)
    except (ValueError, RecursionError) as e:
        raise ForgeError("validation_error", "invalid JSON input (%s)" % json_err(e))
    if not isinstance(doc, dict):
        raise ForgeError("validation_error",
                         "input must be a JSON object; got %s" % type_name(doc))
    if "blueprint_name" not in doc:
        raise ForgeError("validation_error", "blueprint_name is required")
    name = doc["blueprint_name"]
    if not isinstance(name, str):
        raise ForgeError("validation_error",
                         "blueprint_name must be a string; got %s" % type_name(name))
    if name == "":
        raise ForgeError("validation_error", "blueprint_name must be a non-empty string")

    bp = next((b for b in load(data_dir) if b.get("name") == name), None)
    if bp is None:
        raise ForgeError("not_found", "blueprint with name '%s' not found" % name)

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    created = []
    for idx, rs in enumerate(bp.get("requirement_sets", [])):
        caps = rs.get("capabilities") if isinstance(rs, dict) else None
        n = 2 if isinstance(caps, list) and MULTIPLY_CAP in caps else 1
        for _ in range(n):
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
    return [alloc_view(a) for a in created]


def parse_opts(args, names):
    opts = {}
    i = 0
    while i < len(args):
        a = args[i]
        matched = False
        for n in names:
            flag = "--" + n
            if a == flag:
                if i + 1 >= len(args):
                    raise ForgeError("validation_error", "%s requires a value" % flag)
                val = args[i + 1]
                i += 2
            elif a.startswith(flag + "="):
                val = a[len(flag) + 1:]
                i += 1
            else:
                continue
            if n in opts:
                raise ForgeError("validation_error", "%s specified more than once" % flag)
            opts[n] = val
            matched = True
            break
        if not matched:
            raise ForgeError("validation_error", "unexpected argument %s" % a)
    return opts


def cmd_alloc_list(data_dir, args):
    opts = parse_opts(args, ("assignment", "status"))
    out = load_allocs(data_dir)
    if "assignment" in opts:
        out = [a for a in out if a.get("assignment_id") == opts["assignment"]]
    if "status" in opts:
        out = [a for a in out if a.get("binding_status") == opts["status"]]
    return [alloc_view(a) for a in
            sorted(out, key=lambda a: (a.get("created_at", ""), a.get("uuid", "")))]


def cmd_alloc_get(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", "get requires exactly one <uuid> argument")
    ident = args[0]
    for a in load_allocs(data_dir):
        if a.get("uuid") == ident:
            return alloc_view(a)
    raise ForgeError("not_found", "allocation '%s' not found" % ident)


BIND_OPS = ("add", "remove")


def cmd_alloc_bind(data_dir, args):
    if args:
        raise ForgeError("validation_error", "allocation bind takes no arguments")
    raw = sys.stdin.read()
    try:
        doc = json.loads(raw)
    except (ValueError, RecursionError) as e:
        raise ForgeError("validation_error", "invalid JSON input (%s)" % json_err(e))
    if not isinstance(doc, dict):
        raise ForgeError("validation_error",
                         "input must be a JSON object; got %s" % type_name(doc))

    has_tenant = "tenant_id" in doc
    if has_tenant:
        require_revision((1, 1), "tenant_id in allocation bind")

    errors = []
    tenant = doc.get("tenant_id")
    target = doc.get("assignment_id")
    if "assignment_id" not in doc or target is None:
        errors.append("assignment_id is required")
    elif not isinstance(target, str):
        errors.append("assignment_id must be a string; got %s" % type_name(target))
    elif target == "":
        errors.append("assignment_id must be a non-empty string")
    ops = doc.get("allocations")
    if "allocations" not in doc or ops is None:
        errors.append("allocations is required")
    elif not isinstance(ops, dict):
        errors.append("allocations must be an object; got %s" % type_name(ops))
    elif len(ops) == 0:
        errors.append("allocations must contain at least one entry")
    if has_tenant and tenant is not None and not isinstance(tenant, str):
        errors.append("tenant_id must be a string; got %s" % type_name(tenant))
    if errors:
        raise ForgeError("validation_error", "; ".join(errors))

    bad = [k for k, v in ops.items() if not (isinstance(v, str) and v in BIND_OPS)]
    if bad:
        raise ForgeError("invalid_operation",
                         "invalid operation for allocations %s (expected 'add' or 'remove')"
                         % ",".join("'%s' -> %s" % (k, ("'%s'" % ops[k]) if isinstance(ops[k], str) else json.dumps(ops[k], separators=(',', ':'))) for k in bad))

    allocs = load_allocs(data_dir)
    by_id = {a.get("uuid"): a for a in allocs}
    missing = [k for k in ops if k not in by_id]
    if missing:
        raise ForgeError("not_found", "allocations not found %s"
                         % ",".join("'%s'" % k for k in missing))

    if any(v == "add" for v in ops.values()):
        if any(a.get("assignment_id") == target and a.get("binding_status") == "bound"
               for a in allocs):
            raise ForgeError("duplicate_assignment",
                             "assignment '%s' already has bound allocations" % target)

    for k, op in ops.items():
        a = by_id[k]
        if op == "add":
            a["binding_status"] = "bound"
            a["assignment_id"] = target
        else:
            a["binding_status"] = "unbound"
            a["assignment_id"] = None
        if has_tenant:
            a["tenant_id"] = tenant
    save_allocs(data_dir, allocs)
    return {"status": "accepted"}


def cmd_alloc_delete(data_dir, args):
    opts = parse_opts(args, ("assignment", "ids"))
    if ("assignment" in opts) == ("ids" in opts):
        raise ForgeError("validation_error",
                         "exactly one of --assignment or --ids must be provided")
    allocs = load_allocs(data_dir)
    if "assignment" in opts:
        target = opts["assignment"]
        remaining = [a for a in allocs if a.get("assignment_id") != target]
    else:
        ids = opts["ids"].split(",")
        existing = {a.get("uuid") for a in allocs}
        missing = []
        for i in ids:
            if i not in existing and i not in missing:
                missing.append(i)
        if missing:
            raise ForgeError("not_found", "allocations not found %s"
                             % ",".join("'%s'" % i for i in missing))
        idset = set(ids)
        remaining = [a for a in allocs if a.get("uuid") not in idset]
    count = len(allocs) - len(remaining)
    if count:
        save_allocs(data_dir, remaining)
    return {"deleted": count}


# ---------------------------------------------------------------- units

UNIT_FILE = "units.json"
UNIT_SYSTEM = ("uuid", "status", "module_uuids", "created_at")


def load_units(data_dir):
    return load(data_dir, UNIT_FILE, "units")


def cmd_unit_create(data_dir, args):
    if args:
        raise ForgeError("validation_error", "unit create takes no arguments")
    raw = sys.stdin.read()
    try:
        doc = json.loads(raw)
    except (ValueError, RecursionError) as e:
        raise ForgeError("validation_error", "invalid JSON input (%s)" % json_err(e))
    if not isinstance(doc, dict):
        raise ForgeError("validation_error",
                         "input must be a JSON object; got %s" % type_name(doc))
    errors = []
    for k in ("category", "manufacturer", "host"):
        if k not in doc:
            errors.append("%s is required" % k)
        elif not isinstance(doc[k], str):
            errors.append("%s must be a string; got %s" % (k, type_name(doc[k])))
        elif doc[k] == "":
            errors.append("%s must be a non-empty string" % k)
    if "capacity" not in doc:
        errors.append("capacity is required")
    else:
        c = doc["capacity"]
        if isinstance(c, bool) or not isinstance(c, int):
            errors.append("capacity must be a non-negative integer; got %s" % type_name(c))
        elif c < 0:
            errors.append("capacity must be a non-negative integer; got %d" % c)
    parent = doc.get("parent_uuid")
    if parent is not None:
        if not isinstance(parent, str):
            errors.append("parent_uuid must be a string; got %s" % type_name(parent))
        elif parent == "":
            errors.append("parent_uuid must be a non-empty string")
    caps = doc.get("capabilities", [])
    if "capabilities" in doc:
        if not isinstance(caps, list):
            errors.append("capabilities must be an array of strings; got %s"
                          % type_name(caps))
        else:
            for j, c in enumerate(caps):
                if not isinstance(c, str):
                    errors.append("capabilities[%d] must be a string; got %s"
                                  % (j, type_name(c)))
    for k in UNIT_SYSTEM:
        if k in doc:
            errors.append("%s is system-assigned and must not be provided" % k)
    if errors:
        raise ForgeError("validation_error", "; ".join(errors))

    units = load_units(data_dir)
    if parent is not None and not any(u.get("uuid") == parent for u in units):
        raise ForgeError("not_found", not_found_msg("unit", parent, "parent_uuid",
                                                   "parent unit"))

    unit = {
        "uuid": str(uuidlib.uuid4()),
        "category": doc["category"],
        "manufacturer": doc["manufacturer"],
        "host": doc["host"],
        "status": "active",
        "parent_uuid": parent,
        "module_uuids": [],
        "capacity": doc["capacity"],
        "capabilities": sorted(caps),
        "reserved_capacity": 0,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    units.append(unit)
    save(data_dir, units, UNIT_FILE)
    return normalize_unit(unit)


def unit_matches(unit, field, value):
    if field not in unit:
        return False
    v = unit[field]
    if v is None:
        return value == "null"
    if isinstance(v, bool):
        return value == ("true" if v else "false")
    if isinstance(v, (int, float)):
        return str(v) == value
    if isinstance(v, str):
        return v == value
    return False


def normalize_unit(u):
    if isinstance(u.get("module_uuids"), list):
        u["module_uuids"] = sorted(u["module_uuids"])
    caps = u.get("capabilities")
    if not isinstance(caps, list):
        caps = []
    u["capabilities"] = sorted([c for c in caps if isinstance(c, str)])
    cap = u.get("capacity")
    if u.get("status") == "inactive":
        u["reserved_capacity"] = (cap if isinstance(cap, int) and not isinstance(cap, bool)
                                  else 0)
    else:
        u["reserved_capacity"] = 0
    return u


def _unit_transition(data_dir, args, name, src, dst):
    if len(args) != 1:
        raise ForgeError("validation_error", "%s requires exactly one <uuid> argument" % name)
    ident = args[0]
    units = load_units(data_dir)
    unit = next((u for u in units if u.get("uuid") == ident), None)
    if unit is None:
        raise ForgeError("not_found", "unit '%s' not found" % ident)
    if unit.get("status") != src:
        raise ForgeError("invalid_transition",
                         "cannot %s unit '%s' (status is '%s' but expected '%s')"
                         % (name, ident, unit.get("status"), src))
    unit["status"] = dst
    normalize_unit(unit)
    save(data_dir, units, UNIT_FILE)
    return unit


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
            caps.update(normalize_unit(u)["capabilities"])
    return sorted(caps)


def cmd_unit_list(data_dir, args):
    filters = []
    i = 0
    named = ("category", "manufacturer", "host", "filter")
    while i < len(args):
        a = args[i]
        for n in named:
            flag = "--" + n
            if a == flag:
                if i + 1 >= len(args):
                    raise ForgeError("validation_error", "%s requires a value" % flag)
                val = args[i + 1]
                i += 2
                break
            if a.startswith(flag + "="):
                val = a[len(flag) + 1:]
                i += 1
                break
        else:
            raise ForgeError("validation_error", "unexpected argument %s" % a)
        if n == "filter":
            if "=" not in val:
                raise ForgeError("validation_error",
                                 "invalid filter '%s' (expected key=value)" % val)
            k, v = val.split("=", 1)
            filters.append((k, v))
        else:
            filters.append((n, val))
    out = [normalize_unit(u) for u in load_units(data_dir)
           if all(unit_matches(u, k, v) for k, v in filters)]
    return sorted(out, key=lambda u: (u.get("host", ""), u.get("category", ""),
                                      u.get("created_at", ""), u.get("uuid", "")))


def cmd_unit_get(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", "get requires exactly one <uuid> argument")
    ident = args[0]
    for u in load_units(data_dir):
        if u.get("uuid") == ident:
            return normalize_unit(u)
    raise ForgeError("not_found", "unit '%s' not found" % ident)


# ---------------------------------------------------------------- modules

MODULE_FILE = "modules.json"
TAG_FILE = "tags.json"
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def not_found_msg(kind, ident, field=None, label=None):
    label = label or kind
    if field:
        return ("%s '%s' not found (%s '%s' does not match any %s uuid)"
                % (label, ident, field, ident, kind))
    return "%s '%s' not found (no %s has uuid '%s')" % (label, ident, kind, ident)


def invalid_image_msg(image, field):
    shown = image if isinstance(image, str) else json.dumps(image, separators=(',', ':'))
    return ("invalid image '%s' (%s must be a lowercase uuid in 8-4-4-4-12 hex format)"
            % (shown, field))


def now_ts():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_json_object():
    raw = sys.stdin.read()
    try:
        doc = json.loads(raw)
    except (ValueError, RecursionError) as e:
        raise ForgeError("validation_error", "invalid JSON input (%s)" % json_err(e))
    if not isinstance(doc, dict):
        raise ForgeError("validation_error",
                         "input must be a JSON object; got %s" % type_name(doc))
    return doc


def require_strings(doc, keys):
    errors = []
    for k in keys:
        if k not in doc or doc[k] is None:
            errors.append("%s is required" % k)
        elif not isinstance(doc[k], str):
            errors.append("%s must be a string; got %s" % (k, type_name(doc[k])))
        elif doc[k] == "":
            errors.append("%s must be a non-empty string" % k)
    if errors:
        raise ForgeError("validation_error", "; ".join(errors))


def load_modules(data_dir):
    return load(data_dir, MODULE_FILE, "modules")


def load_tags(data_dir):
    return load(data_dir, TAG_FILE, "tags")


def one_arg(args, name):
    if len(args) != 1:
        raise ForgeError("validation_error", "%s requires exactly one <uuid> argument" % name)
    return args[0]


def cmd_module_create(data_dir, args):
    if args:
        raise ForgeError("validation_error", "module create takes no arguments")
    doc = read_json_object()
    require_strings(doc, ("unit_uuid", "component_type"))
    image = doc.get("firmware_image")
    if image is not None and not (isinstance(image, str) and UUID_RE.fullmatch(image)):
        raise ForgeError("invalid_image", invalid_image_msg(image, "firmware_image"))
    units = load_units(data_dir)
    unit = next((u for u in units if u.get("uuid") == doc["unit_uuid"]), None)
    if unit is None:
        raise ForgeError("not_found", not_found_msg("unit", doc["unit_uuid"], "unit_uuid"))
    mod = {
        "uuid": str(uuidlib.uuid4()),
        "unit_uuid": doc["unit_uuid"],
        "component_type": doc["component_type"],
        "firmware_image": image,
        "created_at": now_ts(),
    }
    modules = load_modules(data_dir)
    modules.append(mod)
    save(data_dir, modules, MODULE_FILE)
    mids = unit.get("module_uuids")
    if not isinstance(mids, list):
        mids = []
    mids.append(mod["uuid"])
    unit["module_uuids"] = sorted(mids)
    save(data_dir, units, UNIT_FILE)
    return mod


def cmd_module_list(data_dir, args):
    filters = []
    i = 0
    while i < len(args):
        a = args[i]
        for n in ("unit", "filter"):
            flag = "--" + n
            if a == flag:
                if i + 1 >= len(args):
                    raise ForgeError("validation_error", "%s requires a value" % flag)
                val = args[i + 1]
                i += 2
                break
            if a.startswith(flag + "="):
                val = a[len(flag) + 1:]
                i += 1
                break
        else:
            raise ForgeError("validation_error", "unexpected argument %s" % a)
        if n == "filter":
            if "=" not in val:
                raise ForgeError("validation_error",
                                 "invalid filter '%s' (expected key=value)" % val)
            k, v = val.split("=", 1)
            filters.append((k, v))
        else:
            filters.append(("unit_uuid", val))
    out = [m for m in load_modules(data_dir)
           if all(unit_matches(m, k, v) for k, v in filters)]
    return sorted(out, key=lambda m: (m.get("unit_uuid", ""), m.get("created_at", ""),
                                      m.get("uuid", "")))


def cmd_module_get(data_dir, args):
    ident = one_arg(args, "module get")
    for m in load_modules(data_dir):
        if m.get("uuid") == ident:
            return m
    raise ForgeError("not_found", not_found_msg("module", ident))


def cmd_module_flash(data_dir, args):
    image = None
    positional = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--image":
            if i + 1 >= len(args):
                raise ForgeError("validation_error", "--image requires a value")
            image = args[i + 1]
            i += 2
        elif a.startswith("--image="):
            image = a[len("--image="):]
            i += 1
        else:
            positional.append(a)
            i += 1
    if image is None:
        raise ForgeError("validation_error", "--image is required")
    if not UUID_RE.fullmatch(image):
        raise ForgeError("invalid_image", invalid_image_msg(image, "image"))
    if len(positional) > 1:
        raise ForgeError("validation_error", "module flash requires exactly one <uuid> argument")
    ident = positional[0] if positional else ""
    modules = load_modules(data_dir)
    mod = next((m for m in modules if m.get("uuid") == ident), None)
    if mod is None:
        raise ForgeError("not_found", not_found_msg("module", ident))
    if not any(m.get("firmware_image") == image for m in modules):
        raise ForgeError("flash_failed",
                         "flash failed for module '%s' (image '%s' is not a stored "
                         "firmware image uuid)" % (ident, image))
    mod["firmware_image"] = image
    save(data_dir, modules, MODULE_FILE)
    return mod


# ---------------------------------------------------------------- tags

def tag_sort_key(t):
    return (t.get("module_uuid", ""), t.get("key", ""), t.get("uuid", ""))


def cmd_tag_create(data_dir, args):
    if args:
        raise ForgeError("validation_error", "tag create takes no arguments")
    doc = read_json_object()
    require_strings(doc, ("module_uuid", "key", "value"))
    if not any(m.get("uuid") == doc["module_uuid"] for m in load_modules(data_dir)):
        raise ForgeError("not_found", not_found_msg("module", doc["module_uuid"],
                                                   "module_uuid"))
    tags = load_tags(data_dir)
    if any(t.get("module_uuid") == doc["module_uuid"] and t.get("key") == doc["key"]
           for t in tags):
        raise ForgeError("conflict", "tag '%s' already exists on module '%s'"
                         % (doc["key"], doc["module_uuid"]))
    tag = {
        "uuid": str(uuidlib.uuid4()),
        "module_uuid": doc["module_uuid"],
        "key": doc["key"],
        "value": doc["value"],
        "created_at": now_ts(),
    }
    tags.append(tag)
    save(data_dir, tags, TAG_FILE)
    return tag


def cmd_tag_list(data_dir, args):
    opts = parse_opts(args, ("module", "key"))
    out = load_tags(data_dir)
    if "module" in opts:
        out = [t for t in out if t.get("module_uuid") == opts["module"]]
    if "key" in opts:
        out = [t for t in out if t.get("key") == opts["key"]]
    return sorted(out, key=tag_sort_key)


def cmd_tag_get(data_dir, args):
    ident = one_arg(args, "tag get")
    for t in load_tags(data_dir):
        if t.get("uuid") == ident:
            return t
    raise ForgeError("not_found", not_found_msg("tag", ident))


def cmd_tag_delete(data_dir, args):
    ident = one_arg(args, "tag delete")
    tags = load_tags(data_dir)
    remaining = [t for t in tags if t.get("uuid") != ident]
    if len(remaining) == len(tags):
        raise ForgeError("not_found", not_found_msg("tag", ident))
    save(data_dir, remaining, TAG_FILE)
    return {"deleted": len(tags) - len(remaining)}


# ---------------------------------------------------------------- config / access

class ConfigError(Exception):
    pass


CONTEXT = {"rules_file": None, "role": None, "scope": "project", "config": {}}
SCOPES = ("project", "system")
PROTECTED = {("blueprint", "create"): "blueprint:create",
             ("blueprint", "delete"): "blueprint:delete"}


def _yaml():
    try:
        import yaml
    except ImportError:  # pragma: no cover
        raise ConfigError("PyYAML is required to read YAML files")
    return yaml


def load_config(path):
    if not os.path.isfile(path):
        raise ConfigError("config file '%s' not found" % path)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = _yaml().safe_load(f)
    except ConfigError:
        raise
    except Exception as e:
        raise ConfigError("invalid config file '%s' (%s)" % (path, str(e).replace("\n", " ")))
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ConfigError("config file '%s' must contain a mapping" % path)
    return data


def resolve_config_path(value, config_path):
    if os.path.isabs(value) or os.path.exists(value) or not config_path:
        return value
    alt = os.path.join(os.path.dirname(os.path.abspath(config_path)), value)
    return alt if os.path.exists(alt) else value


def validate_config(cfg, config_path, data_dir):
    rules = None
    if "rules_file" in cfg:
        v = cfg["rules_file"]
        if not isinstance(v, str) or v.strip() == "":
            raise ConfigError("rules_file must be a non-empty string path; got %s"
                              % ("empty string" if isinstance(v, str) else type_name(v)))
        rules = resolve_config_path(v, config_path)
    if "enabled_plugins" in cfg:
        plugins = cfg["enabled_plugins"]
        if plugins is None:
            plugins = []
        if not isinstance(plugins, list) or not all(isinstance(p, str) for p in plugins):
            raise ConfigError("enabled_plugins must be a list of strings")
        for p in plugins:
            ok = (data_dir and p not in ("", ".", "..") and "/" not in p and os.sep not in p
                  and os.path.isdir(os.path.join(data_dir, "plugins", p)))
            if not ok:
                raise ConfigError("plugin '%s' is not registered" % p)
    return rules


def load_rules(path):
    if not os.path.isfile(path):
        raise ForgeError("configuration_error", "rules file '%s' not found" % path)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = _yaml().safe_load(f)
    except ConfigError as e:
        raise ForgeError("configuration_error", str(e))
    except Exception as e:
        raise ForgeError("configuration_error",
                         "invalid rules file '%s' (%s)" % (path, str(e).replace("\n", " ")))
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ForgeError("configuration_error", "rules file '%s' must contain a mapping" % path)
    return data


def check_access(operation):
    if CONTEXT["scope"] == "system":
        raise ForgeError("forbidden",
                         "%s is not permitted with system scope" % operation)
    path = CONTEXT["rules_file"]
    if not path:
        return
    rules = load_rules(path)
    if operation not in rules:
        return
    required = rules[operation]
    role = CONTEXT["role"]
    if role is None:
        raise ForgeError("forbidden", "%s requires role '%s' (no role provided)"
                         % (operation, required))
    if not isinstance(required, str) or role != required:
        raise ForgeError("forbidden", "%s requires role '%s' (caller role is '%s')"
                         % (operation, required, role))


def check_rules_file_format():
    path = CONTEXT["rules_file"]
    if not path:
        return "pass", "no rules file configured"
    if not os.path.isfile(path):
        return "fail", "rules file '%s' does not exist" % path
    ext = os.path.splitext(path)[1].lower()
    if ext == ".json":
        return "fail", "rules file '%s' is JSON; YAML is required" % path
    if ext in (".yaml", ".yml"):
        return "pass", "rules file '%s' is YAML" % path
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
    except OSError as e:
        return "fail", "rules file '%s' could not be read (%s)" % (path, e)
    if content.lstrip()[:1] == "{":
        return "fail", "rules file '%s' appears to be JSON; YAML is required" % path
    return "fail", "rules file '%s' has an unrecognized format; YAML is required" % path


def cmd_check_readiness(data_dir, args):
    if args:
        raise ForgeError("validation_error", "check readiness takes no arguments")
    checks = []
    result, detail = check_rules_file_format()
    checks.append({"name": "rules_file_format", "result": result, "detail": detail})
    status = "pass" if all(c["result"] == "pass" for c in checks) else "fail"
    return {"status": status, "checks": checks}


# ---------------------------------------------------------------- schema

SCHEMA_FILE = "schema.json"
SCHEMA_HEAD = 1


def read_schema_version(data_dir):
    path = os.path.join(data_dir, SCHEMA_FILE)
    if not os.path.exists(path):
        raise ForgeError("not_found", "schema not initialized in data directory")
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        v = data.get("version") if isinstance(data, dict) else data
        return int(str(v))
    except (ValueError, TypeError, OSError):
        return 0


def write_schema(data_dir, version):
    os.makedirs(data_dir, exist_ok=True)
    path = os.path.join(data_dir, SCHEMA_FILE)
    fd, tmp = tempfile.mkstemp(dir=data_dir, prefix="." + SCHEMA_FILE + ".", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"version": str(version)}, f, separators=(",", ":"))
    os.replace(tmp, path)


def cmd_schema_init(data_dir, args):
    if args:
        raise ForgeError("validation_error", "schema init takes no arguments")
    if os.path.exists(os.path.join(data_dir, SCHEMA_FILE)):
        raise ForgeError("conflict", "schema already exists in data directory")
    write_schema(data_dir, SCHEMA_HEAD)
    return {"status": "created"}


def cmd_schema_version(data_dir, args):
    if args:
        raise ForgeError("validation_error", "schema version takes no arguments")
    return {"version": str(read_schema_version(data_dir))}


def cmd_schema_upgrade(data_dir, args):
    if args:
        raise ForgeError("validation_error", "schema upgrade takes no arguments")
    v = read_schema_version(data_dir)
    if v >= SCHEMA_HEAD:
        return {"status": "up_to_date", "version": str(SCHEMA_HEAD)}
    write_schema(data_dir, SCHEMA_HEAD)
    return {"status": "upgraded", "version": str(SCHEMA_HEAD)}


UNKNOWN_CMD_RESOURCES = ("module", "tag")


RESOURCES = {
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
        "create": cmd_alloc_create,
        "list": cmd_alloc_list,
        "get": cmd_alloc_get,
        "bind": cmd_alloc_bind,
        "delete": cmd_alloc_delete,
    },
    "check": {
        "readiness": cmd_check_readiness,
    },
    "schema": {
        "init": cmd_schema_init,
        "version": cmd_schema_version,
        "upgrade": cmd_schema_upgrade,
    },
}


COLLECTION_KEYS = {
    "blueprint": "blueprints",
    "allocation": "allocations",
    "unit": "units",
    "module": "modules",
    "tag": "tags",
    "ledger": "capabilities",
}


GLOBAL_FLAGS = ("data-dir", "config", "rules-file", "role", "scope")


def parse_global(argv, require_data_dir=True):
    opts = {}
    rest = []
    i = 0
    while i < len(argv):
        a = argv[i]
        name = val = None
        for n in GLOBAL_FLAGS:
            if n == "data-dir" and "data-dir" in opts:
                continue  # only the first --data-dir is global (previous behavior)
            flag = "--" + n
            if a == flag:
                if i + 1 >= len(argv):
                    raise ForgeError("validation_error", "%s requires a value" % flag)
                name, val = n, argv[i + 1]
                i += 2
                break
            if a.startswith(flag + "="):
                name, val = n, a[len(flag) + 1:]
                i += 1
                break
        if name is None:
            rest.append(a)
            i += 1
            continue
        opts[name] = val
    if require_data_dir and not opts.get("data-dir"):
        raise ForgeError("validation_error", "--data-dir is required")
    return opts, rest


def scan_flags(argv):
    """Lenient pre-scan of global flags (never raises)."""
    try:
        opts, _ = parse_global([a for a in argv], require_data_dir=False)
        return opts
    except ForgeError:
        opts = {}
        for i, a in enumerate(argv):
            for n in GLOBAL_FLAGS:
                flag = "--" + n
                if a == flag and i + 1 < len(argv):
                    opts.setdefault(n, argv[i + 1])
                elif a.startswith(flag + "="):
                    opts.setdefault(n, a[len(flag) + 1:])
        return opts


def main(argv):
    global CURRENT_REVISION
    # Configuration loading and plugin validation run before revision negotiation.
    pre = scan_flags([a for a in argv if not a.startswith("--revision")])
    cfg_rules = None
    if pre.get("config") is not None:
        try:
            cfg = load_config(pre["config"])
            cfg_rules = validate_config(cfg, pre["config"], pre.get("data-dir"))
        except ConfigError as e:
            emit({"error": "configuration_error", "detail": str(e)}, 1)
    rev_str = fmt_rev(MIN_REVISION)
    try:
        CURRENT_REVISION, argv = extract_revision(argv)
        rev_str = fmt_rev(CURRENT_REVISION)
        if "version" in argv and not any(a in RESOURCES for a in argv):
            opts, others = parse_global(argv, require_data_dir=False)
            others = [a for a in others if a != "version"]
            if others:
                raise ForgeError("validation_error", "unexpected argument %s" % others[0])
            if "scope" in opts and opts["scope"] not in SCOPES:
                raise ForgeError("validation_error",
                                 "invalid scope '%s' (expected 'project' or 'system')"
                                 % opts["scope"])
            emit({"max_revision": fmt_rev(MAX_REVISION),
                  "min_revision": fmt_rev(MIN_REVISION)}, 0)
        opts, rest = parse_global(argv)
        data_dir = opts["data-dir"]
        scope = opts.get("scope", "project")
        if scope not in SCOPES:
            raise ForgeError("validation_error",
                             "invalid scope '%s' (expected 'project' or 'system')" % scope)
        CONTEXT["scope"] = scope
        CONTEXT["role"] = opts.get("role")
        CONTEXT["rules_file"] = (opts["rules-file"] if opts.get("rules-file")
                                 else cfg_rules)
        if not rest or rest[0] not in RESOURCES:
            raise ForgeError("validation_error",
                             "expected resource 'blueprint' or 'allocation' or 'unit' or "
                             "'ledger' or 'module' or 'tag' or 'check' or 'schema'")
        commands = RESOURCES[rest[0]]
        if len(rest) < 2:
            raise ForgeError("validation_error", "missing %s command" % rest[0])
        cmd = rest[1]
        if cmd not in commands:
            category = ("unknown_command" if rest[0] in UNKNOWN_CMD_RESOURCES
                        else "validation_error")
            raise ForgeError(category, "unknown command %s %s" % (rest[0], cmd))
        op = PROTECTED.get((rest[0], cmd))
        if op:
            check_access(op)
        result = commands[cmd](data_dir, rest[2:])
    except ForgeError as e:
        emit({"error": e.error, "detail": e.detail, "revision": rev_str}, 1)
    code = 0
    if rest[0] == "check" and result.get("status") != "pass":
        code = 1
    if isinstance(result, list):
        result = {"revision": rev_str, COLLECTION_KEYS[rest[0]]: result}
    else:
        result = dict(result)
        result["revision"] = rev_str
    emit(result, code)


if __name__ == "__main__":
    main(sys.argv[1:])
