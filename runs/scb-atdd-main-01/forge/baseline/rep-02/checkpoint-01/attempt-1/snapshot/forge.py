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

def load(data_dir):
    path = os.path.join(data_dir, STORE_FILE)
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as fh:
        content = fh.read()
    if not content.strip():
        return []
    data = json.loads(content)
    return data.get("blueprints", []) if isinstance(data, dict) else data


def save(data_dir, blueprints):
    os.makedirs(data_dir, exist_ok=True)
    path = os.path.join(data_dir, STORE_FILE)
    fd, tmp = tempfile.mkstemp(dir=data_dir, prefix=".blueprints-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"blueprints": blueprints}, fh, separators=(",", ":"))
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
        if not rest or rest[0] != "blueprint":
            raise ForgeError("validation_error", "usage: forge.py --data-dir <path> blueprint <command>")
        if len(rest) < 2 or rest[1] not in COMMANDS:
            raise ForgeError(
                "validation_error",
                "unknown blueprint command; expected one of: %s" % ", ".join(COMMANDS),
            )
        result = COMMANDS[rest[1]](data_dir, rest[2:])
    except ForgeError as err:
        emit({"error": err.error, "detail": err.detail})
        return 1
    emit(result)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
