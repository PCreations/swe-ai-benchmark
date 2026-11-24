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
    if path.lower().endswith(".json"):
        return json.loads(text)
    return yaml.safe_load(text)


def discover(root):
    """Return list of dicts: {path, abs, dir_rel, data, errors}."""
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(filenames):
            if not name.lower().endswith(CONFIG_EXTS):
                continue
            abspath = os.path.join(dirpath, name)
            if not os.path.isfile(abspath):
                continue
            rel = os.path.relpath(abspath, root).replace(os.sep, "/")
            dir_rel = os.path.dirname(rel)
            entry = {"path": rel, "abs": abspath, "dir_rel": dir_rel,
                     "data": None, "errors": []}
            try:
                data = parse_file(abspath)
            except Exception as exc:  # parse error of any kind
                msg = " ".join(str(exc).split())
                entry["errors"].append("parse error: %s" % msg)
                found.append(entry)
                continue
            if not isinstance(data, dict) or "version" not in data:
                continue  # not a rig config
            entry["data"] = data
            found.append(entry)
    found.sort(key=lambda e: e["path"])
    return found


# ---------------------------------------------------------------- validation

def is_nonempty_str(v):
    return isinstance(v, str) and v != ""


def validate_str_list(value, field, errors):
    if not isinstance(value, list):
        errors.append("%s: must be a list" % field)
        return
    for i, item in enumerate(value):
        if not isinstance(item, str):
            errors.append("%s[%d]: must be a string" % (field, i))
        elif item.strip() == "":
            errors.append("%s[%d]: must be a non-empty string (empty string not allowed)" % (field, i))


def validate_config(data):
    errors = []
    # version
    version = data.get("version")
    if not isinstance(version, str):
        errors.append("version: must be a string")
    elif version != "1":
        errors.append("unsupported version '%s'" % version)

    # schema
    if "schema" not in data:
        errors.append("schema: required")
    elif not isinstance(data["schema"], str):
        errors.append("schema: must be a string")
    elif data["schema"] != "module":
        errors.append("unsupported schema '%s'" % data["schema"])

    # os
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
                errors.append("os.name: unsupported os.name '%s' (invalid value; must be one of: macos, linux)" % osv["name"])

            needs_pm = "packages" in osv or "applications" in osv
            if "package_manager" in osv:
                pm = osv["package_manager"]
                if not isinstance(pm, str):
                    errors.append("os.package_manager: must be a string")
                elif pm not in PACKAGE_MANAGERS:
                    errors.append(
                        "os.package_manager: unsupported package_manager '%s' "
                        "(invalid value; must be one of: brew, apt, yum)" % pm)
            elif needs_pm:
                errors.append("os.package_manager: required when packages "
                              "or applications are present")

            if "packages" in osv:
                validate_str_list(osv["packages"], "os.packages", errors)
            if "applications" in osv:
                validate_str_list(osv["applications"], "os.applications",
                                  errors)

    # actions
    if "actions" in data:
        actions = data["actions"]
        if not isinstance(actions, list):
            errors.append("actions: must be a list")
        else:
            for i, act in enumerate(actions):
                validate_action(act, i, errors)
    return errors


def validate_action(act, i, errors):
    p = "actions[%d]" % i
    if not isinstance(act, dict):
        errors.append("%s: must be an object" % p)
        return
    atype = act.get("type")
    if "type" not in act:
        errors.append("%s.type: required" % p)
        atype = None
    elif not isinstance(atype, str):
        errors.append("%s.type: must be a string" % p)
        atype = None
    elif atype not in ACTION_TYPES:
        errors.append("%s.type: unknown type '%s'" % (p, atype))
        atype = None

    source = act.get("source")
    wildcard = False
    if "source" not in act:
        errors.append("%s.source: required" % p)
    elif not isinstance(source, str):
        errors.append("%s.source: must be a string" % p)
    elif source.strip() == "":
        errors.append("%s.source: must be a non-empty string (empty string not allowed)" % p)
    elif source == "*":
        wildcard = True
    elif source.startswith("/"):
        errors.append("%s.source: must be module-relative and not start with '/' "
                      "(absolute source paths are not allowed)" % p)

    if "destination" not in act:
        if atype in ("link", "copy"):
            errors.append("%s.destination: required" % p)
    else:
        dest = act["destination"]
        if not isinstance(dest, str):
            errors.append("%s.destination: must be a string" % p)
        elif not (dest.startswith("/") or dest.startswith("~")):
            errors.append("%s.destination: must be an absolute path or "
                          "start with '~'" % p)
        elif wildcard and not dest.endswith("/"):
            errors.append("%s.destination: must end with '/' for wildcard "
                          "source" % p)

    for flag in ("hidden", "elevated"):
        if flag in act and not isinstance(act[flag], bool):
            errors.append("%s.%s: must be a boolean" % (p, flag))


def validate_tree(root):
    entries = discover(root)
    for e in entries:
        if e["data"] is not None:
            e["errors"].extend(validate_config(e["data"]))
    # duplicate module schema check
    seen = {}
    for e in entries:
        data = e["data"]
        if data is None or e["dir_rel"] == "":
            continue
        if data.get("schema") != "module":
            continue
        name = e["dir_rel"]
        if name in seen:
            e["errors"].append("duplicate 'module' schema in '%s'" % name)
        else:
            seen[name] = e
    files = []
    all_valid = True
    for e in entries:
        item = {"path": e["path"], "valid": not e["errors"]}
        if e["errors"]:
            item["errors"] = list(e["errors"])
            all_valid = False
        files.append(item)
    payload = {"valid": all_valid, "files": files}
    return payload, entries


# ---------------------------------------------------------------- planning

class PlanError(Exception):
    def __init__(self, kind, details):
        super().__init__(details)
        self.kind = kind
        self.details = details


def expand_home(path):
    if path.startswith("~"):
        home = os.environ.get("HOME") or os.path.expanduser("~")
        rest = path[1:]
        if rest and not rest.startswith("/"):
            rest = "/" + rest
        path = home.rstrip("/") + rest if rest else home
    return path


def finalize_dest(dest, hidden):
    dest = os.path.normpath(dest)
    if hidden:
        head, tail = os.path.split(dest)
        if tail and not tail.startswith("."):
            dest = os.path.join(head, "." + tail)
    return dest


def build_module_actions(name, module_dir, data):
    actions = []
    osv = data.get("os") or {}
    pm = osv.get("package_manager")
    for pkg in sorted(osv.get("packages") or []):
        actions.append({"type": "install_package", "manager": pm,
                        "package": pkg})
    for app in sorted(osv.get("applications") or []):
        actions.append({"type": "install_application", "manager": pm,
                        "application": app})

    for act in data.get("actions") or []:
        atype = act["type"]
        source = act["source"]
        hidden = act.get("hidden", False)
        elevated = act.get("elevated", False)
        dest = act.get("destination")
        if source == "*":
            try:
                names = sorted(os.listdir(module_dir))
            except OSError:
                names = []
            matched = [n for n in names
                       if os.path.isfile(os.path.join(module_dir, n))
                       and not n.lower().endswith(CONFIG_EXTS)
                       and not n.startswith(".")]
            pairs = []
            for n in matched:
                src = os.path.join(module_dir, n)
                d = None
                if dest is not None:
                    fname = n
                    if hidden and not fname.startswith("."):
                        fname = "." + fname
                    d = os.path.normpath(expand_home(dest) + fname)
                pairs.append((src, d))
        else:
            src = os.path.normpath(os.path.join(module_dir, source))
            if not os.path.exists(src):
                raise PlanError(
                    "file_not_found",
                    "module '%s': missing source file '%s'" % (name, source))
            d = None
            if dest is not None:
                d = expand_home(dest)
                d = finalize_dest(d, hidden)
            pairs = [(src, d)]
        for src, d in pairs:
            out = {"type": atype, "source": src}
            if atype != "run":
                out["destination"] = d
            out["elevated"] = elevated
            actions.append(out)
    return actions


def make_plan(root, os_name, module_names):
    payload, entries = validate_tree(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    if not entries:
        raise PlanError("no_configs", "no valid rig config files discovered "
                        "in '%s'" % root)
    abs_root = os.path.abspath(root)
    modules = []
    for e in entries:
        if e["dir_rel"] == "" or e["data"].get("schema") != "module":
            continue
        name = e["dir_rel"]
        data = e["data"]
        if module_names is not None and name not in module_names:
            continue
        if os_name is not None and "os" in data:
            if data["os"].get("name") != os_name:
                continue
        module_dir = os.path.join(abs_root, *name.split("/"))
        modules.append((name, module_dir, data))
    modules.sort(key=lambda m: m[0])
    plan = {"modules": []}
    for name, module_dir, data in modules:
        plan["modules"].append({
            "name": name,
            "actions": build_module_actions(name, module_dir, data),
        })
    return plan


# ---------------------------------------------------------------- CLI

def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig")
    sub = parser.add_subparsers(dest="command")
    sub.required = True
    pv = sub.add_parser("validate")
    pv.add_argument("dir")
    pp = sub.add_parser("plan")
    pp.add_argument("dir")
    pp.add_argument("--os", dest="os_name", default=None)
    pp.add_argument("--module", dest="modules", nargs="+", action="append",
                    default=None)
    args = parser.parse_args(argv)

    if args.command == "validate":
        payload, _ = validate_tree(args.dir)
        print(json.dumps(payload))
        return 0 if payload["valid"] else 1

    module_names = None
    if args.modules is not None:
        module_names = set(n for group in args.modules for n in group)
    try:
        plan = make_plan(args.dir, args.os_name, module_names)
    except PlanError as exc:
        sys.stderr.write(json.dumps({"error": exc.kind,
                                     "details": exc.details}) + "\n")
        return 1
    print(json.dumps(plan))
    return 0


if __name__ == "__main__":
    sys.exit(main())
