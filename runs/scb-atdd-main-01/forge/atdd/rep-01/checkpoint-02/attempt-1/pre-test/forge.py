#!/usr/bin/env python3
"""Forge: manage hardware blueprints persisted in a local data directory."""
import json
import os
import sys
import tempfile
import uuid as uuidlib
from datetime import datetime, timezone

STORE_FILE = "blueprints.json"
RS_KEYS = ("resource_type", "resource_count", "capabilities")


class ForgeError(Exception):
    def __init__(self, category, detail):
        super().__init__(detail)
        self.category = category
        self.detail = detail


def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n")


# ---------- storage ----------

def load(data_dir):
    path = os.path.join(data_dir, STORE_FILE)
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data.get("blueprints", [])


def save(data_dir, blueprints):
    os.makedirs(data_dir, exist_ok=True)
    path = os.path.join(data_dir, STORE_FILE)
    fd, tmp = tempfile.mkstemp(dir=data_dir, prefix=".bp-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"blueprints": blueprints}, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


# ---------- validation ----------

def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def validate(payload):
    if not isinstance(payload, dict):
        raise ForgeError("validation_error", ["input must be a JSON object"])
    errors = []
    name = payload.get("name")
    if "name" not in payload:
        errors.append("name: is required")
    elif not isinstance(name, str) or name == "":
        errors.append("name: must be a non-empty string")

    if "requirement_sets" not in payload:
        errors.append("requirement_sets: is required")
    else:
        rsets = payload["requirement_sets"]
        if not isinstance(rsets, list) or len(rsets) == 0:
            errors.append("requirement_sets: must be a non-empty array")
        else:
            for i, rs in enumerate(rsets):
                p = f"requirement_sets[{i}]"
                if not isinstance(rs, dict):
                    errors.append(f"{p}: must be an object")
                    continue
                for key in rs:
                    if key not in RS_KEYS:
                        errors.append(f"{p}.{key}: unsupported key")
                if "resource_type" not in rs:
                    errors.append(f"{p}.resource_type: is required")
                elif not isinstance(rs["resource_type"], str):
                    errors.append(f"{p}.resource_type: must be a string")
                if "resource_count" not in rs:
                    errors.append(f"{p}.resource_count: is required")
                elif not is_int(rs["resource_count"]) or rs["resource_count"] < 1:
                    errors.append(f"{p}.resource_count: must be a positive integer")
                if "capabilities" in rs:
                    caps = rs["capabilities"]
                    if not isinstance(caps, list) or not all(isinstance(c, str) for c in caps):
                        errors.append(f"{p}.capabilities: must be an array of strings")
    if errors:
        raise ForgeError("validation_error", errors)


# ---------- commands ----------

def cmd_create(data_dir, args):
    if args:
        raise ForgeError("validation_error", [f"unexpected arguments: {' '.join(args)}"])
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except ValueError as e:
        raise ForgeError("validation_error", [f"invalid JSON input: {e}"])
    validate(payload)
    blueprints = load(data_dir)
    name = payload["name"]
    if any(b["name"] == name for b in blueprints):
        raise ForgeError("conflict", f"blueprint with name '{name}' already exists")
    bp = {
        "uuid": str(uuidlib.uuid4()),
        "name": name,
        "requirement_sets": [
            {k: rs[k] for k in rs if k in RS_KEYS} for rs in payload["requirement_sets"]
        ],
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    blueprints.append(bp)
    save(data_dir, blueprints)
    return bp


def cmd_list(data_dir, args):
    if args:
        raise ForgeError("validation_error", [f"unexpected arguments: {' '.join(args)}"])
    return sorted(load(data_dir), key=lambda b: (b["created_at"], b["name"], b["uuid"]))


def cmd_get(data_dir, args):
    if len(args) != 1:
        raise ForgeError("validation_error", ["usage: blueprint get <uuid>"])
    ident = args[0]
    for b in load(data_dir):
        if b["uuid"] == ident:
            return b
    raise ForgeError("not_found", f"blueprint '{ident}' not found")


def cmd_delete(data_dir, args):
    names_arg = None
    if len(args) == 2 and args[0] == "--names":
        names_arg = args[1]
    elif len(args) == 1 and args[0].startswith("--names="):
        names_arg = args[0][len("--names="):]
    elif len(args) == 1 and not args[0].startswith("--"):
        ident = args[0]
        blueprints = load(data_dir)
        remaining = [b for b in blueprints if b["uuid"] != ident]
        if len(remaining) == len(blueprints):
            raise ForgeError("not_found", f"blueprint '{ident}' not found")
        save(data_dir, remaining)
        return {"deleted": 1}
    else:
        raise ForgeError(
            "validation_error",
            ["usage: blueprint delete <uuid> | blueprint delete --names <name1,name2,...>"],
        )

    requested = names_arg.split(",")
    blueprints = load(data_dir)
    existing = {b["name"] for b in blueprints}
    unresolved = []
    for n in requested:
        if n == "" or n not in existing:
            if n not in unresolved:
                unresolved.append(n)
    if unresolved:
        raise ForgeError("not_found", {"message": "unresolved blueprint names", "names": unresolved})
    targets = set(requested)
    remaining = [b for b in blueprints if b["name"] not in targets]
    save(data_dir, remaining)
    return {"deleted": len(blueprints) - len(remaining)}


COMMANDS = {"create": cmd_create, "list": cmd_list, "get": cmd_get, "delete": cmd_delete}


def parse_argv(argv):
    data_dir = None
    rest = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--data-dir" and data_dir is None and not rest:
            if i + 1 >= len(argv):
                raise ForgeError("validation_error", ["--data-dir requires a value"])
            data_dir = argv[i + 1]
            i += 2
            continue
        if a.startswith("--data-dir=") and data_dir is None and not rest:
            data_dir = a[len("--data-dir="):]
            i += 1
            continue
        rest.append(a)
        i += 1
    if not data_dir:
        raise ForgeError("validation_error", ["--data-dir is required"])
    if len(rest) < 2 or rest[0] != "blueprint" or rest[1] not in COMMANDS:
        raise ForgeError(
            "validation_error",
            ["usage: forge.py --data-dir <path> blueprint <create|list|get|delete> [arguments]"],
        )
    return data_dir, rest[1], rest[2:]


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        data_dir, command, args = parse_argv(argv)
        result = COMMANDS[command](data_dir, args)
    except ForgeError as e:
        emit({"error": e.category, "detail": e.detail})
        return 1
    emit(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
