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
KNOWN_SCHEMAS = ("module",)


# --------------------------------------------------------------------------- #
# Discovery
# --------------------------------------------------------------------------- #

class Config:
    def __init__(self, rel_path, abs_path, data=None, parse_error=None):
        self.rel_path = rel_path
        self.abs_path = abs_path
        self.data = data
        self.parse_error = parse_error
        self.errors = []

    @property
    def rel_dir(self):
        d = os.path.dirname(self.rel_path)
        return d

    @property
    def is_module_schema(self):
        return isinstance(self.data, dict) and self.data.get("schema") == "module"


def parse_file(path):
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    if path.endswith(".json"):
        return json.loads(text)
    return yaml.safe_load(text)


def discover(root):
    configs = []
    if not os.path.isdir(root):
        return configs
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(filenames):
            if not name.lower().endswith(CONFIG_EXTS):
                continue
            abs_path = os.path.join(dirpath, name)
            if not os.path.isfile(abs_path):
                continue
            rel = os.path.relpath(abs_path, root).replace(os.sep, "/")
            try:
                data = parse_file(abs_path)
            except Exception as exc:  # parse/decoding errors
                msg = str(exc).strip().replace("\n", " ")
                configs.append(Config(rel, abs_path, parse_error="parse error: %s" % msg))
                continue
            if not isinstance(data, dict) or "version" not in data:
                continue
            configs.append(Config(rel, abs_path, data=data))
    configs.sort(key=lambda c: c.rel_path)
    return configs


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #

def _type_name(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "list"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _validate_string_list(errors, field, value):
    if not isinstance(value, list):
        errors.append("%s: must be a list" % field)
        return
    for i, item in enumerate(value):
        if not isinstance(item, str):
            errors.append("%s[%d]: must be a string" % (field, i))
        elif not item.strip():
            errors.append("%s[%d]: must be a non-empty string" % (field, i))


def validate_config(cfg):
    if cfg.parse_error is not None:
        cfg.errors.append(cfg.parse_error)
        return
    data = cfg.data
    errors = cfg.errors

    # 2. version
    version = data.get("version")
    if not isinstance(version, str):
        errors.append("version: must be a string")
    elif version != "1":
        errors.append("unsupported version '%s'" % version)

    # 3. schema
    if "schema" not in data:
        errors.append("schema: required")
        return
    schema = data["schema"]
    if not isinstance(schema, str):
        errors.append("schema: must be a string")
        return
    if schema not in KNOWN_SCHEMAS:
        errors.append("unsupported schema '%s'" % schema)
        return

    # 4-8. os
    if "os" in data:
        os_block = data["os"]
        if not isinstance(os_block, dict):
            errors.append("os: must be an object")
        else:
            if "name" not in os_block:
                errors.append("os.name: required")
            else:
                name = os_block["name"]
                if not isinstance(name, str):
                    errors.append("os.name: must be a string")
                elif name not in OS_NAMES:
                    errors.append("os.name: unsupported value '%s' (expected one of: %s)"
                                  % (name, ", ".join(OS_NAMES)))

            needs_pm = "packages" in os_block or "applications" in os_block
            if "package_manager" in os_block:
                pm = os_block["package_manager"]
                if not isinstance(pm, str):
                    errors.append("os.package_manager: must be a string")
                elif pm not in PACKAGE_MANAGERS:
                    errors.append(
                        "os.package_manager: unsupported value '%s' (expected one of: %s)"
                        % (pm, ", ".join(PACKAGE_MANAGERS)))
            elif needs_pm:
                errors.append(
                    "os.package_manager: required when packages or applications are present")

            if "packages" in os_block:
                _validate_string_list(errors, "os.packages", os_block["packages"])
            if "applications" in os_block:
                _validate_string_list(errors, "os.applications", os_block["applications"])

    # 9-13. actions
    if "actions" in data:
        actions = data["actions"]
        if not isinstance(actions, list):
            errors.append("actions: must be a list")
        else:
            for i, action in enumerate(actions):
                prefix = "actions[%d]" % i
                if not isinstance(action, dict):
                    errors.append("%s: must be an object" % prefix)
                    continue
                _validate_action(errors, prefix, action)


def _validate_action(errors, prefix, action):
    atype = None
    if "type" not in action:
        errors.append("%s.type: required" % prefix)
    elif not isinstance(action["type"], str):
        errors.append("%s.type: must be a string" % prefix)
    elif action["type"] not in ACTION_TYPES:
        errors.append("%s.type: unsupported value '%s' (expected one of: %s)"
                      % (prefix, action["type"], ", ".join(ACTION_TYPES)))
    else:
        atype = action["type"]

    wildcard = False
    if "source" not in action:
        errors.append("%s.source: required" % prefix)
    elif not isinstance(action["source"], str):
        errors.append("%s.source: must be a string" % prefix)
    elif not action["source"].strip():
        errors.append("%s.source: must be a non-empty string" % prefix)
    elif action["source"] == "*":
        wildcard = True
    elif action["source"].startswith("/"):
        errors.append("%s.source: must be module-relative (must not start with '/')" % prefix)

    if "destination" not in action or (atype == "run" and action.get("destination") is None):
        if atype in ("link", "copy"):
            errors.append("%s.destination: required" % prefix)
    else:
        dest = action["destination"]
        if not isinstance(dest, str):
            errors.append("%s.destination: must be a string" % prefix)
        elif not (dest.startswith("/") or dest.startswith("~")):
            errors.append("%s.destination: must be absolute or start with '~'" % prefix)
        elif wildcard and not dest.endswith("/"):
            errors.append("%s.destination: must end with '/' for wildcard source" % prefix)

    for flag in ("hidden", "elevated"):
        if flag in action and not isinstance(action[flag], bool):
            errors.append("%s.%s: must be a boolean" % (prefix, flag))


def validate_all(configs):
    for cfg in configs:
        validate_config(cfg)

    # 14. duplicate module schema check (per directory)
    by_dir = {}
    for cfg in configs:
        if cfg.is_module_schema:
            by_dir.setdefault(cfg.rel_dir, []).append(cfg)
    for rel_dir, group in by_dir.items():
        if len(group) > 1:
            name = rel_dir if rel_dir else "."
            for cfg in group:
                cfg.errors.append("duplicate 'module' schema in '%s'" % name)

    files = []
    all_valid = True
    for cfg in configs:
        entry = {"path": cfg.rel_path, "valid": not cfg.errors}
        if cfg.errors:
            entry["errors"] = list(cfg.errors)
            all_valid = False
        files.append(entry)
    return {"valid": all_valid, "files": files}


# --------------------------------------------------------------------------- #
# Planning
# --------------------------------------------------------------------------- #

class PlanError(Exception):
    def __init__(self, kind, details):
        super().__init__(kind)
        self.kind = kind
        self.details = details


def expand_home(path):
    if path.startswith("~"):
        home = os.environ.get("HOME") or os.path.expanduser("~")
        rest = path[1:]
        if rest and not rest.startswith("/"):
            # "~user" style: fall back to standard expansion
            return os.path.expanduser(path)
        return home.rstrip("/") + rest if rest else home
    return path


def apply_hidden(dest):
    head, tail = os.path.split(dest)
    if tail and not tail.startswith("."):
        tail = "." + tail
    return os.path.join(head, tail) if head else tail


def wildcard_matches(module_dir):
    out = []
    try:
        names = os.listdir(module_dir)
    except OSError:
        return out
    for name in sorted(names):
        if name.startswith("."):
            continue
        if name.lower().endswith(CONFIG_EXTS):
            continue
        if not os.path.isfile(os.path.join(module_dir, name)):
            continue
        out.append(name)
    return out


def file_action(atype, source, dest, elevated):
    act = {"type": atype, "source": source}
    if atype != "run":
        act["destination"] = dest
    act["elevated"] = elevated
    return act


def build_module(name, module_dir, data):
    actions = []
    os_block = data.get("os") or {}
    pm = os_block.get("package_manager")
    for pkg in sorted(os_block.get("packages") or []):
        actions.append({"type": "install_package", "manager": pm, "package": pkg})
    for app in sorted(os_block.get("applications") or []):
        actions.append({"type": "install_application", "manager": pm, "application": app})

    for action in data.get("actions") or []:
        atype = action["type"]
        source = action["source"]
        hidden = action.get("hidden", False)
        elevated = action.get("elevated", False)
        dest_raw = action.get("destination") if atype != "run" else None

        if source == "*":
            for fname in wildcard_matches(module_dir):
                src = os.path.join(module_dir, fname)
                dest = None
                if dest_raw is not None:
                    target = ("." + fname) if (hidden and not fname.startswith(".")) else fname
                    dest = os.path.normpath(expand_home(dest_raw) + target)
                actions.append(file_action(atype, src, dest, elevated))
            continue

        src = os.path.normpath(os.path.join(module_dir, source))
        if not os.path.exists(src):
            raise PlanError(
                "file_not_found",
                "module '%s': missing source file '%s'" % (name, source))
        dest = None
        if dest_raw is not None:
            dest = os.path.normpath(expand_home(dest_raw))
            if hidden:
                dest = apply_hidden(dest)
        actions.append(file_action(atype, src, dest, elevated))
    return {"name": name, "actions": actions}


def make_plan(root, os_filter=None, module_filter=None):
    configs = discover(root)
    report = validate_all(configs)
    if not report["valid"]:
        raise PlanError("validation_failed", report)
    if not configs:
        raise PlanError("no_configs", "no valid rig config files discovered in '%s'" % root)

    root_abs = os.path.abspath(root)
    modules = {}
    for cfg in configs:
        if cfg.is_module_schema and cfg.rel_dir:
            modules[cfg.rel_dir] = cfg

    selected = []
    for name in sorted(modules):
        data = modules[name].data
        if os_filter is not None:
            os_block = data.get("os")
            if isinstance(os_block, dict) and os_block.get("name") != os_filter:
                continue
        if module_filter is not None and name not in module_filter:
            continue
        selected.append(name)

    result = []
    for name in selected:
        module_dir = os.path.join(root_abs, *name.split("/"))
        result.append(build_module(name, module_dir, modules[name].data))
    return {"modules": result}


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def emit(obj, stream=sys.stdout):
    stream.write(json.dumps(obj) + "\n")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig")
    sub = parser.add_subparsers(dest="command")
    sub.required = True

    p_val = sub.add_parser("validate")
    p_val.add_argument("dir")

    p_plan = sub.add_parser("plan")
    p_plan.add_argument("dir")
    p_plan.add_argument("--os", dest="os_name", default=None)
    p_plan.add_argument("--module", dest="modules", nargs="+", action="append", default=None)

    args = parser.parse_args(argv)

    if args.command == "validate":
        report = validate_all(discover(args.dir))
        emit(report)
        return 0 if report["valid"] else 1

    module_filter = None
    if args.modules is not None:
        module_filter = set(m for group in args.modules for m in group)
    try:
        plan = make_plan(args.dir, args.os_name, module_filter)
    except PlanError as err:
        emit({"error": err.kind, "details": err.details}, sys.stderr)
        return 1
    emit(plan)
    return 0


if __name__ == "__main__":
    sys.exit(main())
