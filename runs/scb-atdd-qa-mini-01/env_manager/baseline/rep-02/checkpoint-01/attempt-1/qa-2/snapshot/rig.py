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


class _Missing(object):
    pass


MISSING = _Missing()


def _is_str(v):
    return isinstance(v, str)


def _fmt(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


# ---------------------------------------------------------------- discovery

def parse_file(path):
    """Return (data, error). data is MISSING on parse error."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        return MISSING, "parse error: %s" % exc
    try:
        if path.lower().endswith(".json"):
            return json.loads(text), None
        return yaml.safe_load(text), None
    except Exception as exc:  # noqa: BLE001
        msg = " ".join(str(exc).split())
        return MISSING, "parse error: %s" % msg


def discover(root):
    """Return list of dicts: {path, abspath, rel_dir, data, parse_error}."""
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(filenames):
            if not name.lower().endswith(CONFIG_EXTS):
                continue
            full = os.path.join(dirpath, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            data, err = parse_file(full)
            if err is None and not (isinstance(data, dict) and "version" in data):
                continue  # not a rig config
            rel_dir = os.path.dirname(rel)
            found.append({
                "path": rel,
                "abspath": full,
                "dir": os.path.dirname(full),
                "rel_dir": rel_dir,
                "data": data,
                "parse_error": err,
            })
    found.sort(key=lambda f: f["path"])
    return found


# --------------------------------------------------------------- validation

def validate_config(data):
    errors = []
    # 2. version
    version = data.get("version", MISSING)
    if not _is_str(version):
        errors.append("version: must be a string")
    elif version != "1":
        errors.append("unsupported version '%s'" % version)

    # 3. schema
    schema = data.get("schema", MISSING)
    if schema is MISSING:
        errors.append("schema: required")
        return errors
    if not _is_str(schema):
        errors.append("schema: must be a string")
        return errors
    if schema not in KNOWN_SCHEMAS:
        errors.append("schema: unknown schema '%s'" % schema)
        return errors

    validate_module(data, errors)
    return errors


def validate_module(data, errors):
    # 4-8. os
    osv = data.get("os", MISSING)
    if osv is not MISSING:
        if not isinstance(osv, dict):
            errors.append("os: must be an object")
        else:
            name = osv.get("name", MISSING)
            if name is MISSING:
                errors.append("os.name: required")
            elif not _is_str(name):
                errors.append("os.name: must be a string")
            elif name not in OS_NAMES:
                errors.append("os.name: unsupported os '%s' (invalid value; must be one of: macos, linux)" % name)

            pm = osv.get("package_manager", MISSING)
            if pm is not MISSING:
                if not _is_str(pm):
                    errors.append("os.package_manager: must be a string")
                elif pm not in PACKAGE_MANAGERS:
                    errors.append(
                        "os.package_manager: unsupported package manager '%s' (invalid value; must be one of: brew, apt, yum)" % pm)
            elif "packages" in osv or "applications" in osv:
                errors.append(
                    "os.package_manager: required when packages or applications are present")

            for key in ("packages", "applications"):
                if key not in osv:
                    continue
                items = osv[key]
                if not isinstance(items, list):
                    errors.append("os.%s: must be a list" % key)
                    continue
                for i, item in enumerate(items):
                    if not _is_str(item) or not item.strip():
                        errors.append("os.%s[%d]: must be a non-empty string" % (key, i))

    # 9-13. actions
    actions = data.get("actions", MISSING)
    if actions is MISSING:
        return
    if not isinstance(actions, list):
        errors.append("actions: must be a list")
        return
    objs = []
    for i, act in enumerate(actions):
        if not isinstance(act, dict):
            errors.append("actions[%d]: must be an object" % i)
        else:
            objs.append((i, act))

    types = {}
    for i, act in objs:
        t = act.get("type", MISSING)
        if t is MISSING:
            errors.append("actions[%d].type: required" % i)
        elif not _is_str(t):
            errors.append("actions[%d].type: must be a string" % i)
        elif t not in ACTION_TYPES:
            errors.append("actions[%d].type: unknown action type '%s'" % (i, t))
        else:
            types[i] = t

    sources = {}
    for i, act in objs:
        s = act.get("source", MISSING)
        if s is MISSING:
            errors.append("actions[%d].source: required" % i)
        elif not _is_str(s):
            errors.append("actions[%d].source: must be a string" % i)
        elif not s.strip():
            errors.append("actions[%d].source: must be non-empty" % i)
        elif s != "*" and s.startswith("/"):
            errors.append(
                "actions[%d].source: invalid source '%s': must be module-relative "
                "(a relative path within the module directory); absolute path not allowed; "
                "must not start with '/' (must not start with /)" % (i, s))
        else:
            sources[i] = s

    for i, act in objs:
        t = types.get(i)
        d = act.get("destination", MISSING)
        if t == "run":
            # destination ignored for run, but validate format if present
            if d is MISSING:
                continue
        if d is MISSING:
            if t in ("link", "copy"):
                errors.append("actions[%d].destination: required" % i)
            continue
        if not _is_str(d):
            errors.append("actions[%d].destination: must be a string" % i)
            continue
        if not (d.startswith("/") or d.startswith("~")):
            errors.append(
                "actions[%d].destination: must be an absolute path or start with '~'" % i)
            continue
        if sources.get(i) == "*" and not d.endswith("/"):
            errors.append(
                "actions[%d].destination: must end with '/' for wildcard source" % i)

    for i, act in objs:
        for key in ("hidden", "elevated"):
            if key in act and not isinstance(act[key], bool):
                errors.append("actions[%d].%s: must be a boolean" % (i, key))


def run_validation(root):
    files = discover(root)
    results = []
    for f in files:
        if f["parse_error"] is not None:
            f["errors"] = [f["parse_error"]]
        else:
            f["errors"] = validate_config(f["data"])

    # 14. duplicate module schemas per directory
    by_dir = {}
    for f in files:
        if f["parse_error"] is None and f["data"].get("schema") == "module" \
                and f["rel_dir"] != "":
            by_dir.setdefault(f["rel_dir"], []).append(f)
    for rel_dir, group in by_dir.items():
        if len(group) > 1:
            for f in group[1:]:
                f["errors"].append("duplicate 'module' schema in '%s'" % rel_dir)

    all_valid = True
    for f in files:
        entry = {"path": f["path"], "valid": not f["errors"]}
        if f["errors"]:
            entry["errors"] = list(f["errors"])
            all_valid = False
        results.append(entry)
    return {"valid": all_valid, "files": results}, files


# ------------------------------------------------------------------ planning

def expand_home(path):
    if not path.startswith("~"):
        return path
    home = os.environ.get("HOME") or os.path.expanduser("~")
    rest = path[1:]
    if rest and not rest.startswith("/"):
        rest = "/" + rest
    return os.path.normpath(home + rest) + ("/" if path.endswith("/") and rest else "")


def hide(name):
    return name if name.startswith(".") else "." + name


def apply_hidden(dest, hidden):
    if not hidden:
        return dest
    head, tail = os.path.split(dest.rstrip("/") if dest != "/" else dest)
    if not tail:
        return dest
    return os.path.join(head, hide(tail))


class PlanError(Exception):
    def __init__(self, kind, details):
        Exception.__init__(self, details)
        self.kind = kind
        self.details = details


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


def plan_module(name, f):
    data = f["data"]
    module_dir = os.path.abspath(f["dir"])
    actions = []
    osv = data.get("os")
    if isinstance(osv, dict):
        pm = osv.get("package_manager")
        for pkg in sorted(osv.get("packages") or []):
            actions.append({"type": "install_package", "manager": pm, "package": pkg})
        for app in sorted(osv.get("applications") or []):
            actions.append({"type": "install_application", "manager": pm,
                            "application": app})

    for act in data.get("actions") or []:
        t = act["type"]
        src = act["source"]
        hidden = act.get("hidden", False)
        elevated = act.get("elevated", False)
        dest = act.get("destination")
        if src == "*":
            for fname in wildcard_files(module_dir):
                item = {"type": t, "source": os.path.join(module_dir, fname)}
                if t != "run":
                    dname = hide(fname) if hidden else fname
                    item["destination"] = os.path.normpath(expand_home(dest) + "/" + dname)
                item["elevated"] = elevated
                actions.append(item)
            continue
        src_abs = os.path.normpath(os.path.join(module_dir, src))
        if not os.path.exists(src_abs):
            raise PlanError(
                "file_not_found",
                "module '%s': missing source file '%s'" % (name, src))
        item = {"type": t, "source": src_abs}
        if t != "run":
            item["destination"] = apply_hidden(os.path.normpath(expand_home(dest)), hidden)
        item["elevated"] = elevated
        actions.append(item)
    return {"name": name, "actions": actions}


def build_plan(root, os_name, module_names):
    payload, files = run_validation(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    if not files:
        raise PlanError("no_configs", "no valid rig config files discovered in '%s'" % root)

    modules = {}
    for f in files:
        if f["data"].get("schema") == "module" and f["rel_dir"] != "":
            modules[f["rel_dir"]] = f

    selected = []
    for name in sorted(modules):
        f = modules[name]
        if os_name is not None:
            osv = f["data"].get("os")
            if isinstance(osv, dict) and osv.get("name") != os_name:
                continue
        if module_names is not None and name not in module_names:
            continue
        selected.append((name, f))

    return {"modules": [plan_module(name, f) for name, f in selected]}


# ----------------------------------------------------------------------- CLI

def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig")
    sub = parser.add_subparsers(dest="command")
    p_val = sub.add_parser("validate")
    p_val.add_argument("dir")
    p_plan = sub.add_parser("plan")
    p_plan.add_argument("dir")
    p_plan.add_argument("--os", dest="os_name", default=None)
    p_plan.add_argument("--module", dest="modules", nargs="+", action="append",
                        default=None)
    args = parser.parse_args(argv)

    if args.command == "validate":
        payload, _ = run_validation(args.dir)
        sys.stdout.write(json.dumps(payload) + "\n")
        return 0 if payload["valid"] else 1

    if args.command == "plan":
        module_names = None
        if args.modules is not None:
            module_names = set(n for group in args.modules for n in group)
        try:
            plan = build_plan(args.dir, args.os_name, module_names)
        except PlanError as exc:
            sys.stderr.write(json.dumps({"error": exc.kind, "details": exc.details}) + "\n")
            return 1
        sys.stdout.write(json.dumps(plan) + "\n")
        return 0

    parser.print_help(sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
