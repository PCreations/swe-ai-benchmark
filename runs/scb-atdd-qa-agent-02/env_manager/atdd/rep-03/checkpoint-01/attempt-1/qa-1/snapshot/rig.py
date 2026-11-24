#!/usr/bin/env python3
"""rig: dry-run system provisioning planner."""
import argparse
import json
import os
import sys

import yaml

CONFIG_EXTS = (".yaml", ".yml", ".json")
OS_NAMES = ("macos", "linux")
PACKAGE_MANAGERS = ("brew", "apt", "yum")
ACTION_TYPES = ("link", "copy", "run")


# ---------------------------------------------------------------- discovery

def parse_file(path):
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    if path.endswith(".json"):
        return json.loads(text)
    return yaml.safe_load(text)


def discover(root):
    """Return list of dicts: {path, abs, data, parse_error}."""
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(filenames):
            if not name.endswith(CONFIG_EXTS):
                continue
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            try:
                data = parse_file(full)
            except Exception as exc:  # noqa: BLE001
                msg = " ".join(str(exc).split())
                found.append({"path": rel, "abs": full, "data": None,
                              "parse_error": f"parse error: {msg}"})
                continue
            if not isinstance(data, dict) or "version" not in data:
                continue
            found.append({"path": rel, "abs": full, "data": data, "parse_error": None})
    found.sort(key=lambda f: f["path"])
    return found


def module_name_of(rel_path):
    d = os.path.dirname(rel_path)
    return d  # '' for root-level files


# --------------------------------------------------------------- validation

def is_nonempty_str(v):
    return isinstance(v, str) and v != ""


def validate_string_list(errors, value, field):
    if not isinstance(value, list):
        errors.append(f"{field}: must be a list")
        return
    for i, item in enumerate(value):
        if not is_nonempty_str(item):
            errors.append(f"{field}[{i}]: must be a non-empty string")


def _choices(values):
    return ", ".join(f"'{v}'" for v in values)


def validate_module(data, errors):
    osv = data.get("os")
    if "os" in data:
        if not isinstance(osv, dict):
            errors.append("os: must be an object")
        else:
            if "name" not in osv:
                errors.append("os.name: required")
            elif not isinstance(osv["name"], str):
                errors.append("os.name: must be a string")
            elif osv["name"] not in OS_NAMES:
                errors.append(f"os.name: unsupported value '{osv['name']}' (must be one of {_choices(OS_NAMES)})")

            needs_pm = "packages" in osv or "applications" in osv
            if "package_manager" in osv:
                pm = osv["package_manager"]
                if not isinstance(pm, str):
                    errors.append("os.package_manager: must be a string")
                elif pm not in PACKAGE_MANAGERS:
                    errors.append(f"os.package_manager: unsupported value '{pm}' "
                                  f"(must be one of {_choices(PACKAGE_MANAGERS)})")
            elif needs_pm:
                errors.append("os.package_manager: required when packages or applications are present")

            if "packages" in osv:
                validate_string_list(errors, osv["packages"], "os.packages")
            if "applications" in osv:
                validate_string_list(errors, osv["applications"], "os.applications")

    if "actions" not in data:
        return
    actions = data["actions"]
    if not isinstance(actions, list):
        errors.append("actions: must be a list")
        return
    items = []
    for i, act in enumerate(actions):
        if not isinstance(act, dict):
            errors.append(f"actions[{i}]: must be an object")
        else:
            items.append((i, act))

    for i, act in items:
        p = f"actions[{i}]"
        atype = act.get("type")
        if "type" not in act:
            errors.append(f"{p}.type: required")
            atype = None
        elif not isinstance(atype, str):
            errors.append(f"{p}.type: must be a string")
            atype = None
        elif atype not in ACTION_TYPES:
            errors.append(f"{p}.type: unknown type '{atype}' (must be one of {_choices(ACTION_TYPES)})")
            atype = None

        src = act.get("source")
        if "source" not in act:
            errors.append(f"{p}.source: required")
        elif not isinstance(src, str):
            errors.append(f"{p}.source: must be a string")
        elif src == "":
            errors.append(f"{p}.source: must be a non-empty string")
        elif src != "*" and src.startswith("/"):
            errors.append(f"{p}.source: must be module-relative, got absolute path '{src}'")

        wildcard = src == "*"
        if "destination" not in act:
            if atype in ("link", "copy"):
                errors.append(f"{p}.destination: required for '{atype}' actions")
        elif atype != "run":
            dst = act["destination"]
            if not isinstance(dst, str):
                errors.append(f"{p}.destination: must be a string")
            elif not (dst.startswith("/") or dst.startswith("~")):
                errors.append(f"{p}.destination: must be absolute or start with '~', got '{dst}'")
            elif wildcard and not dst.endswith("/"):
                errors.append(f"{p}.destination: must end with '/' for wildcard source")

        for flag in ("hidden", "elevated"):
            if flag in act and not isinstance(act[flag], bool):
                errors.append(f"{p}.{flag}: must be a boolean")


def validate_file(entry):
    errors = []
    if entry["parse_error"]:
        return [entry["parse_error"]]
    data = entry["data"]
    ver = data.get("version")
    if not isinstance(ver, str):
        errors.append("version: must be a string")
    elif ver != "1":
        errors.append(f"unsupported version '{ver}'")

    if "schema" not in data:
        errors.append("schema: required")
    elif not isinstance(data["schema"], str):
        errors.append("schema: must be a string")
    elif data["schema"] != "module":
        errors.append(f"schema: unknown schema '{data['schema']}' (must be one of 'module')")
    else:
        validate_module(data, errors)
    return errors


def run_validation(entries):
    results = {}
    for e in entries:
        results[e["path"]] = validate_file(e)

    by_dir = {}
    for e in entries:
        if e["data"] is not None and e["data"].get("schema") == "module":
            name = module_name_of(e["path"])
            if name:
                by_dir.setdefault(name, []).append(e["path"])
    for name, paths in by_dir.items():
        if len(paths) > 1:
            for path in paths:
                results[path].append(f"duplicate 'module' schema in '{name}'")

    files = []
    for e in entries:
        errs = results[e["path"]]
        item = {"path": e["path"], "valid": not errs}
        if errs:
            item["errors"] = errs
        files.append(item)
    payload = {"valid": all(f["valid"] for f in files), "files": files}
    return payload


# ----------------------------------------------------------------- planning

class PlanError(Exception):
    def __init__(self, kind, details):
        super().__init__(details)
        self.kind = kind
        self.details = details


def resolve_dest(dst):
    if dst.startswith("~"):
        home = os.environ.get("HOME") or os.path.expanduser("~")
        return home + dst[1:]
    return dst


def apply_hidden(dst):
    head, sep, base = dst.rpartition("/")
    if base and not base.startswith("."):
        base = "." + base
    return head + sep + base


def wildcard_files(module_dir):
    out = []
    for name in sorted(os.listdir(module_dir)):
        if name.startswith(".") or name.endswith(CONFIG_EXTS):
            continue
        if os.path.isfile(os.path.join(module_dir, name)):
            out.append(name)
    return out


def file_action(atype, src, dst, elevated):
    act = {"type": atype, "source": src}
    if atype != "run":
        act["destination"] = dst
    act["elevated"] = elevated
    return act


def plan_module(name, module_dir, data):
    actions = []
    osv = data.get("os") or {}
    pm = osv.get("package_manager")
    for pkg in sorted(osv.get("packages") or []):
        actions.append({"type": "install_package", "manager": pm, "package": pkg})
    for app in sorted(osv.get("applications") or []):
        actions.append({"type": "install_application", "manager": pm, "application": app})

    for act in data.get("actions") or []:
        atype = act["type"]
        src = act["source"]
        hidden = act.get("hidden", False)
        elevated = act.get("elevated", False)
        dst = act.get("destination") if atype != "run" else None
        if src == "*":
            for fname in wildcard_files(module_dir):
                d = None
                if dst is not None:
                    d = resolve_dest(dst) + fname
                    if hidden:
                        d = apply_hidden(d)
                actions.append(file_action(atype, os.path.join(module_dir, fname), d, elevated))
            continue
        src_abs = os.path.normpath(os.path.join(module_dir, src))
        if not os.path.exists(src_abs):
            raise PlanError("file_not_found",
                            f"module '{name}': missing source file '{src}'")
        d = None
        if dst is not None:
            d = resolve_dest(dst)
            if len(d) > 1:
                d = d.rstrip("/") or "/"
            if hidden:
                d = apply_hidden(d)
        actions.append(file_action(atype, src_abs, d, elevated))
    return {"name": name, "actions": actions}


def build_plan(root, os_filter, module_filter):
    entries = discover(root)
    payload = run_validation(entries)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    if not entries:
        raise PlanError("no_configs", f"no rig config files found in '{root}'")

    modules = {}
    for e in entries:
        name = module_name_of(e["path"])
        if name and e["data"].get("schema") == "module":
            modules[name] = e["data"]

    result = []
    for name in sorted(modules):
        data = modules[name]
        if module_filter is not None and name not in module_filter:
            continue
        if os_filter is not None:
            osv = data.get("os")
            if isinstance(osv, dict) and osv.get("name") != os_filter:
                continue
        module_dir = os.path.join(root, *name.split("/"))
        result.append(plan_module(name, module_dir, data))
    return {"modules": result}


# ---------------------------------------------------------------------- CLI

def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig")
    sub = parser.add_subparsers(dest="command", required=True)
    pv = sub.add_parser("validate")
    pv.add_argument("dir")
    pp = sub.add_parser("plan")
    pp.add_argument("dir")
    pp.add_argument("--os", dest="os_name")
    pp.add_argument("--module", dest="modules", nargs="+", action="extend")
    args = parser.parse_args(argv)

    root = os.path.abspath(args.dir)
    if args.command == "validate":
        payload = run_validation(discover(root))
        print(json.dumps(payload))
        return 0 if payload["valid"] else 1

    try:
        plan = build_plan(root, args.os_name, set(args.modules) if args.modules else None)
    except PlanError as exc:
        sys.stderr.write(json.dumps({"error": exc.kind, "details": exc.details}) + "\n")
        return 1
    print(json.dumps(plan))
    return 0


if __name__ == "__main__":
    sys.exit(main())
