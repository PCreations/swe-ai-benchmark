#!/usr/bin/env python3
"""rig: dry-run system provisioning planner."""
import argparse
import json
import os
import sys

import yaml

CONFIG_EXTS = (".yaml", ".yml", ".json")
OS_NAMES = ("macos", "linux")
MANAGERS = ("brew", "apt", "yum")
ACTION_TYPES = ("link", "copy", "run")
_MISSING = object()


# ---------------------------------------------------------------- discovery

def discover(root):
    """Return list of dicts: {path, abspath, data, parse_error} for rig configs."""
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(filenames):
            if not name.lower().endswith(CONFIG_EXTS):
                continue
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            try:
                with open(full, "r", encoding="utf-8") as fh:
                    text = fh.read()
                if name.lower().endswith(".json"):
                    data = json.loads(text)
                else:
                    data = yaml.safe_load(text)
            except Exception as exc:  # parse error
                msg = str(exc).strip().splitlines()
                msg = " ".join(m.strip() for m in msg) if msg else type(exc).__name__
                found.append({"path": rel, "abspath": full, "data": None,
                              "parse_error": "parse error: %s" % msg})
                continue
            if not isinstance(data, dict) or "version" not in data:
                continue
            found.append({"path": rel, "abspath": full, "data": data,
                          "parse_error": None})
    found.sort(key=lambda f: f["path"])
    return found


def module_name_of(rel_path):
    d = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
    return d


# ---------------------------------------------------------------- validation

def _is_str(v):
    return isinstance(v, str)


def _check_str_list(errors, field, value):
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
    version = data.get("version", _MISSING)
    if version is _MISSING:
        errors.append("version: required")
    elif not _is_str(version):
        errors.append("version: must be a string")
    elif version != "1":
        errors.append("unsupported version '%s'" % version)

    # 3. schema
    schema = data.get("schema", _MISSING)
    if schema is _MISSING:
        errors.append("schema: required")
    elif not _is_str(schema):
        errors.append("schema: must be a string")
    elif schema != "module":
        errors.append("unsupported schema '%s'" % schema)

    # 4-8. os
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
                errors.append("os.name: must be one of 'macos', 'linux' (got '%s')" % name)

            pm = osv.get("package_manager", _MISSING)
            needs_pm = "packages" in osv or "applications" in osv
            if pm is _MISSING:
                if needs_pm:
                    errors.append("os.package_manager: required when packages "
                                  "or applications are present")
            elif not _is_str(pm):
                errors.append("os.package_manager: must be a string")
            elif pm not in MANAGERS:
                errors.append("os.package_manager: must be one of 'brew', 'apt', 'yum' (got '%s')" % pm)

            if "packages" in osv:
                _check_str_list(errors, "os.packages", osv["packages"])
            if "applications" in osv:
                _check_str_list(errors, "os.applications", osv["applications"])

    # 9-13. actions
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
                atype = act.get("type", _MISSING)
                if atype is _MISSING:
                    errors.append("%s.type: required" % p)
                    atype = None
                elif not _is_str(atype):
                    errors.append("%s.type: must be a string" % p)
                    atype = None
                elif atype not in ACTION_TYPES:
                    errors.append("%s.type: unknown action type '%s'" % (p, atype))
                    atype = None

                src = act.get("source", _MISSING)
                wildcard = False
                if src is _MISSING:
                    errors.append("%s.source: required" % p)
                elif not _is_str(src):
                    errors.append("%s.source: must be a string" % p)
                elif src == "":
                    errors.append("%s.source: must be a non-empty string" % p)
                elif src == "*":
                    wildcard = True
                elif src.startswith("/"):
                    errors.append("%s.source: must be module-relative" % p)

                dest = act.get("destination", _MISSING)
                if dest is _MISSING:
                    if atype in ("link", "copy"):
                        errors.append("%s.destination: required" % p)
                elif not _is_str(dest):
                    errors.append("%s.destination: must be a string" % p)
                elif not (dest.startswith("/") or dest.startswith("~")):
                    errors.append("%s.destination: must start with '/' or '~'" % p)
                elif wildcard and not dest.endswith("/"):
                    errors.append("%s.destination: must end with '/' for "
                                  "wildcard source" % p)

                for flag in ("hidden", "elevated"):
                    if flag in act and not isinstance(act[flag], bool):
                        errors.append("%s.%s: must be a boolean" % (p, flag))
    return errors


def run_validation(root):
    configs = discover(root)
    results = {}
    for cfg in configs:
        if cfg["parse_error"]:
            results[cfg["path"]] = [cfg["parse_error"]]
        else:
            results[cfg["path"]] = validate_config(cfg["data"])

    # 14. duplicate module schema
    seen = {}
    for cfg in configs:
        data = cfg["data"]
        if not isinstance(data, dict) or data.get("schema") != "module":
            continue
        mod = module_name_of(cfg["path"])
        if mod == "":
            continue
        if mod in seen:
            results[cfg["path"]].append(
                "duplicate 'module' schema in '%s'" % mod)
        else:
            seen[mod] = cfg["path"]

    files = []
    all_valid = True
    for cfg in configs:
        errs = results[cfg["path"]]
        entry = {"path": cfg["path"], "valid": not errs}
        if errs:
            entry["errors"] = errs
            all_valid = False
        files.append(entry)
    return {"valid": all_valid, "files": files}, configs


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
        return home.rstrip("/") + rest if rest else home
    return path


def apply_hidden(dest):
    head, tail = dest.rsplit("/", 1) if "/" in dest else ("", dest)
    if tail and not tail.startswith("."):
        tail = "." + tail
    return head + "/" + tail if "/" in dest else tail


def wildcard_files(moddir):
    out = []
    try:
        names = os.listdir(moddir)
    except OSError:
        return out
    for n in sorted(names):
        if n.startswith("."):
            continue
        if n.lower().endswith(CONFIG_EXTS):
            continue
        if os.path.isdir(os.path.join(moddir, n)):
            continue
        if not os.path.isfile(os.path.join(moddir, n)):
            continue
        out.append(n)
    return out


def file_action(atype, src, dest, hidden, elevated):
    entry = {"type": atype, "source": src}
    if atype != "run":
        d = expand_home(dest)
        if len(d) > 1:
            d = d.rstrip("/") or "/"
        if hidden:
            d = apply_hidden(d)
        entry["destination"] = d
    entry["elevated"] = elevated
    return entry


def build_module(name, moddir, data):
    actions = []
    osv = data.get("os") or {}
    pm = osv.get("package_manager")
    for pkg in sorted(osv.get("packages") or []):
        actions.append({"type": "install_package", "manager": pm, "package": pkg})
    for app in sorted(osv.get("applications") or []):
        actions.append({"type": "install_application", "manager": pm,
                        "application": app})
    for act in data.get("actions") or []:
        atype = act["type"]
        src = act["source"]
        dest = act.get("destination")
        hidden = act.get("hidden", False)
        elevated = act.get("elevated", False)
        if src == "*":
            for fn in wildcard_files(moddir):
                d = (dest + fn) if dest is not None else None
                actions.append(file_action(atype, os.path.join(moddir, fn), d,
                                           hidden, elevated))
        else:
            spath = os.path.normpath(os.path.join(moddir, src))
            if not os.path.exists(spath):
                raise PlanError("file_not_found",
                                "module '%s': missing source file '%s'" % (name, src))
            actions.append(file_action(atype, spath, dest, hidden, elevated))
    return {"name": name, "actions": actions}


def make_plan(root, os_filter, module_filter):
    payload, configs = run_validation(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    if not configs:
        raise PlanError("no_configs", "no valid rig config files discovered in '%s'" % root)

    abs_root = os.path.abspath(root)
    modules = {}
    for cfg in configs:
        data = cfg["data"]
        if data.get("schema") != "module":
            continue
        name = module_name_of(cfg["path"])
        if name == "":
            continue
        modules[name] = data

    out = []
    for name in sorted(modules):
        data = modules[name]
        if module_filter is not None and name not in module_filter:
            continue
        if os_filter is not None:
            osv = data.get("os")
            if osv is not None and osv.get("name") != os_filter:
                continue
        moddir = os.path.join(abs_root, *name.split("/"))
        out.append(build_module(name, moddir, data))
    return {"modules": out}


# ---------------------------------------------------------------- CLI

def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig")
    sub = parser.add_subparsers(dest="command")
    pv = sub.add_parser("validate")
    pv.add_argument("dir")
    pp = sub.add_parser("plan")
    pp.add_argument("dir")
    pp.add_argument("--os", dest="os_name")
    pp.add_argument("--module", dest="modules", nargs="+", action="extend")
    args = parser.parse_args(argv)

    if args.command == "validate":
        payload, _ = run_validation(args.dir)
        print(json.dumps(payload, indent=2))
        return 0 if payload["valid"] else 1
    if args.command == "plan":
        try:
            plan = make_plan(args.dir, args.os_name,
                             set(args.modules) if args.modules is not None else None)
        except PlanError as exc:
            sys.stderr.write(json.dumps({"error": exc.kind, "details": exc.details},
                                        indent=2) + "\n")
            return 1
        print(json.dumps(plan, indent=2))
        return 0
    parser.print_help(sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
