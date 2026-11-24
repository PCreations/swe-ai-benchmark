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


class PlanError(Exception):
    def __init__(self, error, details):
        super().__init__(error)
        self.error = error
        self.details = details


# --------------------------------------------------------------------------
# Discovery
# --------------------------------------------------------------------------

def parse_file(path):
    """Return (data, error_message)."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
        if path.endswith(".json"):
            return json.loads(text), None
        return yaml.safe_load(text), None
    except Exception as exc:  # noqa: BLE001 - any parse failure is reported
        msg = str(exc).strip().replace("\n", " ") or exc.__class__.__name__
        return None, "parse error: " + msg


def discover(root):
    """Return list of dicts: {path, abs, data, errors} sorted by path."""
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(filenames):
            if not name.lower().endswith(CONFIG_EXTS):
                continue
            abs_path = os.path.join(dirpath, name)
            if not os.path.isfile(abs_path):
                continue
            rel = os.path.relpath(abs_path, root).replace(os.sep, "/")
            data, err = parse_file(abs_path)
            if err is not None:
                found.append({"path": rel, "abs": abs_path, "data": None,
                              "errors": [err], "parse_error": True})
                continue
            if not isinstance(data, dict) or "version" not in data:
                continue
            found.append({"path": rel, "abs": abs_path, "data": data,
                          "errors": [], "parse_error": False})
    found.sort(key=lambda f: f["path"])
    return found


def module_name_of(rel_path):
    d = os.path.dirname(rel_path)
    return d if d else None


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def _is_str(v):
    return isinstance(v, str)


def _check_str_list(value, field, errors):
    if not isinstance(value, list):
        errors.append(f"{field}: must be a list")
        return
    for i, item in enumerate(value):
        if not isinstance(item, str):
            errors.append(f"{field}[{i}]: must be a string")
        elif not item.strip():
            errors.append(f"{field}[{i}]: must be a non-empty string")


def validate_config(data):
    errors = []

    version = data.get("version")
    if not _is_str(version):
        errors.append("version: must be a string")
    elif version != "1":
        errors.append(f"unsupported version '{version}'")

    if "schema" not in data:
        errors.append("schema: required")
        return errors
    schema = data["schema"]
    if not _is_str(schema):
        errors.append("schema: must be a string")
        return errors
    if schema != "module":
        errors.append(f"schema: unknown schema '{schema}'")
        return errors

    if "os" in data:
        osv = data["os"]
        if not isinstance(osv, dict):
            errors.append("os: must be an object")
        else:
            if "name" not in osv:
                errors.append("os.name: required")
            elif not _is_str(osv["name"]):
                errors.append("os.name: must be a string")
            elif osv["name"] not in OS_NAMES:
                errors.append(f"os.name: must be 'macos' or 'linux' (unsupported value '{osv['name']}')")

            if "package_manager" in osv:
                pm = osv["package_manager"]
                if not _is_str(pm):
                    errors.append("os.package_manager: must be a string")
                elif pm not in PACKAGE_MANAGERS:
                    errors.append(f"os.package_manager: must be 'brew', 'apt', or 'yum' (unsupported value '{pm}')")
            elif "packages" in osv or "applications" in osv:
                errors.append(
                    "os.package_manager: required when packages or applications are present")

            if "packages" in osv:
                _check_str_list(osv["packages"], "os.packages", errors)
            if "applications" in osv:
                _check_str_list(osv["applications"], "os.applications", errors)

    if "actions" in data:
        actions = data["actions"]
        if not isinstance(actions, list):
            errors.append("actions: must be a list")
        else:
            for i, act in enumerate(actions):
                _validate_action(i, act, errors)
    return errors


def _validate_action(i, act, errors):
    p = f"actions[{i}]"
    if not isinstance(act, dict):
        errors.append(f"{p}: must be an object")
        return

    atype = act.get("type")
    if "type" not in act:
        errors.append(f"{p}.type: required")
    elif not _is_str(atype):
        errors.append(f"{p}.type: must be a string")
    elif atype not in ACTION_TYPES:
        errors.append(f"{p}.type: unknown type '{atype}'")

    source = act.get("source")
    if "source" not in act:
        errors.append(f"{p}.source: required")
    elif not _is_str(source):
        errors.append(f"{p}.source: must be a string")
    elif not source:
        errors.append(f"{p}.source: must be a non-empty string")
    elif source != "*" and source.startswith("/"):
        errors.append(f"{p}.source: must be module-relative and must not start with '/'")

    if "destination" in act:
        dest = act["destination"]
        if not _is_str(dest):
            errors.append(f"{p}.destination: must be a string")
        elif not (dest.startswith("/") or dest.startswith("~")):
            errors.append(f"{p}.destination: must be absolute or start with '~'")
        elif source == "*" and not dest.endswith("/"):
            errors.append(f"{p}.destination: must end with '/' for wildcard source")
    elif atype in ("link", "copy"):
        errors.append(f"{p}.destination: required for '{atype}'")

    for flag in ("hidden", "elevated"):
        if flag in act and not isinstance(act[flag], bool):
            errors.append(f"{p}.{flag}: must be a boolean")


def run_validation(root):
    files = discover(root)
    for f in files:
        if not f["parse_error"]:
            f["errors"].extend(validate_config(f["data"]))

    # duplicate module schema check
    by_dir = {}
    for f in files:
        data = f["data"]
        if isinstance(data, dict) and data.get("schema") == "module":
            by_dir.setdefault(os.path.dirname(f["path"]), []).append(f)
    for d, group in by_dir.items():
        if len(group) > 1:
            name = d if d else "."
            for f in group:
                f["errors"].append(f"duplicate 'module' schema in '{name}'")

    entries = []
    for f in files:
        entry = {"path": f["path"], "valid": not f["errors"]}
        if f["errors"]:
            entry["errors"] = list(f["errors"])
        entries.append(entry)
    payload = {"valid": all(e["valid"] for e in entries), "files": entries}
    return payload, files


# --------------------------------------------------------------------------
# Planning
# --------------------------------------------------------------------------

def resolve_dest(dest, home):
    if dest.startswith("~"):
        rest = dest[1:]
        if rest and not rest.startswith("/"):
            rest = "/" + rest
        return (home.rstrip("/") or "/") + rest if rest else home
    return dest


def apply_hidden(path):
    head, tail = os.path.split(path)
    if tail and not tail.startswith("."):
        tail = "." + tail
    return os.path.join(head, tail) if head else tail


def wildcard_files(module_dir):
    out = []
    for name in sorted(os.listdir(module_dir)):
        full = os.path.join(module_dir, name)
        if os.path.isdir(full):
            continue
        if name.startswith("."):
            continue
        if name.lower().endswith(CONFIG_EXTS):
            continue
        out.append(name)
    return out


def build_module(name, module_dir, data, home):
    actions = []
    osv = data.get("os") or {}
    pm = osv.get("package_manager")
    for pkg in sorted(osv.get("packages") or []):
        actions.append({"type": "install_package", "manager": pm, "package": pkg})
    for app in sorted(osv.get("applications") or []):
        actions.append({"type": "install_application", "manager": pm, "application": app})

    for act in data.get("actions") or []:
        atype = act["type"]
        source = act["source"]
        hidden = act.get("hidden", False)
        elevated = act.get("elevated", False)
        dest = act.get("destination")

        if source == "*":
            pairs = []
            for fname in wildcard_files(module_dir):
                d = None
                if dest is not None:
                    d = dest + ("." + fname if hidden and not fname.startswith(".") else fname)
                pairs.append((os.path.join(module_dir, fname), d))
        else:
            src = os.path.normpath(os.path.join(module_dir, source))
            if not os.path.exists(src):
                raise PlanError(
                    "file_not_found",
                    f"module '{name}': missing source file '{source}'")
            d = dest
            if d is not None and len(d) > 1:
                d = d.rstrip("/") or "/"
            if d is not None and hidden:
                d = apply_hidden(d)
            pairs = [(src, d)]

        for src, d in pairs:
            if atype == "run":
                actions.append({"type": "run", "source": src, "elevated": elevated})
            else:
                actions.append({"type": atype, "source": src,
                                "destination": resolve_dest(d, home),
                                "elevated": elevated})
    return {"name": name, "actions": actions}


def make_plan(root, os_filter, module_filter):
    payload, files = run_validation(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    if not files:
        raise PlanError("no_configs", "no valid rig config files discovered")

    home = os.environ.get("HOME") or os.path.expanduser("~")
    modules = []
    for f in files:
        data = f["data"]
        if data.get("schema") != "module":
            continue
        name = module_name_of(f["path"])
        if name is None:
            continue
        if os_filter is not None and "os" in data and data["os"].get("name") != os_filter:
            continue
        if module_filter is not None and name not in module_filter:
            continue
        modules.append((name, os.path.dirname(f["abs"]), data))
    modules.sort(key=lambda m: m[0])
    return {"modules": [build_module(n, d, data, home) for n, d, data in modules]}


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig")
    sub = parser.add_subparsers(dest="command", required=True)
    pv = sub.add_parser("validate")
    pv.add_argument("dir")
    pp = sub.add_parser("plan")
    pp.add_argument("dir")
    pp.add_argument("--os", dest="os_name", default=None)
    pp.add_argument("--module", dest="modules", nargs="+", action="extend", default=None)
    args = parser.parse_args(argv)

    root = os.path.abspath(args.dir)

    if args.command == "validate":
        payload, _ = run_validation(root)
        print(json.dumps(payload))
        return 0 if payload["valid"] else 1

    try:
        plan = make_plan(root, args.os_name, set(args.modules) if args.modules else None)
    except PlanError as exc:
        print(json.dumps({"error": exc.error, "details": exc.details}), file=sys.stderr)
        return 1
    print(json.dumps(plan))
    return 0


if __name__ == "__main__":
    sys.exit(main())
