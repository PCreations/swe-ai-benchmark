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
WILDCARD = "*"


# --------------------------------------------------------------------------
# Discovery
# --------------------------------------------------------------------------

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
    def is_module(self):
        return (
            self.parse_error is None
            and isinstance(self.data, dict)
            and self.data.get("schema") == "module"
            and self.rel_dir != ""
        )


def _parse(path):
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    if path.endswith(".json"):
        return json.loads(text)
    return yaml.safe_load(text)


def discover(base):
    configs = []
    for root, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if d != ".git")
        for name in sorted(files):
            if not name.endswith(CONFIG_EXTS):
                continue
            abs_path = os.path.join(root, name)
            rel = os.path.relpath(abs_path, base).replace(os.sep, "/")
            try:
                data = _parse(abs_path)
            except Exception as exc:  # parse/decoding errors
                msg = str(exc).replace("\n", " ").strip()
                configs.append(Config(rel, abs_path, parse_error=f"parse error: {msg}"))
                continue
            if isinstance(data, dict) and "version" in data:
                configs.append(Config(rel, abs_path, data=data))
    configs.sort(key=lambda c: c.rel_path)
    return configs


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def _is_str(v):
    return isinstance(v, str)


def _validate_str_list(value, field, errors):
    if not isinstance(value, list):
        errors.append(f"{field}: must be a list")
        return
    for i, item in enumerate(value):
        if not _is_str(item):
            errors.append(f"{field}[{i}]: must be a string")
        elif not item.strip():
            errors.append(f"{field}[{i}]: must be a non-empty string")


def _validate_action(i, action, errors):
    p = f"actions[{i}]"
    if not isinstance(action, dict):
        errors.append(f"{p}: must be an object")
        return
    # type
    atype = action.get("type")
    if "type" not in action:
        errors.append(f"{p}.type: is required")
    elif not _is_str(atype):
        errors.append(f"{p}.type: must be a string")
    elif atype not in ACTION_TYPES:
        errors.append(f"{p}.type: unknown action type '{atype}'")
    # source
    source = action.get("source")
    if "source" not in action:
        errors.append(f"{p}.source: is required")
    elif not _is_str(source):
        errors.append(f"{p}.source: must be a string")
    elif source == "":
        errors.append(f"{p}.source: must be a non-empty string")
    elif source != WILDCARD and source.startswith("/"):
        errors.append(
            f"{p}.source: must be module-relative and must not start with '/' "
            f"(absolute source '{source}' is invalid)"
        )
    # destination
    if "destination" in action:
        dest = action["destination"]
        if not _is_str(dest):
            errors.append(f"{p}.destination: must be a string")
        elif not (dest.startswith("/") or dest.startswith("~")):
            errors.append(f"{p}.destination: must start with '/' or '~'")
        elif source == WILDCARD and atype != "run" and not dest.endswith("/"):
            errors.append(f"{p}.destination: must end with '/' for wildcard source")
    elif atype in ("link", "copy"):
        errors.append(f"{p}.destination: is required for '{atype}' actions")
    # modifiers
    for key in ("hidden", "elevated"):
        if key in action and not isinstance(action[key], bool):
            errors.append(f"{p}.{key}: must be a boolean")


def validate_config(cfg):
    errors = cfg.errors
    if cfg.parse_error:
        errors.append(cfg.parse_error)
        return
    data = cfg.data
    # version
    version = data.get("version")
    if not _is_str(version):
        errors.append("version: must be a string")
    elif version != "1":
        errors.append(f"unsupported version '{version}'")
    # schema
    if "schema" not in data:
        errors.append("schema: is required")
    elif not _is_str(data["schema"]):
        errors.append("schema: must be a string")
    elif data["schema"] != "module":
        errors.append(f"schema: unknown schema '{data['schema']}'")
    # os
    if "os" in data:
        osd = data["os"]
        if not isinstance(osd, dict):
            errors.append("os: must be an object")
        else:
            if "name" not in osd:
                errors.append("os.name: is required")
            elif not _is_str(osd["name"]):
                errors.append("os.name: must be a string")
            elif osd["name"] not in OS_NAMES:
                errors.append(
                    f"os.name: must be 'macos' or 'linux' "
                    f"(invalid/unsupported os '{osd['name']}')"
                )
            if "package_manager" in osd:
                pm = osd["package_manager"]
                if not _is_str(pm):
                    errors.append("os.package_manager: must be a string")
                elif pm not in PACKAGE_MANAGERS:
                    errors.append(
                        f"os.package_manager: must be 'brew', 'apt', or 'yum' "
                        f"(invalid/unsupported package manager '{pm}')"
                    )
            elif "packages" in osd or "applications" in osd:
                errors.append(
                    "os.package_manager: is required when packages or applications are present"
                )
            if "packages" in osd:
                _validate_str_list(osd["packages"], "os.packages", errors)
            if "applications" in osd:
                _validate_str_list(osd["applications"], "os.applications", errors)
    # actions
    if "actions" in data:
        actions = data["actions"]
        if not isinstance(actions, list):
            errors.append("actions: must be a list")
        else:
            for i, action in enumerate(actions):
                _validate_action(i, action, errors)


def validate_all(configs):
    for cfg in configs:
        validate_config(cfg)
    by_dir = {}
    for cfg in configs:
        if cfg.is_module:
            by_dir.setdefault(cfg.rel_dir, []).append(cfg)
    for name, cfgs in by_dir.items():
        if len(cfgs) > 1:
            for cfg in cfgs:
                cfg.errors.append(f"duplicate 'module' schema in '{name}'")
    files = []
    for cfg in configs:
        entry = {"path": cfg.rel_path, "valid": not cfg.errors}
        if cfg.errors:
            entry["errors"] = list(cfg.errors)
        files.append(entry)
    valid = all(f["valid"] for f in files)
    return {"valid": valid, "files": files}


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
        home = os.environ.get("HOME") or os.path.expanduser("~")
        rest = path[1:]
        if rest and not rest.startswith("/"):
            rest = "/" + rest
        path = home.rstrip("/") + rest if rest else home
    return path


def _resolve_dest(dest, hidden):
    dest = _expand_home(dest)
    dest = os.path.normpath(dest)
    if hidden:
        head, tail = os.path.split(dest)
        if tail and not tail.startswith("."):
            dest = os.path.join(head, "." + tail)
    return dest


def _file_action(atype, src, dest, elevated):
    out = {"type": atype, "source": src}
    if atype != "run":
        out["destination"] = dest
    out["elevated"] = elevated
    return out


def plan_module(name, module_dir, data):
    actions = []
    osd = data.get("os") or {}
    pm = osd.get("package_manager")
    for pkg in sorted(osd.get("packages") or []):
        actions.append({"type": "install_package", "manager": pm, "package": pkg})
    for app in sorted(osd.get("applications") or []):
        actions.append({"type": "install_application", "manager": pm, "application": app})
    for action in data.get("actions") or []:
        atype = action["type"]
        source = action["source"]
        hidden = action.get("hidden", False)
        elevated = action.get("elevated", False)
        dest = action.get("destination")
        if source == WILDCARD:
            names = sorted(
                n
                for n in os.listdir(module_dir)
                if os.path.isfile(os.path.join(module_dir, n))
                and not n.startswith(".")
                and not n.endswith(CONFIG_EXTS)
            )
            for n in names:
                src = os.path.join(module_dir, n)
                d = None
                if atype != "run":
                    d = _resolve_dest(_expand_home(dest) + n, hidden)
                actions.append(_file_action(atype, src, d, elevated))
        else:
            src = os.path.normpath(os.path.join(module_dir, source))
            if not os.path.exists(src):
                raise PlanError(
                    "file_not_found",
                    f"module '{name}': missing source file '{source}'",
                )
            d = _resolve_dest(dest, hidden) if atype != "run" else None
            actions.append(_file_action(atype, src, d, elevated))
    return {"name": name, "actions": actions}


def build_plan(base, os_filter, module_filter):
    configs = discover(base)
    report = validate_all(configs)
    if not report["valid"]:
        raise PlanError("validation_failed", report)
    if not configs:
        raise PlanError("no_configs", f"no rig config files found in '{base}'")
    modules = sorted((c for c in configs if c.is_module), key=lambda c: c.rel_dir)
    wanted = set(module_filter) if module_filter is not None else None
    out = []
    for cfg in modules:
        name = cfg.rel_dir
        if wanted is not None and name not in wanted:
            continue
        osd = cfg.data.get("os")
        if os_filter is not None and isinstance(osd, dict) and osd.get("name") != os_filter:
            continue
        module_dir = os.path.dirname(cfg.abs_path)
        out.append(plan_module(name, module_dir, cfg.data))
    return {"modules": out}


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig")
    sub = parser.add_subparsers(dest="command", required=True)
    pv = sub.add_parser("validate")
    pv.add_argument("dir")
    pp = sub.add_parser("plan")
    pp.add_argument("dir")
    pp.add_argument("--os", dest="os_name")
    pp.add_argument("--module", dest="modules", nargs="+", action="extend")
    args = parser.parse_args(argv)

    base = os.path.abspath(args.dir)
    if args.command == "validate":
        report = validate_all(discover(base))
        print(json.dumps(report))
        return 0 if report["valid"] else 1

    try:
        plan = build_plan(base, args.os_name, args.modules)
    except PlanError as err:
        print(json.dumps({"error": err.kind, "details": err.details}), file=sys.stderr)
        return 1
    print(json.dumps(plan))
    return 0


if __name__ == "__main__":
    sys.exit(main())
