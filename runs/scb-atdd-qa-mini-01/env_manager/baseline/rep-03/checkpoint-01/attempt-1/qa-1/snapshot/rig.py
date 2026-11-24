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
SCHEMAS = ("module",)


# ---------------------------------------------------------------- discovery

def _parse_file(full_path):
    with open(full_path, "r", encoding="utf-8") as fh:
        text = fh.read()
    if full_path.lower().endswith(".json"):
        return json.loads(text)
    return yaml.safe_load(text)


def discover(root):
    """Return a list of config records sorted by relative path.

    Each record: {"path", "full", "dir", "data", "parse_error"}.
    """
    records = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(filenames):
            if not name.lower().endswith(CONFIG_EXTS):
                continue
            full = os.path.join(dirpath, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            rel_dir = os.path.dirname(rel)
            rec = {"path": rel, "full": full, "dir": rel_dir,
                   "data": None, "parse_error": None}
            try:
                data = _parse_file(full)
            except Exception as exc:  # noqa: BLE001
                msg = str(exc).strip().replace("\n", " ") or exc.__class__.__name__
                rec["parse_error"] = "parse error: %s" % msg
                records.append(rec)
                continue
            if isinstance(data, dict) and "version" in data:
                rec["data"] = data
                records.append(rec)
    records.sort(key=lambda r: r["path"])
    return records


# --------------------------------------------------------------- validation

def _is_nonempty_str(v):
    return isinstance(v, str) and v != ""


def _check_str_list(value, field, errors):
    if not isinstance(value, list):
        errors.append("%s: must be a list" % field)
        return
    for i, item in enumerate(value):
        if not isinstance(item, str):
            errors.append("%s[%d]: must be a string" % (field, i))
        elif item.strip() == "":
            errors.append("%s[%d]: must be a non-empty string" % (field, i))


def validate_config(data):
    errors = []

    # 2. version
    version = data.get("version")
    if not isinstance(version, str):
        errors.append("version: must be a string")
    elif version != "1":
        errors.append("unsupported version '%s'" % version)

    # 3. schema
    if "schema" not in data:
        errors.append("schema: required")
        return errors
    schema = data["schema"]
    if not isinstance(schema, str):
        errors.append("schema: must be a string")
        return errors
    if schema not in SCHEMAS:
        errors.append("schema: unknown schema '%s'" % schema)
        return errors

    # 4-8. os
    if "os" in data:
        osd = data["os"]
        if not isinstance(osd, dict):
            errors.append("os: must be an object")
        else:
            if "name" not in osd:
                errors.append("os.name: required")
            elif not isinstance(osd["name"], str):
                errors.append("os.name: must be a string")
            elif osd["name"] not in OS_NAMES:
                errors.append(
                    "os.name: unsupported os name '%s' (invalid value; must be "
                    "one of 'macos' or 'linux')" % osd["name"])

            needs_pm = "packages" in osd or "applications" in osd
            if "package_manager" in osd:
                pm = osd["package_manager"]
                if not isinstance(pm, str):
                    errors.append("os.package_manager: must be a string")
                elif pm not in PACKAGE_MANAGERS:
                    errors.append(
                        "os.package_manager: unsupported package_manager '%s' (invalid "
                        "value; must be one of 'brew', 'apt', or 'yum')" % pm)
            elif needs_pm:
                errors.append(
                    "os.package_manager: required when packages or applications are present")

            if "packages" in osd:
                _check_str_list(osd["packages"], "os.packages", errors)
            if "applications" in osd:
                _check_str_list(osd["applications"], "os.applications", errors)

    # 9-13. actions
    if "actions" in data:
        actions = data["actions"]
        if not isinstance(actions, list):
            errors.append("actions: must be a list")
        else:
            objs = []
            for i, act in enumerate(actions):
                if not isinstance(act, dict):
                    errors.append("actions[%d]: must be an object" % i)
                else:
                    objs.append((i, act))

            # 10. type
            for i, act in objs:
                p = "actions[%d].type" % i
                if "type" not in act:
                    errors.append("%s: required" % p)
                elif not isinstance(act["type"], str):
                    errors.append("%s: must be a string" % p)
                elif act["type"] not in ACTION_TYPES:
                    errors.append("%s: unknown action type '%s'" % (p, act["type"]))

            # 11. source
            for i, act in objs:
                p = "actions[%d].source" % i
                if "source" not in act:
                    errors.append("%s: required" % p)
                elif not isinstance(act["source"], str):
                    errors.append("%s: must be a string" % p)
                elif act["source"] == "":
                    errors.append("%s: must be a non-empty string" % p)
                elif act["source"] != "*" and act["source"].startswith("/"):
                    errors.append(
                        "%s: must be module-relative and not start with '/' "
                        "(absolute path '%s' not allowed; must be relative "
                        "to the module directory)" % (p, act["source"]))

            # 12. destination
            for i, act in objs:
                p = "actions[%d].destination" % i
                atype = act.get("type")
                required = atype in ("link", "copy")
                if "destination" not in act:
                    if required:
                        errors.append("%s: required" % p)
                    continue
                dest = act["destination"]
                if not isinstance(dest, str):
                    errors.append("%s: must be a string" % p)
                    continue
                if not (dest.startswith("/") or dest.startswith("~")):
                    errors.append("%s: must be an absolute path or start with '~'" % p)
                    continue
                if act.get("source") == "*" and required and not dest.endswith("/"):
                    errors.append(
                        "%s: must end with '/' for wildcard source" % p)

            # 13. modifiers
            for i, act in objs:
                for key in ("hidden", "elevated"):
                    if key in act and not isinstance(act[key], bool):
                        errors.append("actions[%d].%s: must be a boolean" % (i, key))
    return errors


def run_validation(records):
    """Validate all records; return (payload, valid)."""
    per_file = {}
    for rec in records:
        if rec["parse_error"] is not None:
            per_file[rec["path"]] = [rec["parse_error"]]
        else:
            per_file[rec["path"]] = validate_config(rec["data"])

    # 14. duplicate module schema
    by_dir = {}
    for rec in records:
        data = rec["data"]
        if data is not None and data.get("schema") == "module" and rec["dir"] != "":
            by_dir.setdefault(rec["dir"], []).append(rec)
    for mod_dir, recs in by_dir.items():
        if len(recs) > 1:
            for rec in recs:
                per_file[rec["path"]].append(
                    "duplicate 'module' schema in '%s'" % mod_dir)

    files = []
    all_valid = True
    for rec in records:
        errs = per_file[rec["path"]]
        entry = {"path": rec["path"], "valid": not errs}
        if errs:
            entry["errors"] = errs
            all_valid = False
        files.append(entry)
    return {"valid": all_valid, "files": files}, all_valid


# ----------------------------------------------------------------- planning

def _resolve_dest(dest):
    if dest.startswith("~"):
        home = os.environ.get("HOME") or os.path.expanduser("~")
        dest = home + dest[1:]
    return dest


def _apply_hidden(dest, hidden):
    if not hidden:
        return dest
    head, tail = os.path.split(dest)
    if tail and not tail.startswith("."):
        tail = "." + tail
    return os.path.join(head, tail)


def _wildcard_files(mod_abs):
    out = []
    try:
        names = os.listdir(mod_abs)
    except OSError:
        return out
    for name in sorted(names):
        if name.startswith("."):
            continue
        if name.lower().endswith(CONFIG_EXTS):
            continue
        if os.path.isdir(os.path.join(mod_abs, name)):
            continue
        out.append(name)
    return out


class PlanError(Exception):
    def __init__(self, kind, details):
        Exception.__init__(self, details)
        self.kind = kind
        self.details = details


def plan_module(name, mod_abs, data):
    actions = []
    osd = data.get("os") or {}
    pm = osd.get("package_manager")
    for pkg in sorted(osd.get("packages") or []):
        actions.append({"type": "install_package", "manager": pm, "package": pkg})
    for app in sorted(osd.get("applications") or []):
        actions.append({"type": "install_application", "manager": pm,
                        "application": app})

    for act in data.get("actions") or []:
        atype = act["type"]
        source = act["source"]
        hidden = bool(act.get("hidden", False))
        elevated = bool(act.get("elevated", False))
        dest = act.get("destination")

        if source == "*":
            items = []
            for fname in _wildcard_files(mod_abs):
                d = None
                if atype != "run":
                    d = _resolve_dest(dest) + fname
                items.append((os.path.join(mod_abs, fname), d))
        else:
            src_abs = os.path.normpath(os.path.join(mod_abs, source))
            if not os.path.exists(src_abs):
                raise PlanError(
                    "file_not_found",
                    "module '%s': missing source file '%s'" % (name, source))
            d = None
            if atype != "run":
                d = _resolve_dest(dest)
            items = [(src_abs, d)]

        for src_abs, d in items:
            entry = {"type": atype, "source": src_abs}
            if atype != "run":
                d = _apply_hidden(os.path.normpath(d), hidden)
                entry["destination"] = d
            entry["elevated"] = elevated
            actions.append(entry)
    return actions


def build_plan(root, records, os_filter, module_filter):
    root_abs = os.path.abspath(root)
    modules = {}
    for rec in records:
        data = rec["data"]
        if data is None or data.get("schema") != "module" or rec["dir"] == "":
            continue
        modules[rec["dir"]] = data

    out = []
    for name in sorted(modules):
        data = modules[name]
        if module_filter is not None and name not in module_filter:
            continue
        if os_filter is not None:
            osd = data.get("os")
            if isinstance(osd, dict) and osd.get("name") != os_filter:
                continue
        mod_abs = os.path.join(root_abs, *name.split("/"))
        out.append({"name": name, "actions": plan_module(name, mod_abs, data)})
    return {"modules": out}


# ---------------------------------------------------------------------- CLI

def _fail(kind, details):
    sys.stderr.write(json.dumps({"error": kind, "details": details}) + "\n")
    return 1


def cmd_validate(args):
    records = discover(args.dir)
    payload, ok = run_validation(records)
    sys.stdout.write(json.dumps(payload) + "\n")
    return 0 if ok else 1


def cmd_plan(args):
    records = discover(args.dir)
    payload, ok = run_validation(records)
    if not ok:
        return _fail("validation_failed", payload)
    if not records:
        return _fail("no_configs", "no rig config files discovered in '%s'" % args.dir)
    module_filter = set(args.module) if args.module else None
    try:
        plan = build_plan(args.dir, records, args.os, module_filter)
    except PlanError as exc:
        return _fail(exc.kind, exc.details)
    sys.stdout.write(json.dumps(plan) + "\n")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig")
    sub = parser.add_subparsers(dest="command")
    sub.required = True

    p_val = sub.add_parser("validate")
    p_val.add_argument("dir")
    p_val.set_defaults(func=cmd_validate)

    p_plan = sub.add_parser("plan")
    p_plan.add_argument("dir")
    p_plan.add_argument("--os", dest="os", default=None)
    p_plan.add_argument("--module", dest="module", nargs="+", action="extend",
                        default=None)
    p_plan.set_defaults(func=cmd_plan)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
