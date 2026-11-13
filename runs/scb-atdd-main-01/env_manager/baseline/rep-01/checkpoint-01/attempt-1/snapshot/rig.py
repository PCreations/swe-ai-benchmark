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
_MISSING = object()


# ---------------------------------------------------------------- discovery

def _parse(path):
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    if path.endswith(".json"):
        return json.loads(text)
    return yaml.safe_load(text)


def discover(root):
    """Return list of dicts: {path, abspath, module, data, parse_error}."""
    found = []
    if not os.path.isdir(root):
        return found
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(filenames):
            if not name.endswith(CONFIG_EXTS):
                continue
            full = os.path.join(dirpath, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            reldir = os.path.relpath(dirpath, root).replace(os.sep, "/")
            module = None if reldir == "." else reldir
            entry = {"path": rel, "abspath": full, "module": module,
                     "moddir": dirpath, "data": None, "parse_error": None}
            try:
                data = _parse(full)
            except Exception as exc:  # noqa: BLE001
                msg = " ".join(str(exc).split()) or exc.__class__.__name__
                entry["parse_error"] = "parse error: %s" % msg
                found.append(entry)
                continue
            if not isinstance(data, dict) or "version" not in data:
                continue
            entry["data"] = data
            found.append(entry)
    found.sort(key=lambda e: e["path"])
    return found


# --------------------------------------------------------------- validation

def _is_str(v):
    return isinstance(v, str)


def _fmt(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return "null"
    return str(v)


def validate_config(data):
    errors = []
    # version
    version = data.get("version")
    if not _is_str(version):
        errors.append("version: must be a string")
    elif version != "1":
        errors.append("unsupported version '%s'" % version)

    # schema
    schema = data.get("schema", _MISSING)
    if schema is _MISSING:
        errors.append("schema: required")
    elif not _is_str(schema):
        errors.append("schema: must be a string")
    elif schema != "module":
        errors.append("unknown schema '%s'" % schema)

    # os
    osv = data.get("os", _MISSING)
    if osv is not _MISSING:
        if not isinstance(osv, dict):
            errors.append("os: must be an object")
        else:
            name = osv.get("name", _MISSING)
            if name is _MISSING:
                errors.append("os.name: required")
            elif not _is_str(name):
                errors.append("os.name: must be a string")
            elif name not in OS_NAMES:
                errors.append("os.name: unsupported value '%s'" % name)

            pm = osv.get("package_manager", _MISSING)
            needs_pm = "packages" in osv or "applications" in osv
            if pm is _MISSING:
                if needs_pm:
                    errors.append("os.package_manager: required when "
                                  "packages or applications are present")
            elif not _is_str(pm):
                errors.append("os.package_manager: must be a string")
            elif pm not in PACKAGE_MANAGERS:
                errors.append("os.package_manager: unsupported value '%s'"
                              % pm)

            for key in ("packages", "applications"):
                lst = osv.get(key, _MISSING)
                if lst is _MISSING:
                    continue
                if not isinstance(lst, list):
                    errors.append("os.%s: must be a list" % key)
                    continue
                for i, item in enumerate(lst):
                    if not _is_str(item):
                        errors.append("os.%s[%d]: must be a string" % (key, i))
                    elif not item.strip():
                        errors.append("os.%s[%d]: must not be empty"
                                      % (key, i))

    # actions
    actions = data.get("actions", _MISSING)
    if actions is not _MISSING:
        if not isinstance(actions, list):
            errors.append("actions: must be a list")
        else:
            for i, act in enumerate(actions):
                p = "actions[%d]" % i
                if not isinstance(act, dict):
                    errors.append("%s: must be an object" % p)
                    continue
                errors.extend(_validate_action(p, act))
    return errors


def _validate_action(p, act):
    errors = []
    atype = act.get("type", _MISSING)
    if atype is _MISSING:
        errors.append("%s.type: required" % p)
    elif not _is_str(atype):
        errors.append("%s.type: must be a string" % p)
    elif atype not in ACTION_TYPES:
        errors.append("%s.type: unknown type '%s'" % (p, atype))

    src = act.get("source", _MISSING)
    wildcard = src == "*"
    if src is _MISSING:
        errors.append("%s.source: required" % p)
    elif not _is_str(src):
        errors.append("%s.source: must be a string" % p)
    elif not src.strip():
        errors.append("%s.source: must not be empty" % p)
    elif not wildcard and src.startswith("/"):
        errors.append("%s.source: must be relative to the module directory"
                      % p)

    dest = act.get("destination", _MISSING)
    if dest is _MISSING:
        if atype in ("link", "copy"):
            errors.append("%s.destination: required" % p)
    elif not _is_str(dest):
        errors.append("%s.destination: must be a string" % p)
    elif not (dest.startswith("/") or dest.startswith("~")):
        errors.append("%s.destination: must start with '/' or '~'" % p)
    elif wildcard and atype != "run" and not dest.endswith("/"):
        errors.append("%s.destination: must end with '/' for wildcard "
                      "source" % p)

    for key in ("hidden", "elevated"):
        v = act.get(key, _MISSING)
        if v is not _MISSING and not isinstance(v, bool):
            errors.append("%s.%s: must be a boolean" % (p, key))
    return errors


def validate_tree(root):
    entries = discover(root)
    module_counts = {}
    files = []
    for e in entries:
        if e["parse_error"] is not None:
            errs = [e["parse_error"]]
        else:
            errs = validate_config(e["data"])
            if e["data"].get("schema") == "module" and e["module"] is not None:
                n = module_counts.get(e["module"], 0) + 1
                module_counts[e["module"]] = n
                if n > 1:
                    errs.append("duplicate 'module' schema in '%s'"
                                % e["module"])
        e["errors"] = errs
        item = {"path": e["path"], "valid": not errs}
        if errs:
            item["errors"] = errs
        files.append(item)
    payload = {"valid": all(f["valid"] for f in files), "files": files}
    return payload, entries


# ----------------------------------------------------------------- planning

class PlanError(Exception):
    def __init__(self, kind, details):
        super().__init__(kind)
        self.kind = kind
        self.details = details


def _expand_home(path):
    if path.startswith("~"):
        home = os.environ.get("HOME") or os.path.expanduser("~")
        rest = path[1:]
        if rest and not rest.startswith("/"):
            rest = "/" + rest
        path = home.rstrip("/") + rest if rest else home
    return path


def _hide(name):
    return name if name.startswith(".") else "." + name


def _hidden_dest(dest):
    head, tail = os.path.split(dest)
    if not tail:
        return dest
    return os.path.join(head, _hide(tail))


def _file_action(atype, source, dest, elevated):
    out = {"type": atype, "source": source}
    if atype != "run":
        out["destination"] = dest
    out["elevated"] = elevated
    return out


def plan_module(name, moddir, data):
    moddir = os.path.abspath(moddir)
    out = []
    osv = data.get("os") or {}
    pm = osv.get("package_manager")
    for pkg in sorted(osv.get("packages") or []):
        out.append({"type": "install_package", "manager": pm, "package": pkg})
    for app in sorted(osv.get("applications") or []):
        out.append({"type": "install_application", "manager": pm,
                    "application": app})
    for act in data.get("actions") or []:
        atype = act["type"]
        src = act["source"]
        hidden = act.get("hidden", False)
        elevated = act.get("elevated", False)
        dest = act.get("destination")
        if dest is not None:
            dest = _expand_home(dest)
        if src == "*":
            names = []
            for fn in os.listdir(moddir):
                full = os.path.join(moddir, fn)
                if os.path.isdir(full) or fn.startswith(".") \
                        or fn.endswith(CONFIG_EXTS):
                    continue
                names.append(fn)
            for fn in sorted(names):
                d = None
                if atype != "run":
                    d = dest + (_hide(fn) if hidden else fn)
                out.append(_file_action(atype, os.path.join(moddir, fn), d,
                                        elevated))
            continue
        source = os.path.normpath(os.path.join(moddir, src))
        if not os.path.exists(source):
            raise PlanError("file_not_found",
                            "module '%s': missing source file '%s'"
                            % (name, src))
        if atype != "run":
            if hidden:
                dest = _hidden_dest(dest)
        out.append(_file_action(atype, source, dest, elevated))
    return out


def build_plan(root, os_name=None, modules=None):
    payload, entries = validate_tree(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    if not entries:
        raise PlanError("no_configs", "no valid rig config files discovered "
                        "in '%s'" % root)
    selected = []
    for e in entries:
        if e["module"] is None or e["data"].get("schema") != "module":
            continue
        data = e["data"]
        osv = data.get("os")
        if os_name is not None and osv is not None \
                and osv.get("name") != os_name:
            continue
        if modules is not None and e["module"] not in modules:
            continue
        selected.append(e)
    selected.sort(key=lambda e: e["module"])
    result = []
    for e in selected:
        result.append({"name": e["module"],
                       "actions": plan_module(e["module"], e["moddir"],
                                              e["data"])})
    return {"modules": result}


# ---------------------------------------------------------------------- CLI

def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig")
    sub = parser.add_subparsers(dest="command")
    sub.required = True
    pv = sub.add_parser("validate")
    pv.add_argument("dir")
    pp = sub.add_parser("plan")
    pp.add_argument("dir")
    pp.add_argument("--os", dest="os_name")
    pp.add_argument("--module", dest="modules", nargs="+", action="append")
    args = parser.parse_args(argv)

    if args.command == "validate":
        payload, _ = validate_tree(args.dir)
        sys.stdout.write(json.dumps(payload) + "\n")
        return 0 if payload["valid"] else 1

    modules = None
    if args.modules is not None:
        modules = set(m for group in args.modules for m in group)
    try:
        plan = build_plan(args.dir, args.os_name, modules)
    except PlanError as exc:
        sys.stderr.write(json.dumps({"error": exc.kind,
                                     "details": exc.details}) + "\n")
        return 1
    sys.stdout.write(json.dumps(plan) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
