#!/usr/bin/env python3
"""Forge: manage hardware-requirement blueprints from the command line."""

import argparse
import datetime
import json
import os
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
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def fail(category, detail):
    emit({"error": category, "detail": detail})
    sys.exit(1)


# ---------------------------------------------------------------- storage

class Store:
    def __init__(self, data_dir):
        self.data_dir = data_dir
        self.path = os.path.join(data_dir, STORE_FILE)

    def load(self):
        if not os.path.exists(self.path):
            return []
        with open(self.path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):  # legacy layout: {"blueprints": [...]}
            data = data.get("blueprints", [])
        if not isinstance(data, list):
            return []
        return [bp for bp in data if isinstance(bp, dict)]

    def save(self, blueprints):
        os.makedirs(self.data_dir, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.data_dir, prefix=".blueprints-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(blueprints, fh)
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
    for bp in store.load():
        if bp["uuid"] == args.target:
            return bp
    raise ForgeError("not_found", f"blueprint '{args.target}' not found")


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
        raise ForgeError("not_found", f"blueprint '{args.target}' not found")
    store.save(remaining)
    return {"deleted": len(blueprints) - len(remaining)}


COMMANDS = {
    "create": cmd_create,
    "list": cmd_list,
    "get": cmd_get,
    "delete": cmd_delete,
}


# ---------------------------------------------------------------- CLI

class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        fail("validation_error", [f"usage: {message}"])


def build_parser():
    parser = JsonArgumentParser(prog="forge", add_help=False)
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("resource", choices=["blueprint"])
    parser.add_argument("command", choices=sorted(COMMANDS))
    parser.add_argument("target", nargs="?")
    parser.add_argument("--names")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    store = Store(args.data_dir)
    try:
        result = COMMANDS[args.command](store, args)
    except ForgeError as exc:
        fail(exc.category, exc.detail)
    emit(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
