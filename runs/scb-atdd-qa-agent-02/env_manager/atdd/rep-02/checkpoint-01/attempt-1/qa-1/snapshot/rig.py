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
WILDCARD = "*"


# --------------------------------------------------------------------------
# Discovery
# --------------------------------------------------------------------------

class ConfigFile:
    def __init__(self, rel, abspath, data=None, parse_error=None):
        self.rel = rel
        self.abspath = abspath
        self.data = data
        self.parse_error = parse_error
        self.errors = []

    @property
    def module_dir_rel(self):
        d = os.path.dirname(self.rel)
        return d or None

    @property
    def is_module(self):
        return (
            self.parse_error is None
            and isinstance(self.data, dict)
            and self.data.get("schema") == "module"
            and self.module_dir_rel is not None
        )


def _parse(path):
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    if path.endswith(".json"):
        return json.loads(text)
    return yaml.safe_load(text)


def discover(root):
    configs = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(filenames):
            if not name.endswith(CONFIG_EXTS):
                continue
            abspath = os.path.join(dirpath, name)
            rel = os.path.relpath(abspath, root).replace(os.sep, "/")
            try:
                data = _parse(abspath)
            except Exception as exc:  # parse/decoding failures
                msg = str(exc).strip().replace("\n", " ") or exc.__class__.__name__
                configs.append(ConfigFile(rel, abspath, parse_error=f"parse error: {msg}"))
                continue
            if not isinstance(data, dict) or "version" not in data:
                continue
            configs.append(ConfigFile(rel, abspath, data=data))
    configs.sort(key=lambda c: c.rel)
    return configs


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def _is_str(v):
    return isinstance(v, str)


def _check_str_list(errors, value, field):
    if not isinstance(value, list):
        errors.append(f"{field}: must be a list")
        return
    for i, item in enumerate(value):
        if not _is_str(item):
            errors.append(f"{field}[{i}]: must be a string")
        elif not item:
            errors.append(f"{field}[{i}]: must be a non-empty string")


def validate_data(data):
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

    _validate_os(data, errors)
    _validate_actions(data, errors)
    return errors


def _validate_os(data, errors):
    if "os" not in data:
        return
    osv = data["os"]
    if not isinstance(osv, dict):
        errors.append("os: must be an object")
        return

    if "name" not in osv:
        errors.append("os.name: required")
    elif not _is_str(osv["name"]):
        errors.append("os.name: must be a string")
    elif osv["name"] not in OS_NAMES:
        errors.append(
            f"os.name: unsupported value '{osv['name']}' "
            f"(expected one of: {', '.join(OS_NAMES)})"
        )

    needs_pm = "packages" in osv or "applications" in osv
    if "package_manager" in osv:
        pm = osv["package_manager"]
        if not _is_str(pm):
            errors.append("os.package_manager: must be a string")
        elif pm not in PACKAGE_MANAGERS:
            errors.append(
                f"os.package_manager: unsupported value '{pm}' "
                f"(expected one of: {', '.join(PACKAGE_MANAGERS)})"
            )
    elif needs_pm:
        errors.append("os.package_manager: required when packages or applications are present")

    if "packages" in osv:
        _check_str_list(errors, osv["packages"], "os.packages")
    if "applications" in osv:
        _check_str_list(errors, osv["applications"], "os.applications")


def _validate_actions(data, errors):
    if "actions" not in data:
        return
    actions = data["actions"]
    if not isinstance(actions, list):
        errors.append("actions: must be a list")
        return
    for i, action in enumerate(actions):
        if not isinstance(action, dict):
            errors.append(f"actions[{i}]: must be an object")
    for i, action in enumerate(actions):
        if not isinstance(action, dict):
            continue
        p = f"actions[{i}]"

        atype = action.get("type")
        if "type" not in action:
            errors.append(f"{p}.type: required")
        elif not _is_str(atype):
            errors.append(f"{p}.type: must be a string")
        elif atype not in ACTION_TYPES:
            errors.append(f"{p}.type: unknown type '{atype}'")

        source = action.get("source")
        if "source" not in action:
            errors.append(f"{p}.source: required")
        elif not _is_str(source):
            errors.append(f"{p}.source: must be a string")
        elif not source:
            errors.append(f"{p}.source: must be a non-empty string")
        elif source != WILDCARD and source.startswith("/"):
            errors.append(f"{p}.source: must be module-relative")

        dest_required = atype in ("link", "copy")
        if "destination" not in action or action["destination"] is None and atype == "run":
            if dest_required:
                errors.append(f"{p}.destination: required")
        else:
            dest = action["destination"]
            if not _is_str(dest):
                errors.append(f"{p}.destination: must be a string")
            elif not (dest.startswith("/") or dest.startswith("~")):
                errors.append(f"{p}.destination: must start with '/' or '~'")
            elif source == WILDCARD and atype != "run" and not dest.endswith("/"):
                errors.append(f"{p}.destination: must end with '/' for wildcard source")

        for flag in ("hidden", "elevated"):
            if flag in action and not isinstance(action[flag], bool):
                errors.append(f"{p}.{flag}: must be a boolean")


def validate_all(configs):
    for cfg in configs:
        if cfg.parse_error:
            cfg.errors = [cfg.parse_error]
        else:
            cfg.errors = validate_data(cfg.data)

    by_dir = {}
    for cfg in configs:
        if cfg.is_module:
            by_dir.setdefault(cfg.module_dir_rel, []).append(cfg)
    for name, group in by_dir.items():
        if len(group) > 1:
            for cfg in group:
                cfg.errors.append(f"duplicate 'module' schema in '{name}'")

    files = []
    for cfg in configs:
        entry = {"path": cfg.rel, "valid": not cfg.errors}
        if cfg.errors:
            entry["errors"] = list(cfg.errors)
        files.append(entry)
    return {"valid": all(f["valid"] for f in files), "files": files}


# --------------------------------------------------------------------------
# Planning
# --------------------------------------------------------------------------

class PlanError(Exception):
    def __init__(self, kind, details):
        super().__init__(kind)
        self.kind = kind
        self.details = details


def _expand_home(path):
    home = os.environ.get("HOME") or os.path.expanduser("~")
    if path == "~":
        return home
    if path.startswith("~/"):
        return home.rstrip("/") + path[1:]
    if path.startswith("~"):
        return os.path.expanduser(path)
    return path


def _hide(dest):
    head, tail = os.path.split(dest)
    if tail and not tail.startswith("."):
        tail = "." + tail
    return os.path.join(head, tail) if head else tail


def _file_action(atype, source, dest, hidden, elevated):
    out = {"type": atype, "source": source}
    if atype != "run":
        d = os.path.normpath(_expand_home(dest))
        if hidden:
            d = _hide(d)
        out["destination"] = d
    out["elevated"] = elevated
    return out


def _wildcard_matches(module_dir):
    names = []
    for name in os.listdir(module_dir):
        full = os.path.join(module_dir, name)
        if os.path.isdir(full):
            continue
        if name.startswith(".") or name.endswith(CONFIG_EXTS):
            continue
        names.append(name)
    return sorted(names)


def build_module_plan(name, module_dir, data):
    actions = []
    osv = data.get("os") or {}
    pm = osv.get("package_manager")
    for pkg in sorted(osv.get("packages") or []):
        actions.append({"type": "install_package", "manager": pm, "package": pkg})
    for app in sorted(osv.get("applications") or []):
        actions.append({"type": "install_application", "manager": pm, "application": app})

    for action in data.get("actions") or []:
        atype = action["type"]
        source = action["source"]
        dest = action.get("destination")
        hidden = action.get("hidden", False)
        elevated = action.get("elevated", False)
        if source == WILDCARD:
            for fname in _wildcard_matches(module_dir):
                d = None if atype == "run" else dest + fname
                actions.append(_file_action(
                    atype, os.path.join(module_dir, fname), d, hidden, elevated))
            continue
        src = os.path.normpath(os.path.join(module_dir, source))
        if not os.path.exists(src):
            raise PlanError(
                "file_not_found",
                f"module '{name}': missing source file '{source}'",
            )
        actions.append(_file_action(atype, src, dest, hidden, elevated))
    return {"name": name, "actions": actions}


def plan(root, os_filter=None, module_filter=None):
    configs = discover(root)
    report = validate_all(configs)
    if not report["valid"]:
        raise PlanError("validation_failed", report)
    if not configs:
        raise PlanError("no_configs", f"no rig config files found in '{root}'")

    modules = sorted((c for c in configs if c.is_module), key=lambda c: c.module_dir_rel)
    result = []
    for cfg in modules:
        name = cfg.module_dir_rel
        if module_filter is not None and name not in module_filter:
            continue
        osv = cfg.data.get("os")
        if os_filter is not None and osv is not None and osv.get("name") != os_filter:
            continue
        module_dir = os.path.dirname(os.path.abspath(cfg.abspath))
        result.append(build_module_plan(name, module_dir, cfg.data))
    return {"modules": result}


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig", description="Dry-run provisioning planner")
    sub = parser.add_subparsers(dest="command", required=True)
    p_val = sub.add_parser("validate", help="validate rig configs")
    p_val.add_argument("dir")
    p_plan = sub.add_parser("plan", help="generate a provisioning plan")
    p_plan.add_argument("dir")
    p_plan.add_argument("--os", dest="os_name")
    p_plan.add_argument("--module", dest="modules", nargs="+", action="extend")
    args = parser.parse_args(argv)

    root = os.path.abspath(args.dir)

    if args.command == "validate":
        report = validate_all(discover(root))
        print(json.dumps(report))
        return 0 if report["valid"] else 1

    try:
        result = plan(root, args.os_name, set(args.modules) if args.modules else None)
    except PlanError as exc:
        sys.stderr.write(json.dumps({"error": exc.kind, "details": exc.details}) + "\n")
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
