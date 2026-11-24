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

def _parse_file(path):
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    if path.lower().endswith(".json"):
        return json.loads(text)
    return yaml.safe_load(text)


def discover(root):
    """Return list of dicts: {rel, abs, data, parse_error} for rig configs."""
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
                data = _parse_file(full)
            except Exception as exc:  # parse/decoding errors
                msg = " ".join(str(exc).split())
                found.append({"rel": rel, "abs": full, "data": None,
                              "parse_error": "parse error: %s" % msg})
                continue
            if not isinstance(data, dict) or "version" not in data:
                continue
            found.append({"rel": rel, "abs": full, "data": data,
                          "parse_error": None})
    found.sort(key=lambda f: f["rel"])
    return found


def module_name_of(rel):
    d = os.path.dirname(rel)
    return d  # "" for root-level


# --------------------------------------------------------------- validation

def _q(v):
    return "'%s'" % (v,)


def _is_nonempty_str(v):
    return isinstance(v, str) and v.strip() != ""


def validate_config(data):
    errors = []

    # 2. version
    version = data.get("version")
    if not isinstance(version, str):
        errors.append("version: must be a string")
    elif version != "1":
        errors.append("unsupported version %s" % _q(version))

    # 3. schema
    if "schema" not in data:
        errors.append("schema: required")
    elif not isinstance(data["schema"], str):
        errors.append("schema: must be a string")
    elif data["schema"] not in SCHEMAS:
        errors.append("unsupported schema %s" % _q(data["schema"]))
    elif data["schema"] == "preferences":
        return errors + validate_preferences(data)
    elif data["schema"] == "dock":
        return errors + validate_dock(data)

    # 4-8. os
    if "os" in data:
        osv = data["os"]
        if not isinstance(osv, dict):
            errors.append("os: must be an object")
        else:
            if "name" not in osv:
                errors.append("os.name: required")
            elif not isinstance(osv["name"], str):
                errors.append("os.name: must be a string")
            elif osv["name"] not in OS_NAMES:
                errors.append("os.name: unsupported os %s (expected 'macos' or 'linux')" % _q(osv["name"]))

            if "package_manager" in osv:
                pm = osv["package_manager"]
                if not isinstance(pm, str):
                    errors.append("os.package_manager: must be a string")
                elif pm not in PACKAGE_MANAGERS:
                    errors.append("os.package_manager: unsupported package manager %s (expected 'brew', 'apt' or 'yum')" % _q(pm))
            elif "packages" in osv or "applications" in osv:
                errors.append("os.package_manager: required when packages or applications are present")

            for key in ("packages", "applications"):
                if key not in osv:
                    continue
                items = osv[key]
                if not isinstance(items, list):
                    errors.append("os.%s: must be a list" % key)
                    continue
                for i, item in enumerate(items):
                    if not _is_nonempty_str(item):
                        errors.append("os.%s[%d]: must be a non-empty string" % (key, i))

    # 9-13. actions
    if "actions" in data:
        actions = data["actions"]
        if not isinstance(actions, list):
            errors.append("actions: must be a list")
        else:
            for i, act in enumerate(actions):
                p = "actions[%d]" % i
                if not isinstance(act, dict):
                    errors.append("%s: must be an object" % p)
                    continue
                atype = act.get("type")
                if "type" not in act:
                    errors.append("%s.type: required" % p)
                    atype = None
                elif not isinstance(atype, str):
                    errors.append("%s.type: must be a string" % p)
                    atype = None
                elif atype not in ACTION_TYPES:
                    errors.append("%s.type: unsupported action type %s" % (p, _q(atype)))
                    atype = None

                src = act.get("source")
                wildcard = False
                if "source" not in act:
                    errors.append("%s.source: required" % p)
                elif not isinstance(src, str):
                    errors.append("%s.source: must be a string" % p)
                elif src.strip() == "":
                    errors.append("%s.source: must be a non-empty string" % p)
                elif src == "*":
                    wildcard = True
                elif src.startswith("/"):
                    errors.append("%s.source: must be module-relative (must not start with '/')" % p)

                if "destination" not in act:
                    if atype in ("link", "copy"):
                        errors.append("%s.destination: required" % p)
                else:
                    dst = act["destination"]
                    if not isinstance(dst, str):
                        errors.append("%s.destination: must be a string" % p)
                    elif not (dst.startswith("/") or dst.startswith("~")):
                        errors.append("%s.destination: must start with '/' or '~'" % p)
                    elif wildcard and not dst.endswith("/"):
                        errors.append("%s.destination: must end with '/' for wildcard source" % p)

                for flag in ("hidden", "elevated"):
                    if flag in act and not isinstance(act[flag], bool):
                        errors.append("%s.%s: must be a boolean" % (p, flag))
    return errors


def validate_preferences(data):
    errors = []
    if "preferences" not in data:
        errors.append("preferences: required")
        return errors
    prefs = data["preferences"]
    if not isinstance(prefs, list):
        errors.append("preferences: must be a list")
        return errors
    for i, pref in enumerate(prefs):
        p = "preferences[%d]" % i
        if not isinstance(pref, dict):
            errors.append("%s: must be an object" % p)
            continue
        for key in ("name", "domain", "key", "apply_command"):
            if key not in pref:
                errors.append("%s.%s: required" % (p, key))
            elif not _is_nonempty_str(pref[key]):
                errors.append("%s.%s: must be a non-empty string" % (p, key))
        if "value" not in pref:
            errors.append("%s.value: required" % p)
        if "value_type" not in pref:
            errors.append("%s.value_type: required" % p)
        elif not isinstance(pref["value_type"], str) or pref["value_type"] not in VALUE_TYPES:
            errors.append("%s.value_type: must be 'bool', 'int', 'string', or 'float', got %s"
                          % (p, _q(pref["value_type"])))
        for key in ("check_command", "expected_state"):
            if key in pref and not isinstance(pref[key], str):
                errors.append("%s.%s: must be a string" % (p, key))
        good = {}
        for key in ("min_version", "max_version"):
            if key in pref:
                v = pref[key]
                if not isinstance(v, str) or v not in OS_VERSIONS:
                    errors.append("%s.%s: unknown version %s" % (p, key, _q(v)))
                else:
                    good[key] = v
        if len(good) == 2 and OS_VERSIONS.index(good["min_version"]) > OS_VERSIONS.index(good["max_version"]):
            errors.append("%s: min_version %s is later than max_version %s"
                          % (p, _q(good["min_version"]), _q(good["max_version"])))
        if "enabled" in pref and not isinstance(pref["enabled"], bool):
            errors.append("%s.enabled: must be a boolean" % p)
    return errors


def validate_dock(data):
    errors = []
    if data.get("os") != "macos":
        errors.append("dock: 'os' is required and must be 'macos'")
    items = data.get("items")
    if not isinstance(items, list) or not items or \
            not all(isinstance(it, str) for it in items):
        errors.append("dock.items: must be a non-empty list of strings")
    return errors


def run_validation(root):
    found = discover(root)
    per_file = {}
    for f in found:
        if f["parse_error"]:
            per_file[f["rel"]] = [f["parse_error"]]
        else:
            per_file[f["rel"]] = validate_config(f["data"])

    # 14. duplicate module schema
    by_dir = {}
    for f in found:
        if f["data"] is not None and f["data"].get("schema") == "module":
            mod = module_name_of(f["rel"])
            if mod == "":
                continue
            by_dir.setdefault(mod, []).append(f["rel"])
    for mod, rels in by_dir.items():
        if len(rels) > 1:
            for rel in rels:
                per_file[rel].append("duplicate 'module' schema in %s" % _q(mod))

    docks = [f["rel"] for f in found
             if f["data"] is not None and f["data"].get("schema") == "dock"]
    if len(docks) > 1:
        for rel in docks:
            per_file[rel].append("multiple 'dock' schemas found \u2014 only one is allowed")

    files = []
    all_valid = True
    for f in found:
        errs = per_file[f["rel"]]
        entry = {"path": f["rel"], "valid": not errs}
        if errs:
            entry["errors"] = errs
            all_valid = False
        files.append(entry)
    return {"valid": all_valid, "files": files}, found


# ----------------------------------------------------------------- planning

class FileNotFound(Exception):
    pass


def expand_home(path):
    if path.startswith("~"):
        home = os.environ.get("HOME") or os.path.expanduser("~")
        rest = path[1:]
        if rest and not rest.startswith("/"):
            rest = "/" + rest
        return home.rstrip("/") + rest if rest else home
    return path


def _hide(dest, hidden):
    if not hidden:
        return dest
    head, base = os.path.split(dest)
    if base and not base.startswith("."):
        base = "." + base
    return os.path.join(head, base) if head else base


def plan_module(name, mod_dir, data):
    out = []
    osv = data.get("os") or {}
    pm = osv.get("package_manager")
    for pkg in sorted(osv.get("packages") or []):
        out.append({"type": "install_package", "manager": pm, "package": pkg})
    for app in sorted(osv.get("applications") or []):
        out.append({"type": "install_application", "manager": pm, "application": app})

    for act in data.get("actions") or []:
        atype = act["type"]
        src = act["source"]
        hidden = act.get("hidden", False)
        elevated = act.get("elevated", False)
        dst = act.get("destination")
        if src == "*":
            try:
                names = sorted(os.listdir(mod_dir))
            except OSError:
                names = []
            matches = [n for n in names
                       if os.path.isfile(os.path.join(mod_dir, n))
                       and not n.startswith(".")
                       and not n.lower().endswith(CONFIG_EXTS)]
            pairs = []
            for n in matches:
                d = None
                if atype != "run":
                    fname = n
                    if hidden and not fname.startswith("."):
                        fname = "." + fname
                    d = expand_home(dst) + fname
                pairs.append((os.path.join(mod_dir, n), d))
        else:
            abs_src = os.path.normpath(os.path.join(mod_dir, src))
            if not os.path.exists(abs_src):
                raise FileNotFound("module %s: missing source file %s" % (_q(name), _q(src)))
            d = None
            if atype != "run":
                d = expand_home(dst)
                if len(d) > 1:
                    d = d.rstrip("/") or "/"
                d = _hide(d, hidden)
            pairs = [(abs_src, d)]
        for s, d in pairs:
            entry = {"type": atype, "source": s}
            if atype != "run":
                entry["destination"] = d
            entry["elevated"] = elevated
            out.append(entry)
    return out


def _version_ok(pref, os_version):
    if os_version is None:
        return True
    idx = OS_VERSIONS.index(os_version)
    lo = OS_VERSIONS.index(pref["min_version"]) if "min_version" in pref else 0
    hi = OS_VERSIONS.index(pref["max_version"]) if "max_version" in pref else len(OS_VERSIONS) - 1
    return lo <= idx <= hi


def plan_preferences(prefs, os_version):
    out = []
    for pref in prefs:
        if pref.get("enabled", True) is False:
            continue
        if not _version_ok(pref, os_version):
            continue
        entry = {"type": "set_preference"}
        for key in ("name", "domain", "key", "value", "value_type", "apply_command"):
            entry[key] = pref[key]
        if "check_command" in pref:
            entry["check_command"] = pref["check_command"]
            if "expected_state" in pref:
                entry["expected_state"] = pref["expected_state"]
        out.append(entry)
    return out


def build_plan(root, found, os_filter, module_filter, os_version=None):
    root_abs = os.path.abspath(root)
    dirs = {}
    for f in found:
        data = f["data"]
        if data is None:
            continue
        schema = data.get("schema")
        if schema not in SCHEMAS:
            continue
        name = module_name_of(f["rel"])
        if name == "":
            continue
        dirs.setdefault(name, {"module": None, "preferences": [], "dock": None})
        if schema == "preferences":
            dirs[name]["preferences"].append(data)
        else:
            dirs[name][schema] = data

    result = []
    for name in sorted(dirs):
        if module_filter is not None and name not in module_filter:
            continue
        parts = dirs[name]
        mod = parts["module"]
        dock = parts["dock"]
        if os_filter is not None:
            if mod is not None:
                osv = mod.get("os")
                if osv is not None and osv.get("name") != os_filter:
                    continue
            if dock is not None and os_filter != "macos":
                dock = None
        if mod is None and dock is None and not parts["preferences"]:
            continue
        mod_dir = os.path.join(root_abs, *name.split("/"))
        actions = []
        if mod is not None:
            actions.extend(plan_module(name, mod_dir, mod))
        for pdata in parts["preferences"]:
            actions.extend(plan_preferences(pdata.get("preferences") or [], os_version))
        if dock is not None:
            actions.append({"type": "configure_dock", "items": list(dock["items"])})
        result.append({"name": name, "actions": actions})
    return {"modules": result}


def find_conflicts(plan):
    by_dest = {}
    for mod in plan["modules"]:
        for act in mod["actions"]:
            if act["type"] in ("link", "copy"):
                by_dest.setdefault(act["destination"], []).append(
                    {"module": mod["name"], "type": act["type"], "source": act["source"]})
    conflicts = []
    for dest in sorted(by_dest):
        srcs = by_dest[dest]
        if len(srcs) > 1:
            srcs.sort(key=lambda e: (e["module"], e["source"], e["type"]))
            conflicts.append({"destination": dest, "sources": srcs})
    return conflicts


# ---------------------------------------------------------------------- cli

def _fail(error, details):
    sys.stderr.write(json.dumps({"error": error, "details": details}) + "\n")
    return 1


def cmd_validate(args):
    payload, _ = run_validation(args.dir)
    print(json.dumps(payload))
    return 0 if payload["valid"] else 1


def cmd_plan(args):
    if args.os_version is not None and args.os_version not in OS_VERSIONS:
        return _fail("unknown_os_version", "unknown version %s" % _q(args.os_version))
    payload, found = run_validation(args.dir)
    if not payload["valid"]:
        return _fail("validation_failed", payload)
    if not found:
        return _fail("no_configs", "no rig config files discovered in '%s'" % args.dir)
    module_filter = None
    if args.module is not None:
        module_filter = set()
        for group in args.module:
            module_filter.update(group)
    try:
        plan = build_plan(args.dir, found, args.os, module_filter, args.os_version)
    except FileNotFound as exc:
        return _fail("file_not_found", str(exc))
    conflicts = find_conflicts(plan)
    if conflicts:
        sys.stderr.write(json.dumps({"error": "conflict", "conflicts": conflicts}) + "\n")
        return 1
    print(json.dumps(plan))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig")
    sub = parser.add_subparsers(dest="command")
    sub.required = True
    pv = sub.add_parser("validate")
    pv.add_argument("dir")
    pp = sub.add_parser("plan")
    pp.add_argument("dir")
    pp.add_argument("--os", default=None)
    pp.add_argument("--os-version", dest="os_version", default=None)
    pp.add_argument("--module", nargs="+", action="append", default=None)
    args = parser.parse_args(argv)
    if args.command == "validate":
        return cmd_validate(args)
    return cmd_plan(args)


if __name__ == "__main__":
    sys.exit(main())
