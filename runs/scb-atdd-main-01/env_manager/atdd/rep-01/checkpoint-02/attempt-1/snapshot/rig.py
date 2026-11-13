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
SCHEMAS = ("module", "preferences", "dock")
VALUE_TYPES = ("bool", "int", "string", "float")
OS_VERSIONS = ("yosemite", "el_capitan", "sierra", "high_sierra", "mojave",
               "catalina", "big_sur", "monterey", "ventura", "sonoma")
PREF_REQUIRED = ("name", "domain", "key", "value", "value_type",
                 "apply_command")
MULTI_DOCK = "multiple 'dock' schemas found — only one is allowed"
MISSING = object()


# --------------------------------------------------------------------------
# Discovery
# --------------------------------------------------------------------------

class ConfigFile:
    def __init__(self, rel_path, abs_path):
        self.path = rel_path
        self.abs_path = abs_path
        self.data = None
        self.errors = []
        directory = os.path.dirname(rel_path)
        self.module_name = directory if directory else None

    @property
    def schema(self):
        if isinstance(self.data, dict):
            return self.data.get("schema")
        return None

    @property
    def is_module(self):
        return self.module_name is not None and self.schema == "module"


def _parse(abs_path):
    with open(abs_path, "r", encoding="utf-8") as fh:
        text = fh.read()
    if abs_path.endswith(".json"):
        return json.loads(text)
    return yaml.safe_load(text)


def discover(root):
    """Return list of ConfigFile (rig configs and parse failures), sorted."""
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(filenames):
            if not name.endswith(CONFIG_EXTS):
                continue
            abs_path = os.path.join(dirpath, name)
            if not os.path.isfile(abs_path):
                continue
            rel = os.path.relpath(abs_path, root).replace(os.sep, "/")
            cf = ConfigFile(rel, abs_path)
            try:
                data = _parse(abs_path)
            except Exception as exc:  # parse failure -> file-level error
                msg = " ".join(str(exc).split())
                cf.errors.append(f"parse error: {msg}")
                found.append(cf)
                continue
            if not isinstance(data, dict) or "version" not in data:
                continue
            cf.data = data
            found.append(cf)
    found.sort(key=lambda c: c.path)
    return found


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def _is_nonempty_str(v):
    return isinstance(v, str) and v != ""


def _validate_str_list(errors, osobj, key):
    if key not in osobj:
        return
    value = osobj[key]
    if not isinstance(value, list):
        errors.append(f"os.{key}: must be a list")
        return
    for i, item in enumerate(value):
        if not isinstance(item, str):
            errors.append(f"os.{key}[{i}]: must be a string")
        elif item == "":
            errors.append(f"os.{key}[{i}]: must be a non-empty string")


def validate_data(data):
    errors = []

    # 2. version
    version = data.get("version")
    if not isinstance(version, str):
        errors.append("version: must be a string")
    elif version != "1":
        errors.append(f"unsupported version '{version}'")

    # 3. schema
    if "schema" not in data:
        errors.append("schema: required")
        return errors
    schema = data["schema"]
    if not isinstance(schema, str):
        errors.append("schema: must be a string")
        return errors
    if schema not in SCHEMAS:
        errors.append(f"schema: unrecognized schema '{schema}'")
        return errors
    if schema == "preferences":
        errors.extend(_validate_preferences(data))
        return errors
    if schema == "dock":
        errors.extend(_validate_dock(data))
        return errors

    # 4-8. os
    if "os" in data:
        osobj = data["os"]
        if not isinstance(osobj, dict):
            errors.append("os: must be an object")
        else:
            if "name" not in osobj:
                errors.append("os.name: required")
            elif not isinstance(osobj["name"], str):
                errors.append("os.name: must be a string")
            elif osobj["name"] not in OS_NAMES:
                errors.append(
                    f"os.name: unsupported value '{osobj['name']}' "
                    f"(expected one of: {', '.join(OS_NAMES)})"
                )

            if "package_manager" in osobj:
                pm = osobj["package_manager"]
                if not isinstance(pm, str):
                    errors.append("os.package_manager: must be a string")
                elif pm not in PACKAGE_MANAGERS:
                    errors.append(
                        f"os.package_manager: unsupported value '{pm}' "
                        f"(expected one of: {', '.join(PACKAGE_MANAGERS)})"
                    )
            elif "packages" in osobj or "applications" in osobj:
                errors.append(
                    "os.package_manager: required when packages or "
                    "applications are present"
                )

            _validate_str_list(errors, osobj, "packages")
            _validate_str_list(errors, osobj, "applications")

    # 9-13. actions
    if "actions" in data:
        actions = data["actions"]
        if not isinstance(actions, list):
            errors.append("actions: must be a list")
        else:
            for i, action in enumerate(actions):
                errors.extend(_validate_action(i, action))

    return errors


def _validate_preferences(data):
    errors = []
    prefs = data.get("preferences", MISSING)
    if prefs is MISSING:
        return ["preferences: required"]
    if not isinstance(prefs, list):
        return ["preferences: must be a list"]
    for i, entry in enumerate(prefs):
        p = f"preferences[{i}]"
        if not isinstance(entry, dict):
            errors.append(f"{p}: must be an object")
            continue
        for key in PREF_REQUIRED:
            if key not in entry:
                errors.append(f"{p}.{key}: required")
        for key in ("name", "domain", "key", "apply_command"):
            if key in entry and not _is_nonempty_str(entry[key]):
                errors.append(f"{p}.{key}: must be a non-empty string")
        for key in ("check_command", "expected_state"):
            if key in entry and not isinstance(entry[key], str):
                errors.append(f"{p}.{key}: must be a string")
        if "value_type" in entry:
            vt = entry["value_type"]
            if not isinstance(vt, str) or vt not in VALUE_TYPES:
                errors.append(
                    f"{p}.value_type: must be 'bool', 'int', 'string', or "
                    f"'float', got '{vt}'"
                )
        versions_ok = True
        for key in ("min_version", "max_version"):
            if key in entry:
                v = entry[key]
                if not isinstance(v, str) or v not in OS_VERSIONS:
                    errors.append(f"{p}.{key}: unknown version '{v}'")
                    versions_ok = False
        if versions_ok and "min_version" in entry and "max_version" in entry:
            lo, hi = entry["min_version"], entry["max_version"]
            if OS_VERSIONS.index(lo) > OS_VERSIONS.index(hi):
                errors.append(
                    f"{p}: min_version '{lo}' is later than max_version '{hi}'"
                )
        if "enabled" in entry and not isinstance(entry["enabled"], bool):
            errors.append(f"{p}.enabled: must be a boolean")
    return errors


def _validate_dock(data):
    errors = []
    if data.get("os") != "macos":
        errors.append("dock: 'os' is required and must be 'macos'")
    items = data.get("items", MISSING)
    if items is MISSING:
        errors.append("dock.items: required")
    elif not isinstance(items, list):
        errors.append("dock.items: must be a list")
    elif not items:
        errors.append("dock.items: must be a non-empty list")
    else:
        for i, item in enumerate(items):
            if not isinstance(item, str):
                errors.append(f"dock.items[{i}]: must be a string")
            elif item == "":
                errors.append(f"dock.items[{i}]: must be a non-empty string")
    return errors


def _validate_action(i, action):
    p = f"actions[{i}]"
    if not isinstance(action, dict):
        return [f"{p}: must be an object"]
    errors = []

    atype = action.get("type", MISSING)
    if atype is MISSING:
        errors.append(f"{p}.type: required")
        atype = None
    elif not isinstance(atype, str):
        errors.append(f"{p}.type: must be a string")
        atype = None
    elif atype not in ACTION_TYPES:
        errors.append(
            f"{p}.type: unknown type '{atype}' "
            f"(expected one of: {', '.join(ACTION_TYPES)})"
        )
        atype = None

    source = action.get("source", MISSING)
    wildcard = False
    if source is MISSING:
        errors.append(f"{p}.source: required")
    elif not isinstance(source, str):
        errors.append(f"{p}.source: must be a string")
    elif source == "":
        errors.append(f"{p}.source: must be a non-empty string")
    elif source == "*":
        wildcard = True
    elif source.startswith("/"):
        errors.append(f"{p}.source: must be relative to the module directory")

    dest = action.get("destination", MISSING)
    if dest is MISSING:
        if atype in ("link", "copy"):
            errors.append(f"{p}.destination: required for '{atype}' actions")
    elif not isinstance(dest, str):
        errors.append(f"{p}.destination: must be a string")
    elif not (dest.startswith("/") or dest.startswith("~")):
        errors.append(f"{p}.destination: must start with '/' or '~'")
    elif wildcard and not dest.endswith("/"):
        errors.append(
            f"{p}.destination: must end with '/' for wildcard source"
        )

    for key in ("hidden", "elevated"):
        if key in action and not isinstance(action[key], bool):
            errors.append(f"{p}.{key}: must be a boolean")

    return errors


def validate_tree(root):
    configs = discover(root)
    for cf in configs:
        if cf.data is not None:
            cf.errors.extend(validate_data(cf.data))

    # 14. duplicate module schema
    seen = {}
    for cf in configs:
        if cf.is_module:
            if cf.module_name in seen:
                cf.errors.append(
                    f"duplicate 'module' schema in '{cf.module_name}'"
                )
            else:
                seen[cf.module_name] = cf

    docks = [cf for cf in configs if cf.schema == "dock"]
    if len(docks) > 1:
        for cf in docks:
            cf.errors.append(MULTI_DOCK)

    files = []
    for cf in configs:
        entry = {"path": cf.path, "valid": not cf.errors}
        if cf.errors:
            entry["errors"] = list(cf.errors)
        files.append(entry)
    payload = {"valid": all(f["valid"] for f in files), "files": files}
    return payload, configs


# --------------------------------------------------------------------------
# Planning
# --------------------------------------------------------------------------

class PlanError(Exception):
    def __init__(self, kind, details):
        super().__init__(details)
        self.kind = kind
        self.details = details


def _expand_home(path):
    if path.startswith("~"):
        home = os.environ.get("HOME", os.path.expanduser("~"))
        return home + path[1:]
    return path


def _apply_hidden(dest):
    head, tail = os.path.split(dest)
    if tail and not tail.startswith("."):
        return os.path.join(head, "." + tail)
    return dest


def _file_action(atype, source, dest, elevated):
    out = {"type": atype, "source": source}
    if atype != "run":
        out["destination"] = dest
    out["elevated"] = elevated
    return out


def _wildcard_matches(module_dir):
    names = []
    for name in sorted(os.listdir(module_dir)):
        if name.startswith("."):
            continue
        if name.endswith(CONFIG_EXTS):
            continue
        if not os.path.isfile(os.path.join(module_dir, name)):
            continue
        names.append(name)
    return names


def plan_module(name, module_dir, data):
    actions = []
    osobj = data.get("os") or {}
    pm = osobj.get("package_manager")
    for pkg in sorted(osobj.get("packages") or []):
        actions.append({"type": "install_package", "manager": pm, "package": pkg})
    for app in sorted(osobj.get("applications") or []):
        actions.append(
            {"type": "install_application", "manager": pm, "application": app}
        )

    for action in data.get("actions") or []:
        atype = action["type"]
        source = action["source"]
        hidden = action.get("hidden", False)
        elevated = action.get("elevated", False)
        dest = action.get("destination") if atype != "run" else None
        if dest is not None:
            dest = _expand_home(dest)

        if source == "*":
            for fname in _wildcard_matches(module_dir):
                d = None
                if dest is not None:
                    d = dest + fname
                    if hidden:
                        d = _apply_hidden(d)
                actions.append(_file_action(
                    atype, os.path.join(module_dir, fname), d, elevated))
            continue

        src = os.path.normpath(os.path.join(module_dir, source))
        if not os.path.exists(src):
            raise PlanError(
                "file_not_found",
                f"module '{name}': missing source file '{source}'",
            )
        if dest is not None and hidden:
            dest = _apply_hidden(dest)
        actions.append(_file_action(atype, src, dest, elevated))

    return {"name": name, "actions": actions}


def _pref_in_range(entry, os_version):
    if os_version is None:
        return True
    idx = OS_VERSIONS.index(os_version)
    lo = OS_VERSIONS.index(entry.get("min_version", OS_VERSIONS[0]))
    hi = OS_VERSIONS.index(entry.get("max_version", OS_VERSIONS[-1]))
    return lo <= idx <= hi


def _pref_action(entry):
    out = {"type": "set_preference"}
    for key in ("name", "domain", "key", "value", "value_type",
                "apply_command"):
        out[key] = entry[key]
    if "check_command" in entry:
        out["check_command"] = entry["check_command"]
        if "expected_state" in entry:
            out["expected_state"] = entry["expected_state"]
    return out


def _find_conflicts(modules):
    by_dest = {}
    for mod in modules:
        for action in mod["actions"]:
            if action["type"] not in ("link", "copy"):
                continue
            by_dest.setdefault(action["destination"], []).append({
                "module": mod["name"],
                "type": action["type"],
                "source": action["source"],
            })
    conflicts = []
    for dest in sorted(by_dest):
        sources = by_dest[dest]
        if len(sources) < 2:
            continue
        sources.sort(key=lambda s: (s["module"], s["source"], s["type"]))
        conflicts.append({"destination": dest, "sources": sources})
    return conflicts


class ModuleDir:
    def __init__(self, name):
        self.name = name
        self.module = None
        self.preferences = []
        self.dock = None


def build_plan(root, os_filter=None, module_filter=None, os_version=None):
    if os_version is not None and os_version not in OS_VERSIONS:
        raise PlanError("unknown_os_version",
                        f"unknown version '{os_version}'")
    payload, configs = validate_tree(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    if not configs:
        raise PlanError("no_configs", f"no rig config files found in '{root}'")

    abs_root = os.path.abspath(root)
    dirs = {}
    for cf in configs:
        if cf.module_name is None or cf.schema not in SCHEMAS:
            continue
        md = dirs.setdefault(cf.module_name, ModuleDir(cf.module_name))
        if cf.schema == "module":
            md.module = cf.data
        elif cf.schema == "preferences":
            md.preferences.extend(cf.data.get("preferences") or [])
        elif cf.schema == "dock":
            md.dock = cf.data

    out = []
    for name in sorted(dirs):
        md = dirs[name]
        if module_filter is not None and name not in module_filter:
            continue
        include_dock = md.dock is not None
        if os_filter is not None:
            osobj = md.module.get("os") if md.module else None
            if isinstance(osobj, dict) and osobj.get("name") != os_filter:
                continue
            if include_dock and os_filter != "macos":
                include_dock = False
                if md.module is None and not md.preferences:
                    continue
        module_dir = os.path.join(abs_root, *name.split("/"))
        mod = plan_module(name, module_dir, md.module or {})
        for entry in md.preferences:
            if entry.get("enabled", True) is False:
                continue
            if not _pref_in_range(entry, os_version):
                continue
            mod["actions"].append(_pref_action(entry))
        if include_dock:
            mod["actions"].append(
                {"type": "configure_dock", "items": list(md.dock["items"])})
        out.append(mod)

    conflicts = _find_conflicts(out)
    if conflicts:
        raise ConflictError(conflicts)
    return {"modules": out}


class ConflictError(Exception):
    def __init__(self, conflicts):
        super().__init__("conflict")
        self.conflicts = conflicts


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _emit(obj, stream=sys.stdout):
    stream.write(json.dumps(obj, indent=2) + "\n")


def cmd_validate(args):
    payload, _ = validate_tree(args.dir)
    _emit(payload)
    return 0 if payload["valid"] else 1


def cmd_plan(args):
    try:
        plan = build_plan(args.dir, args.os, args.module, args.os_version)
    except ConflictError as exc:
        _emit({"error": "conflict", "conflicts": exc.conflicts}, sys.stderr)
        return 1
    except PlanError as exc:
        _emit({"error": exc.kind, "details": exc.details}, sys.stderr)
        return 1
    _emit(plan)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    pv = sub.add_parser("validate", help="validate rig configs")
    pv.add_argument("dir")
    pv.set_defaults(func=cmd_validate)

    pp = sub.add_parser("plan", help="generate a dry-run plan")
    pp.add_argument("dir")
    pp.add_argument("--os", dest="os", default=None)
    pp.add_argument("--os-version", dest="os_version", default=None)
    pp.add_argument("--module", dest="module", nargs="+", action="extend",
                    default=None)
    pp.set_defaults(func=cmd_plan)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
