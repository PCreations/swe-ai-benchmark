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
SCHEMAS = ("module", "preferences", "dock")
VALUE_TYPES = ("bool", "int", "string", "float")
OS_VERSIONS = ("yosemite", "el_capitan", "sierra", "high_sierra", "mojave",
               "catalina", "big_sur", "monterey", "ventura", "sonoma")


# ---------------------------------------------------------------- discovery

class Discovered(object):
    def __init__(self, rel, abspath, data=None, parse_error=None):
        self.rel = rel
        self.abspath = abspath
        self.data = data
        self.parse_error = parse_error
        self.errors = []

    @property
    def module_dir(self):
        d = os.path.dirname(self.rel)
        return d  # "" for root


def _load(path):
    with open(path, "rb") as fh:
        raw = fh.read()
    text = raw.decode("utf-8")
    if path.lower().endswith(".json"):
        return json.loads(text)
    return yaml.safe_load(text)


def discover(root):
    found = []
    if not os.path.isdir(root):
        return found
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(filenames):
            if not name.lower().endswith(CONFIG_EXTS):
                continue
            full = os.path.join(dirpath, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            try:
                data = _load(full)
            except Exception as exc:  # noqa: BLE001
                msg = str(exc).strip().replace("\n", " ") or exc.__class__.__name__
                found.append(Discovered(rel, full, parse_error="parse error: " + msg))
                continue
            if isinstance(data, dict) and "version" in data:
                found.append(Discovered(rel, full, data=data))
    found.sort(key=lambda d: d.rel)
    return found


# ---------------------------------------------------------------- validation

def _fmt(value):
    if isinstance(value, str):
        return value
    return json.dumps(value)


def _is_nonempty_str(v):
    return isinstance(v, str) and v != ""


def validate_config(data):
    errs = []

    # version
    version = data.get("version")
    if not isinstance(version, str):
        errs.append("version: must be a string")
    elif version != "1":
        errs.append("unsupported version '%s'" % version)

    # schema
    if "schema" not in data:
        errs.append("schema: required")
    elif not isinstance(data["schema"], str):
        errs.append("schema: must be a string")
    elif data["schema"] not in SCHEMAS:
        errs.append("unsupported schema '%s'" % data["schema"])

    schema = data.get("schema")
    if schema == "preferences":
        errs.extend(_validate_preferences(data))
        return errs
    if schema == "dock":
        errs.extend(_validate_dock(data))
        return errs

    # os
    if "os" in data:
        osv = data["os"]
        if not isinstance(osv, dict):
            errs.append("os: must be an object")
        else:
            if "name" not in osv:
                errs.append("os.name: required")
            elif not isinstance(osv["name"], str):
                errs.append("os.name: must be a string")
            elif osv["name"] not in OS_NAMES:
                errs.append("os.name: unsupported value '%s' (must be one of: %s)"
                            % (osv["name"], ", ".join(OS_NAMES)))

            needs_pm = "packages" in osv or "applications" in osv
            if "package_manager" in osv:
                pm = osv["package_manager"]
                if not isinstance(pm, str):
                    errs.append("os.package_manager: must be a string")
                elif pm not in PACKAGE_MANAGERS:
                    errs.append("os.package_manager: unsupported value '%s' (must be one of: %s)"
                                % (pm, ", ".join(PACKAGE_MANAGERS)))
            elif needs_pm:
                errs.append("os.package_manager: required when packages or applications are present")

            for key in ("packages", "applications"):
                if key not in osv:
                    continue
                items = osv[key]
                if not isinstance(items, list):
                    errs.append("os.%s: must be a list" % key)
                    continue
                for i, item in enumerate(items):
                    if not isinstance(item, str):
                        errs.append("os.%s[%d]: must be a string" % (key, i))
                    elif item == "":
                        errs.append("os.%s[%d]: must be a non-empty string (must not be empty)" % (key, i))

    # actions
    if "actions" in data:
        actions = data["actions"]
        if not isinstance(actions, list):
            errs.append("actions: must be a list")
        else:
            for i, act in enumerate(actions):
                p = "actions[%d]" % i
                if not isinstance(act, dict):
                    errs.append("%s: must be an object" % p)
                    continue
                errs.extend(_validate_action(p, act))
    return errs


def _validate_preferences(data):
    errs = []
    if "preferences" not in data:
        errs.append("preferences: required")
        return errs
    prefs = data["preferences"]
    if not isinstance(prefs, list):
        errs.append("preferences: must be a list")
        return errs
    for i, pref in enumerate(prefs):
        p = "preferences[%d]" % i
        if not isinstance(pref, dict):
            errs.append("%s: must be an object" % p)
            continue
        for key in ("name", "domain", "key"):
            if key not in pref:
                errs.append("%s.%s: required" % (p, key))
            elif not _is_nonempty_str(pref[key]):
                errs.append("%s.%s: must be a non-empty string" % (p, key))
        if "value" not in pref:
            errs.append("%s.value: required" % p)
        if "value_type" not in pref:
            errs.append("%s.value_type: required" % p)
        elif not isinstance(pref["value_type"], str) or pref["value_type"] not in VALUE_TYPES:
            errs.append("%s.value_type: must be 'bool', 'int', 'string', or 'float', got '%s'"
                        % (p, _fmt(pref["value_type"])))
        if "apply_command" not in pref:
            errs.append("%s.apply_command: required" % p)
        elif not _is_nonempty_str(pref["apply_command"]):
            errs.append("%s.apply_command: must be a non-empty string" % p)
        for key in ("check_command", "expected_state"):
            if key in pref and not isinstance(pref[key], str):
                errs.append("%s.%s: must be a string" % (p, key))
        ok_versions = True
        for key in ("min_version", "max_version"):
            if key in pref:
                v = pref[key]
                if not isinstance(v, str) or v not in OS_VERSIONS:
                    errs.append("%s.%s: unknown version '%s'" % (p, key, _fmt(v)))
                    ok_versions = False
        if ok_versions and "min_version" in pref and "max_version" in pref:
            if OS_VERSIONS.index(pref["min_version"]) > OS_VERSIONS.index(pref["max_version"]):
                errs.append("%s: min_version '%s' is later than max_version '%s'"
                            % (p, pref["min_version"], pref["max_version"]))
        if "enabled" in pref and not isinstance(pref["enabled"], bool):
            errs.append("%s.enabled: must be a boolean" % p)
    return errs


def _validate_dock(data):
    errs = []
    if data.get("os") != "macos":
        errs.append("dock: 'os' is required and must be 'macos'")
    if "items" not in data:
        errs.append("dock.items: required")
    else:
        items = data["items"]
        if not isinstance(items, list) or not items:
            errs.append("dock.items: must be a non-empty list of strings")
        else:
            for i, item in enumerate(items):
                if not _is_nonempty_str(item):
                    errs.append("dock.items[%d]: must be a non-empty string" % i)
    return errs


def _validate_action(p, act):
    errs = []
    atype = None
    if "type" not in act:
        errs.append("%s.type: required" % p)
    elif not isinstance(act["type"], str):
        errs.append("%s.type: must be a string" % p)
    elif act["type"] not in ACTION_TYPES:
        errs.append("%s.type: unsupported action type '%s'" % (p, act["type"]))
    else:
        atype = act["type"]

    source = act.get("source")
    wildcard = False
    if "source" not in act:
        errs.append("%s.source: required" % p)
    elif not isinstance(source, str):
        errs.append("%s.source: must be a string" % p)
    elif source == "":
        errs.append("%s.source: must be a non-empty string (must not be empty)" % p)
    elif source == "*":
        wildcard = True
    elif source.startswith("/"):
        errs.append("%s.source: must be module-relative and must not start with '/' (absolute path not allowed), got '%s'" % (p, source))

    if "destination" not in act:
        if atype in ("link", "copy"):
            errs.append("%s.destination: required for '%s' actions" % (p, atype))
    else:
        dest = act["destination"]
        if not isinstance(dest, str):
            errs.append("%s.destination: must be a string" % p)
        elif not (dest.startswith("/") or dest.startswith("~")):
            errs.append("%s.destination: must be absolute or start with '~', got '%s'" % (p, dest))
        elif wildcard and not dest.endswith("/"):
            errs.append("%s.destination: must end with '/' for wildcard source" % p)

    for key in ("hidden", "elevated"):
        if key in act and not isinstance(act[key], bool):
            errs.append("%s.%s: must be a boolean" % (p, key))
    return errs


def run_validation(root):
    configs = discover(root)
    for c in configs:
        if c.parse_error is not None:
            c.errors.append(c.parse_error)
        else:
            c.errors.extend(validate_config(c.data))

    # duplicate module schema check
    by_dir = {}
    for c in configs:
        if c.parse_error is not None or c.module_dir == "":
            continue
        if c.data.get("schema") == "module":
            by_dir.setdefault(c.module_dir, []).append(c)
    for mod, members in by_dir.items():
        if len(members) > 1:
            for c in members:
                c.errors.append("duplicate 'module' schema in '%s'" % mod)

    docks = [c for c in configs
             if c.parse_error is None and c.data.get("schema") == "dock"]
    if len(docks) > 1:
        for c in docks:
            c.errors.append("multiple 'dock' schemas found — only one is allowed")

    files = []
    all_valid = True
    for c in configs:
        entry = {"path": c.rel, "valid": not c.errors}
        if c.errors:
            entry["errors"] = list(c.errors)
            all_valid = False
        files.append(entry)
    return configs, {"valid": all_valid, "files": files}


# ---------------------------------------------------------------- planning

class PlanError(Exception):
    def __init__(self, kind, details):
        Exception.__init__(self, kind)
        self.kind = kind
        self.details = details


def _resolve_dest(dest):
    if dest.startswith("~"):
        home = os.environ.get("HOME") or os.path.expanduser("~")
        dest = home.rstrip("/") + dest[1:] if dest != "~" else home
        if dest == "":
            dest = "/"
    return dest


def _hide(path):
    head, tail = os.path.split(path)
    if tail and not tail.startswith("."):
        return os.path.join(head, "." + tail)
    return path


def _dest_join(dest_dir, filename):
    return dest_dir + filename


def plan_module(name, mod_dir, data):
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
        dest = act.get("destination") if atype != "run" else None

        if source == "*":
            try:
                names = sorted(os.listdir(mod_dir))
            except OSError:
                names = []
            matches = [
                n for n in names
                if os.path.isfile(os.path.join(mod_dir, n))
                and not n.startswith(".")
                and not n.lower().endswith(CONFIG_EXTS)
            ]
            pairs = []
            for n in matches:
                src = os.path.join(mod_dir, n)
                d = None
                if dest is not None:
                    fname = n
                    if hidden and not fname.startswith("."):
                        fname = "." + fname
                    d = _dest_join(_resolve_dest(dest), fname)
                pairs.append((src, d))
        else:
            src = os.path.normpath(os.path.join(mod_dir, source))
            if not os.path.exists(src):
                raise PlanError(
                    "file_not_found",
                    "module '%s': missing source file '%s'" % (name, source),
                )
            d = None
            if dest is not None:
                d = _resolve_dest(dest)
                if len(d) > 1:
                    d = d.rstrip("/") or "/"
                if hidden:
                    d = _hide(d)
            pairs = [(src, d)]

        for src, d in pairs:
            if atype == "run":
                actions.append({"type": "run", "source": src, "elevated": elevated})
            else:
                actions.append({"type": atype, "source": src, "destination": d,
                                "elevated": elevated})
    return {"name": name, "actions": actions}


def build_plan(root, os_filter, module_filter, os_version=None):
    if os_version is not None and os_version not in OS_VERSIONS:
        raise PlanError("unknown_os_version", "unknown version '%s'" % os_version)
    configs, payload = run_validation(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    if not configs:
        raise PlanError("no_configs", "no valid rig config files discovered in '%s'" % root)

    root_abs = os.path.abspath(root)
    modules = {}
    for c in configs:
        schema = c.data.get("schema")
        if c.module_dir == "" or schema not in SCHEMAS:
            continue
        entry = modules.setdefault(c.module_dir, {"module": None, "prefs": [], "dock": None,
                                                  "has_prefs": False})
        if schema == "module":
            entry["module"] = c.data
        elif schema == "preferences":
            entry["has_prefs"] = True
            entry["prefs"].extend(c.data.get("preferences") or [])
        elif schema == "dock":
            entry["dock"] = c.data

    wanted = set(module_filter) if module_filter is not None else None
    result = []
    for name in sorted(modules):
        entry = modules[name]
        if wanted is not None and name not in wanted:
            continue
        data = entry["module"]
        dock = entry["dock"]
        has_prefs = entry["has_prefs"]
        if os_filter is not None:
            if data is not None:
                osv = data.get("os")
                if osv is not None and osv.get("name") != os_filter:
                    continue
            if dock is not None and os_filter != "macos":
                dock = None
                if data is None and not has_prefs:
                    # dock-only module excluded by --os
                    continue
        mod_dir = os.path.join(root_abs, *name.split("/"))
        planned = plan_module(name, mod_dir, data or {})
        actions = planned["actions"]
        for pref in entry["prefs"]:
            if not _pref_selected(pref, os_version):
                continue
            actions.append(_pref_action(pref))
        if dock is not None:
            actions.append({"type": "configure_dock", "items": list(dock["items"])})
        result.append(planned)

    conflicts = _find_conflicts(result)
    if conflicts:
        raise ConflictError(conflicts)
    return {"modules": result}


class ConflictError(Exception):
    def __init__(self, conflicts):
        Exception.__init__(self, "conflict")
        self.conflicts = conflicts


def _pref_selected(pref, os_version):
    if pref.get("enabled", True) is False:
        return False
    if os_version is None:
        return True
    idx = OS_VERSIONS.index(os_version)
    lo = OS_VERSIONS.index(pref["min_version"]) if "min_version" in pref else 0
    hi = OS_VERSIONS.index(pref["max_version"]) if "max_version" in pref else len(OS_VERSIONS) - 1
    return lo <= idx <= hi


def _pref_action(pref):
    act = {"type": "set_preference"}
    for key in ("name", "domain", "key", "value", "value_type", "apply_command"):
        act[key] = pref[key]
    if "check_command" in pref:
        act["check_command"] = pref["check_command"]
        if "expected_state" in pref:
            act["expected_state"] = pref["expected_state"]
    return act


def _find_conflicts(modules):
    by_dest = {}
    for mod in modules:
        for act in mod["actions"]:
            if act["type"] not in ("link", "copy"):
                continue
            by_dest.setdefault(act["destination"], []).append(
                {"module": mod["name"], "type": act["type"], "source": act["source"]})
    conflicts = []
    for dest in sorted(by_dest):
        sources = by_dest[dest]
        if len(sources) > 1:
            sources.sort(key=lambda s: (s["module"], s["source"], s["type"]))
            conflicts.append({"destination": dest, "sources": sources})
    return conflicts


# ---------------------------------------------------------------- CLI

def _emit(obj, stream=None):
    stream = stream or sys.stdout
    stream.write(json.dumps(obj, indent=2) + "\n")
    stream.flush()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig")
    sub = parser.add_subparsers(dest="command")
    sub.required = True

    p_val = sub.add_parser("validate")
    p_val.add_argument("dir")

    p_plan = sub.add_parser("plan")
    p_plan.add_argument("dir")
    p_plan.add_argument("--os", dest="os_name", default=None)
    p_plan.add_argument("--module", dest="modules", nargs="+", action="extend", default=None)
    p_plan.add_argument("--os-version", dest="os_version", default=None)

    args = parser.parse_args(argv)

    if args.command == "validate":
        _, payload = run_validation(args.dir)
        _emit(payload)
        return 0 if payload["valid"] else 1

    try:
        plan = build_plan(args.dir, args.os_name, args.modules, args.os_version)
    except PlanError as exc:
        _emit({"error": exc.kind, "details": exc.details}, sys.stderr)
        return 1
    except ConflictError as exc:
        _emit({"error": "conflict", "conflicts": exc.conflicts}, sys.stderr)
        return 1
    _emit(plan)
    return 0


if __name__ == "__main__":
    sys.exit(main())
