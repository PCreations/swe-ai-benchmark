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
    def __init__(self, category, detail):
        super().__init__(detail)
        self.category = category
        self.detail = detail


def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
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
    if isinstance(data, dict):
        data = data.get("blueprints", [])
    return data


def save(data_dir, blueprints):
    os.makedirs(data_dir, exist_ok=True)
    path = os.path.join(data_dir, STORE_FILE)
    fd, tmp = tempfile.mkstemp(dir=data_dir, prefix=".blueprints.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"blueprints": blueprints}, fh, ensure_ascii=False)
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
    for bp in load(data_dir):
        if bp["uuid"] == ident:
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


def main(argv):
    try:
        data_dir, rest = parse_global(argv)
        if not rest or rest[0] != "blueprint":
            raise ForgeError("validation_error",
                             "expected resource 'blueprint'")
        if len(rest) < 2 or rest[1] not in COMMANDS:
            raise ForgeError("validation_error",
                             "expected command: create, list, get, delete")
        result = COMMANDS[rest[1]](data_dir, rest[2:])
    except ForgeError as exc:
        emit({"error": exc.category, "detail": exc.detail})
        return 1
    emit(result)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
