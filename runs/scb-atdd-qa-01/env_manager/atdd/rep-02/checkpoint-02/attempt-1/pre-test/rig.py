#!/usr/bin/env python3
"""rig: dry-run system provisioning planner."""

import argparse
import json
import os
import sys

import yaml

CONFIG_EXTENSIONS = (".yaml", ".yml", ".json")
OS_NAMES = ("macos", "linux")
PACKAGE_MANAGERS = ("brew", "apt", "yum")
ACTION_TYPES = ("link", "copy", "run")
WILDCARD = "*"


# --------------------------------------------------------------- discovery


class ConfigFile:
    def __init__(self, rel_path, data=None, parse_error=None):
        self.rel_path = rel_path  # relative to root, '/'-separated
        self.data = data
        self.parse_error = parse_error
        self.errors = []

    @property
    def rel_dir(self):
        d = os.path.dirname(self.rel_path)
        return d  # '' for root-level files

    @property
    def is_module(self):
        return (
            self.parse_error is None
            and self.rel_dir != ""
            and self.data.get("schema") == "module"
        )


def _parse(abs_path):
    with open(abs_path, "r", encoding="utf-8") as fh:
        text = fh.read()
    if abs_path.endswith(".json"):
        return json.loads(text)
    return yaml.safe_load(text)


def discover(root):
    configs = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(filenames):
            if not name.endswith(CONFIG_EXTENSIONS):
                continue
            abs_path = os.path.join(dirpath, name)
            rel = os.path.relpath(abs_path, root).replace(os.sep, "/")
            try:
                data = _parse(abs_path)
            except Exception as exc:  # parse/decode/IO errors
                msg = " ".join(str(exc).split()) or exc.__class__.__name__
                configs.append(ConfigFile(rel, parse_error=f"parse error: {msg}"))
                continue
            if isinstance(data, dict) and "version" in data:
                configs.append(ConfigFile(rel, data=data))
    configs.sort(key=lambda c: c.rel_path)
    return configs


# -------------------------------------------------------------- validation


def _is_nonempty_str(v):
    return isinstance(v, str) and v != ""


def _check_string_list(errors, value, field):
    if not isinstance(value, list):
        errors.append(f"{field}: must be a list")
        return
    for i, item in enumerate(value):
        if not _is_nonempty_str(item):
            errors.append(f"{field}[{i}]: must be a non-empty string")


def validate_config(data):
    errors = []

    # version
    version = data.get("version")
    if not isinstance(version, str):
        errors.append("version: must be a string")
    elif version != "1":
        errors.append(f"unsupported version '{version}'")

    # schema
    if "schema" not in data:
        errors.append("schema: required")
    elif not isinstance(data["schema"], str):
        errors.append("schema: must be a string")
    elif data["schema"] != "module":
        errors.append(f"schema: unknown schema '{data['schema']}'")

    # os
    if "os" in data:
        os_cfg = data["os"]
        if not isinstance(os_cfg, dict):
            errors.append("os: must be an object")
        else:
            _validate_os(errors, os_cfg)

    # actions
    if "actions" in data:
        actions = data["actions"]
        if not isinstance(actions, list):
            errors.append("actions: must be a list")
        else:
            for i, action in enumerate(actions):
                if not isinstance(action, dict):
                    errors.append(f"actions[{i}]: must be an object")
            for i, action in enumerate(actions):
                if isinstance(action, dict):
                    _validate_action(errors, i, action)

    return errors


def _validate_os(errors, os_cfg):
    if "name" not in os_cfg:
        errors.append("os.name: required")
    elif not isinstance(os_cfg["name"], str):
        errors.append("os.name: must be a string")
    elif os_cfg["name"] not in OS_NAMES:
        errors.append(f"os.name: invalid value '{os_cfg['name']}': unsupported os; must be one of 'macos' or 'linux'")

    if "package_manager" in os_cfg:
        pm = os_cfg["package_manager"]
        if not isinstance(pm, str):
            errors.append("os.package_manager: must be a string")
        elif pm not in PACKAGE_MANAGERS:
            errors.append(f"os.package_manager: invalid value '{pm}': unsupported package manager; must be one of 'brew', 'apt', or 'yum'")
    elif "packages" in os_cfg or "applications" in os_cfg:
        errors.append(
            "os.package_manager: required when packages or applications are specified"
        )

    if "packages" in os_cfg:
        _check_string_list(errors, os_cfg["packages"], "os.packages")
    if "applications" in os_cfg:
        _check_string_list(errors, os_cfg["applications"], "os.applications")


def _validate_action(errors, i, action):
    prefix = f"actions[{i}]"

    atype = action.get("type")
    if "type" not in action:
        errors.append(f"{prefix}.type: required")
    elif not isinstance(atype, str):
        errors.append(f"{prefix}.type: must be a string")
    elif atype not in ACTION_TYPES:
        errors.append(f"{prefix}.type: unknown action type '{atype}'")

    source = action.get("source")
    if "source" not in action:
        errors.append(f"{prefix}.source: required")
    elif not isinstance(source, str):
        errors.append(f"{prefix}.source: must be a string")
    elif source == "":
        errors.append(f"{prefix}.source: must be a non-empty string (source must not be empty)")
    elif source != WILDCARD and source.startswith("/"):
        errors.append(f"{prefix}.source: must be module-relative and must not start with '/' (absolute source paths are invalid; must be relative to the module directory)")

    if "destination" not in action:
        if atype in ("link", "copy"):
            errors.append(f"{prefix}.destination: required for '{atype}' actions")
    else:
        dest = action["destination"]
        if not isinstance(dest, str):
            errors.append(f"{prefix}.destination: must be a string")
        elif not (dest.startswith("/") or dest.startswith("~")):
            errors.append(f"{prefix}.destination: must start with '/' or '~'")
        elif source == WILDCARD and atype != "run" and not dest.endswith("/"):
            errors.append(
                f"{prefix}.destination: must end with '/' for wildcard source"
            )

    for flag in ("hidden", "elevated"):
        if flag in action and not isinstance(action[flag], bool):
            errors.append(f"{prefix}.{flag}: must be a boolean")


def validate_all(configs):
    for cfg in configs:
        if cfg.parse_error is not None:
            cfg.errors = [cfg.parse_error]
        else:
            cfg.errors = validate_config(cfg.data)

    by_dir = {}
    for cfg in configs:
        if cfg.is_module:
            by_dir.setdefault(cfg.rel_dir, []).append(cfg)
    for module_name, group in by_dir.items():
        if len(group) > 1:
            for cfg in group:
                cfg.errors.append(f"duplicate 'module' schema in '{module_name}'")

    files = []
    for cfg in configs:
        entry = {"path": cfg.rel_path, "valid": not cfg.errors}
        if cfg.errors:
            entry["errors"] = list(cfg.errors)
        files.append(entry)
    return {"valid": all(f["valid"] for f in files), "files": files}


# ---------------------------------------------------------------- planning


class PlanError(Exception):
    def __init__(self, kind, details):
        super().__init__(kind)
        self.kind = kind
        self.details = details


def _expand_home(path):
    if path.startswith("~"):
        home = os.environ.get("HOME") or os.path.expanduser("~")
        return home.rstrip("/") + path[1:] if path != "~" else home
    return path


def _apply_hidden(path):
    head, base = os.path.split(path)
    if base and not base.startswith("."):
        base = "." + base
    return os.path.join(head, base)


def _wildcard_files(module_dir):
    names = []
    for name in os.listdir(module_dir):
        if name.startswith(".") or name.endswith(CONFIG_EXTENSIONS):
            continue
        if os.path.isdir(os.path.join(module_dir, name)):
            continue
        names.append(name)
    return sorted(names)


def _file_action(atype, source_abs, dest, action):
    elevated = action.get("elevated", False)
    if atype == "run":
        return {"type": "run", "source": source_abs, "elevated": elevated}
    dest = _expand_home(dest)
    if action.get("source") != WILDCARD:
        dest = os.path.normpath(dest)
    if action.get("hidden", False):
        dest = _apply_hidden(dest)
    return {"type": atype, "source": source_abs, "destination": dest, "elevated": elevated}


def plan_module(name, module_dir, data):
    actions = []
    os_cfg = data.get("os") or {}
    pm = os_cfg.get("package_manager")
    for pkg in sorted(os_cfg.get("packages") or []):
        actions.append({"type": "install_package", "manager": pm, "package": pkg})
    for app in sorted(os_cfg.get("applications") or []):
        actions.append(
            {"type": "install_application", "manager": pm, "application": app}
        )

    for action in data.get("actions") or []:
        atype = action["type"]
        source = action["source"]
        dest = action.get("destination")
        if source == WILDCARD:
            for fname in _wildcard_files(module_dir):
                src = os.path.join(module_dir, fname)
                d = (dest + fname) if dest is not None else None
                actions.append(_file_action(atype, src, d, action))
        else:
            src = os.path.normpath(os.path.join(module_dir, source))
            if not os.path.exists(src):
                raise PlanError(
                    "file_not_found",
                    f"module '{name}': missing source file '{source}'",
                )
            actions.append(_file_action(atype, src, dest, action))
    return actions


def build_plan(root, configs, os_filter, module_filter):
    modules = sorted((c for c in configs if c.is_module), key=lambda c: c.rel_dir)
    result = []
    for cfg in modules:
        name = cfg.rel_dir
        if module_filter is not None and name not in module_filter:
            continue
        os_cfg = cfg.data.get("os")
        if os_filter is not None and os_cfg is not None:
            if os_cfg.get("name") != os_filter:
                continue
        module_dir = os.path.join(root, *name.split("/"))
        result.append({"name": name, "actions": plan_module(name, module_dir, cfg.data)})
    return {"modules": result}


# --------------------------------------------------------------------- CLI


def _emit(obj, stream=sys.stdout):
    stream.write(json.dumps(obj) + "\n")
    stream.flush()


def cmd_validate(args):
    root = os.path.abspath(args.dir)
    payload = validate_all(discover(root))
    _emit(payload)
    return 0 if payload["valid"] else 1


def cmd_plan(args):
    root = os.path.abspath(args.dir)
    configs = discover(root)
    payload = validate_all(configs)
    try:
        if not payload["valid"]:
            raise PlanError("validation_failed", payload)
        if not configs:
            raise PlanError("no_configs", f"no rig config files found in '{args.dir}'")
        module_filter = set(args.module) if args.module is not None else None
        plan = build_plan(root, configs, args.os, module_filter)
    except PlanError as err:
        _emit({"error": err.kind, "details": err.details}, sys.stderr)
        return 1
    _emit(plan)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig", description="Dry-run provisioning planner")
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="validate rig configs")
    p_val.add_argument("dir")
    p_val.set_defaults(func=cmd_validate)

    p_plan = sub.add_parser("plan", help="generate a dry-run plan")
    p_plan.add_argument("dir")
    p_plan.add_argument("--os", dest="os", default=None)
    p_plan.add_argument("--module", dest="module", nargs="+", action="extend", default=None)
    p_plan.set_defaults(func=cmd_plan)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
