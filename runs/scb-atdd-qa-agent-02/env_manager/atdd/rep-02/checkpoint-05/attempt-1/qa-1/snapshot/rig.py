#!/usr/bin/env python3
"""rig: dry-run system provisioning planner."""

import argparse
import heapq
import json
import os
import shlex
import shutil
import sys
import tarfile

import yaml

CONFIG_EXTS = (".yaml", ".yml", ".json")
OS_NAMES = ("macos", "linux")
PACKAGE_MANAGERS = ("brew", "apt", "yum")
ACTION_TYPES = ("link", "copy", "run")
WILDCARD = "*"
SCHEMAS = ("module", "preferences", "dock", "environments", "manifest")
VALUE_TYPES = ("bool", "int", "string", "float")
OS_VERSIONS = (
    "yosemite", "el_capitan", "sierra", "high_sierra", "mojave",
    "catalina", "big_sur", "monterey", "ventura", "sonoma",
)


# --------------------------------------------------------------------------
# Discovery
# --------------------------------------------------------------------------

class ConfigFile:
    def __init__(self, rel, abspath, data=None, parse_error=None):
        self.rel = rel
        self.abspath = abspath
        self.data = data
        self.parse_error = parse_error
        self.errors = []

    @property
    def module_dir_rel(self):
        d = os.path.dirname(self.rel)
        return d or None

    @property
    def schema(self):
        if self.parse_error is None and isinstance(self.data, dict):
            return self.data.get("schema")
        return None

    @property
    def is_module(self):
        return self.schema == "module" and self.module_dir_rel is not None


def _parse(path):
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    if path.endswith(".json"):
        return json.loads(text)
    return yaml.safe_load(text)


def discover(root):
    configs = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(filenames):
            if not name.endswith(CONFIG_EXTS):
                continue
            abspath = os.path.join(dirpath, name)
            rel = os.path.relpath(abspath, root).replace(os.sep, "/")
            try:
                data = _parse(abspath)
            except Exception as exc:  # parse/decoding failures
                msg = str(exc).strip().replace("\n", " ") or exc.__class__.__name__
                configs.append(ConfigFile(rel, abspath, parse_error=f"parse error: {msg}"))
                continue
            if not isinstance(data, dict) or "version" not in data:
                continue
            configs.append(ConfigFile(rel, abspath, data=data))
    configs.sort(key=lambda c: c.rel)
    return configs


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def _is_str(v):
    return isinstance(v, str)


def _check_str_list(errors, value, field):
    if not isinstance(value, list):
        errors.append(f"{field}: must be a list")
        return
    for i, item in enumerate(value):
        if not _is_str(item):
            errors.append(f"{field}[{i}]: must be a string")
        elif not item:
            errors.append(f"{field}[{i}]: must be a non-empty string")


def validate_data(data):
    errors = []

    version = data.get("version")
    if not _is_str(version):
        errors.append("version: must be a string")
    elif version != "1":
        errors.append(f"unsupported version '{version}'")

    if "schema" not in data:
        errors.append("schema: required")
        return errors
    schema = data["schema"]
    if not _is_str(schema):
        errors.append("schema: must be a string")
        return errors
    if schema not in SCHEMAS:
        errors.append(f"schema: unrecognized schema '{schema}'")
        return errors

    if schema == "preferences":
        _validate_preferences(data, errors)
    elif schema == "environments":
        _validate_environments(data, errors)
    elif schema == "dock":
        _validate_dock(data, errors)
    elif schema == "manifest":
        _validate_manifest(data, errors)
    else:
        _validate_os(data, errors)
        _validate_actions(data, errors)
    _validate_depends_on(data, errors)
    return errors


def _validate_depends_on(data, errors):
    if "depends_on" not in data:
        return
    deps = data["depends_on"]
    if not isinstance(deps, list):
        errors.append("depends_on: must be a list of non-empty strings")
        return
    for i, d in enumerate(deps):
        if not _is_str(d) or not d:
            errors.append(f"depends_on[{i}]: must be a non-empty string")


def _check_nonempty_str(errors, obj, field, pfx):
    if field not in obj:
        errors.append(f"{pfx}.{field}: required")
        return False
    if not _is_str(obj[field]):
        errors.append(f"{pfx}.{field}: must be a string")
        return False
    if not obj[field]:
        errors.append(f"{pfx}.{field}: must be a non-empty string")
        return False
    return True


def _validate_environments(data, errors):
    if "environments" not in data:
        errors.append("environments: required")
        return
    envs = data["environments"]
    if not isinstance(envs, list) or not envs:
        errors.append("environments: must be a non-empty list")
        return
    for i, env in enumerate(envs):
        pfx = f"environments[{i}]"
        if not isinstance(env, dict):
            errors.append(f"{pfx}: must be an object")
            continue
        _check_nonempty_str(errors, env, "language", pfx)
        versions = None
        if "versions" not in env:
            errors.append(f"{pfx}.versions: required")
        elif not isinstance(env["versions"], list) or not env["versions"]:
            errors.append(f"{pfx}.versions: must be a non-empty list of strings")
        else:
            versions = env["versions"]
            for j, v in enumerate(versions):
                if not _is_str(v) or not v:
                    errors.append(f"{pfx}.versions[{j}]: must be a non-empty string")
        if "manager" not in env:
            errors.append(f"{pfx}.manager: required")
            continue
        mgr = env["manager"]
        mpfx = f"{pfx}.manager"
        if not isinstance(mgr, dict):
            errors.append(f"{mpfx}: must be an object")
            continue
        _check_nonempty_str(errors, mgr, "name", mpfx)
        if "plugins" not in mgr:
            continue
        plugins = mgr["plugins"]
        if not isinstance(plugins, list):
            errors.append(f"{mpfx}.plugins: must be a list")
            continue
        for k, plug in enumerate(plugins):
            ppfx = f"{mpfx}.plugins[{k}]"
            if not isinstance(plug, dict):
                errors.append(f"{ppfx}: must be an object")
                continue
            _check_nonempty_str(errors, plug, "name", ppfx)
            if "virtual_environments" not in plug:
                continue
            venvs = plug["virtual_environments"]
            if not isinstance(venvs, list):
                errors.append(f"{ppfx}.virtual_environments: must be a list")
                continue
            for n, ve in enumerate(venvs):
                vpfx = f"{ppfx}.virtual_environments[{n}]"
                if not isinstance(ve, dict):
                    errors.append(f"{vpfx}: must be an object")
                    continue
                if _check_nonempty_str(errors, ve, "version", vpfx):
                    if versions is not None and ve["version"] not in versions:
                        errors.append(
                            f"{vpfx}.version: '{ve['version']}' is not in the "
                            "environment's versions list")
                _check_nonempty_str(errors, ve, "name", vpfx)


def _validate_preferences(data, errors):
    if "preferences" not in data:
        errors.append("preferences: required")
        return
    prefs = data["preferences"]
    if not isinstance(prefs, list):
        errors.append("preferences: must be a list")
        return
    for i, p in enumerate(prefs):
        pfx = f"preferences[{i}]"
        if not isinstance(p, dict):
            errors.append(f"{pfx}: must be an object")
            continue
        for field in ("name", "domain", "key"):
            if field not in p:
                errors.append(f"{pfx}.{field}: required")
            elif not _is_str(p[field]):
                errors.append(f"{pfx}.{field}: must be a string")
            elif not p[field]:
                errors.append(f"{pfx}.{field}: must be a non-empty string")
        if "value" not in p:
            errors.append(f"{pfx}.value: required")
        if "value_type" not in p:
            errors.append(f"{pfx}.value_type: required")
        elif p["value_type"] not in VALUE_TYPES or not _is_str(p["value_type"]):
            errors.append(
                f"{pfx}.value_type: must be 'bool', 'int', 'string', or 'float', "
                f"got '{p['value_type']}'"
            )
        if "apply_command" not in p:
            errors.append(f"{pfx}.apply_command: required")
        elif not _is_str(p["apply_command"]):
            errors.append(f"{pfx}.apply_command: must be a string")
        elif not p["apply_command"]:
            errors.append(f"{pfx}.apply_command: must be a non-empty string")
        for field in ("check_command", "expected_state"):
            if field in p and not _is_str(p[field]):
                errors.append(f"{pfx}.{field}: must be a string")
        bounds_ok = True
        for field in ("min_version", "max_version"):
            if field in p:
                v = p[field]
                if not _is_str(v) or v not in OS_VERSIONS:
                    errors.append(f"{pfx}.{field}: unknown version '{v}'")
                    bounds_ok = False
        if bounds_ok and "min_version" in p and "max_version" in p:
            lo, hi = p["min_version"], p["max_version"]
            if OS_VERSIONS.index(lo) > OS_VERSIONS.index(hi):
                errors.append(f"{pfx}: min_version '{lo}' is later than max_version '{hi}'")
        if "enabled" in p and not isinstance(p["enabled"], bool):
            errors.append(f"{pfx}.enabled: must be a boolean")


def _validate_manifest(data, errors):
    if "profiles" not in data:
        errors.append("profiles: required")
        return
    profiles = data["profiles"]
    if not isinstance(profiles, dict) or not profiles:
        errors.append("profiles: must be a non-empty object")
        return
    for name, prof in profiles.items():
        pfx = f"profiles.{name}"
        if not isinstance(prof, dict):
            errors.append(f"{pfx}: must be an object")
            continue
        if "modules" not in prof:
            errors.append(f"{pfx}.modules: required")
        elif not isinstance(prof["modules"], list) or not prof["modules"]:
            errors.append(f"{pfx}.modules: must be a non-empty list of strings")
        else:
            for i, m in enumerate(prof["modules"]):
                if not _is_str(m) or not m:
                    errors.append(f"{pfx}.modules[{i}]: must be a non-empty string")
        if "extends" in prof:
            ext = prof["extends"]
            if not _is_str(ext) or not ext:
                errors.append(f"{pfx}.extends: must be a non-empty string")
            elif ext not in profiles:
                errors.append(f"{pfx}.extends: unknown profile '{ext}'")


def _validate_dock(data, errors):
    if data.get("os") != "macos":
        errors.append("dock: 'os' is required and must be 'macos'")
    if "items" not in data:
        errors.append("items: required")
        return
    items = data["items"]
    if not isinstance(items, list):
        errors.append("items: must be a non-empty list of strings")
        return
    if not items:
        errors.append("items: must be a non-empty list of strings")
        return
    for i, item in enumerate(items):
        if not _is_str(item):
            errors.append(f"items[{i}]: must be a string")


def _validate_os(data, errors):
    if "os" not in data:
        return
    osv = data["os"]
    if not isinstance(osv, dict):
        errors.append("os: must be an object")
        return

    if "name" not in osv:
        errors.append("os.name: required")
    elif not _is_str(osv["name"]):
        errors.append("os.name: must be a string")
    elif osv["name"] not in OS_NAMES:
        errors.append(
            f"os.name: unsupported value '{osv['name']}' "
            f"(expected one of: {', '.join(OS_NAMES)})"
        )

    needs_pm = "packages" in osv or "applications" in osv
    if "package_manager" in osv:
        pm = osv["package_manager"]
        if not _is_str(pm):
            errors.append("os.package_manager: must be a string")
        elif pm not in PACKAGE_MANAGERS:
            errors.append(
                f"os.package_manager: unsupported value '{pm}' "
                f"(expected one of: {', '.join(PACKAGE_MANAGERS)})"
            )
    elif needs_pm:
        errors.append("os.package_manager: required when packages or applications are present")

    if "packages" in osv:
        _check_str_list(errors, osv["packages"], "os.packages")
    if "applications" in osv:
        _check_str_list(errors, osv["applications"], "os.applications")


def _validate_actions(data, errors):
    if "actions" not in data:
        return
    actions = data["actions"]
    if not isinstance(actions, list):
        errors.append("actions: must be a list")
        return
    for i, action in enumerate(actions):
        if not isinstance(action, dict):
            errors.append(f"actions[{i}]: must be an object")
    for i, action in enumerate(actions):
        if not isinstance(action, dict):
            continue
        p = f"actions[{i}]"

        atype = action.get("type")
        if "type" not in action:
            errors.append(f"{p}.type: required")
        elif not _is_str(atype):
            errors.append(f"{p}.type: must be a string")
        elif atype not in ACTION_TYPES:
            errors.append(f"{p}.type: unknown type '{atype}'")

        source = action.get("source")
        if "source" not in action:
            errors.append(f"{p}.source: required")
        elif not _is_str(source):
            errors.append(f"{p}.source: must be a string")
        elif not source:
            errors.append(f"{p}.source: must be a non-empty string")
        elif source != WILDCARD and source.startswith("/"):
            errors.append(f"{p}.source: must be module-relative")

        dest_required = atype in ("link", "copy")
        if "destination" not in action or action["destination"] is None and atype == "run":
            if dest_required:
                errors.append(f"{p}.destination: required")
        else:
            dest = action["destination"]
            if not _is_str(dest):
                errors.append(f"{p}.destination: must be a string")
            elif not (dest.startswith("/") or dest.startswith("~")):
                errors.append(f"{p}.destination: must start with '/' or '~'")
            elif source == WILDCARD and atype != "run" and not dest.endswith("/"):
                errors.append(f"{p}.destination: must end with '/' for wildcard source")

        for flag in ("hidden", "elevated"):
            if flag in action and not isinstance(action[flag], bool):
                errors.append(f"{p}.{flag}: must be a boolean")


def validate_all(configs):
    for cfg in configs:
        if cfg.parse_error:
            cfg.errors = [cfg.parse_error]
        else:
            cfg.errors = validate_data(cfg.data)

    by_dir = {}
    for cfg in configs:
        if cfg.is_module:
            by_dir.setdefault(cfg.module_dir_rel, []).append(cfg)
    for name, group in by_dir.items():
        if len(group) > 1:
            for cfg in group:
                cfg.errors.append(f"duplicate 'module' schema in '{name}'")

    docks = [c for c in configs if c.schema == "dock"]
    if len(docks) > 1:
        for cfg in docks:
            cfg.errors.append("multiple 'dock' schemas found \u2014 only one is allowed")

    manifests = [c for c in configs if c.schema == "manifest"]
    root_manifests = []
    for cfg in manifests:
        if cfg.module_dir_rel is not None:
            cfg.errors.append(
                f"manifest schema must be in the root directory, found in '{cfg.module_dir_rel}'")
        else:
            root_manifests.append(cfg)
    if len(root_manifests) > 1:
        for cfg in root_manifests:
            cfg.errors.append("multiple 'manifest' schemas found \u2014 only one is allowed")

    files = []
    for cfg in configs:
        entry = {"path": cfg.rel, "valid": not cfg.errors}
        if cfg.errors:
            entry["errors"] = list(cfg.errors)
        files.append(entry)
    return {"valid": all(f["valid"] for f in files), "files": files}


# --------------------------------------------------------------------------
# Planning
# --------------------------------------------------------------------------

class PlanError(Exception):
    def __init__(self, kind, details, payload=None):
        super().__init__(kind)
        self.kind = kind
        self.details = details
        self.payload = payload or {"error": kind, "details": details}


def _expand_home(path):
    home = os.environ.get("HOME") or os.path.expanduser("~")
    if path == "~":
        return home
    if path.startswith("~/"):
        return home.rstrip("/") + path[1:]
    if path.startswith("~"):
        return os.path.expanduser(path)
    return path


def _hide(dest):
    head, tail = os.path.split(dest)
    if tail and not tail.startswith("."):
        tail = "." + tail
    return os.path.join(head, tail) if head else tail


def _file_action(atype, source, dest, hidden, elevated):
    out = {"type": atype, "source": source}
    if atype != "run":
        d = os.path.normpath(_expand_home(dest))
        if hidden:
            d = _hide(d)
        out["destination"] = d
    out["elevated"] = elevated
    return out


def _wildcard_matches(module_dir):
    names = []
    for name in os.listdir(module_dir):
        full = os.path.join(module_dir, name)
        if os.path.isdir(full):
            continue
        if name.startswith(".") or name.endswith(CONFIG_EXTS):
            continue
        names.append(name)
    return sorted(names)


def build_module_plan(name, module_dir, data):
    actions = []
    osv = data.get("os") or {}
    pm = osv.get("package_manager")
    for pkg in sorted(osv.get("packages") or []):
        actions.append({"type": "install_package", "manager": pm, "package": pkg})
    for app in sorted(osv.get("applications") or []):
        actions.append({"type": "install_application", "manager": pm, "application": app})

    for action in data.get("actions") or []:
        atype = action["type"]
        source = action["source"]
        dest = action.get("destination")
        hidden = action.get("hidden", False)
        elevated = action.get("elevated", False)
        if source == WILDCARD:
            for fname in _wildcard_matches(module_dir):
                d = None if atype == "run" else dest + fname
                actions.append(_file_action(
                    atype, os.path.join(module_dir, fname), d, hidden, elevated))
            continue
        src = os.path.normpath(os.path.join(module_dir, source))
        if not os.path.exists(src):
            raise PlanError(
                "file_not_found",
                f"module '{name}': missing source file '{source}'",
            )
        actions.append(_file_action(atype, src, dest, hidden, elevated))
    return {"name": name, "actions": actions}


def _preference_action(p):
    out = {"type": "set_preference"}
    for k in ("name", "domain", "key", "value", "value_type", "apply_command"):
        out[k] = p[k]
    if "check_command" in p:
        out["check_command"] = p["check_command"]
        if "expected_state" in p:
            out["expected_state"] = p["expected_state"]
    return out


def _version_ok(p, os_version):
    if os_version is None:
        return True
    idx = OS_VERSIONS.index(os_version)
    lo = OS_VERSIONS.index(p["min_version"]) if "min_version" in p else 0
    hi = OS_VERSIONS.index(p["max_version"]) if "max_version" in p else len(OS_VERSIONS) - 1
    return lo <= idx <= hi


def _detect_conflicts(modules):
    by_dest = {}
    for mod in modules:
        for a in mod["actions"]:
            if a["type"] in ("link", "copy"):
                by_dest.setdefault(a["destination"], []).append(
                    {"module": mod["name"], "type": a["type"], "source": a["source"]})
    conflicts = []
    for dest in sorted(by_dest):
        sources = by_dest[dest]
        if len(sources) > 1:
            sources.sort(key=lambda s: (s["module"], s["source"], s["type"]))
            conflicts.append({"destination": dest, "sources": sources})
    return conflicts


def _environment_actions(env):
    lang = env["language"]
    mgr = env["manager"]["name"]
    plugins = env["manager"].get("plugins") or []
    out = [{"type": "install_runtime", "language": lang, "version": v, "manager": mgr}
           for v in env["versions"]]
    out += [{"type": "install_plugin", "manager": mgr, "plugin": p["name"]} for p in plugins]
    for p in plugins:
        for ve in p.get("virtual_environments") or []:
            out.append({"type": "create_virtual_env", "language": lang, "manager": mgr,
                        "plugin": p["name"], "version": ve["version"], "name": ve["name"]})
    return out


def _order_modules(deps, priority=None):
    """Topologically order modules (tie-break by priority, else alphabetical)."""
    if priority is None:
        key = lambda n: (0, n)
    else:
        key = lambda n: (priority.get(n, len(priority)), n)
    for name in sorted(deps):
        for d in sorted(deps[name]):
            if d not in deps:
                raise PlanError("missing_dependency", None, payload={
                    "error": "missing_dependency", "module": name, "missing": d})
    remaining = {n: set(ds) for n, ds in deps.items()}
    dependents = {n: [] for n in deps}
    for n, ds in deps.items():
        for d in ds:
            dependents[d].append(n)
    ready = [(key(n), n) for n, ds in remaining.items() if not ds]
    heapq.heapify(ready)
    order = []
    while ready:
        _, n = heapq.heappop(ready)
        order.append(n)
        for m in dependents[n]:
            remaining[m].discard(n)
            if not remaining[m]:
                heapq.heappush(ready, (key(m), m))
    if len(order) < len(deps):
        left = {n for n in deps if n not in set(order)}
        # every leftover node has a leftover dependency; walk until a repeat
        start = min(left)
        path, seen = [start], {start: 0}
        cur = start
        while True:
            cur = min(d for d in deps[cur] if d in left)
            if cur in seen:
                cycle = path[seen[cur]:] + [cur]
                break
            seen[cur] = len(path)
            path.append(cur)
        raise PlanError("circular_dependency", None, payload={
            "error": "circular_dependency", "cycle": cycle})
    return order


def find_manifest(configs):
    for cfg in configs:
        if cfg.schema == "manifest" and cfg.module_dir_rel is None:
            return cfg
    return None


def resolve_profile(profiles, name):
    """Return the ordered, deduplicated module list for a profile."""
    chain, seen = [], {}
    cur = name
    while cur is not None:
        if cur in seen:
            cycle = chain[seen[cur]:] + [cur]
            raise PlanError("circular_inheritance", None, payload={
                "error": "circular_inheritance", "cycle": cycle})
        seen[cur] = len(chain)
        chain.append(cur)
        cur = profiles[cur].get("extends")
    out = []
    for prof in reversed(chain):
        for m in profiles[prof]["modules"]:
            if m not in out:
                out.append(m)
    return out


def _check_profile(name, modules, known):
    missing = sorted({m for m in modules if m not in known})
    if missing:
        raise PlanError("invalid_profile", None, payload={
            "error": "invalid_profile", "profile": name, "missing_modules": missing})


def _group_names(configs):
    return {c.module_dir_rel for c in configs
            if c.module_dir_rel is not None and c.schema in SCHEMAS
            and c.schema != "manifest"}


def list_profiles(root):
    configs = discover(root)
    report = validate_all(configs)
    if not report["valid"]:
        raise PlanError("validation_failed", report)
    man = find_manifest(configs)
    if man is None:
        return {"profiles": []}
    profiles = man.data["profiles"]
    resolved = {n: resolve_profile(profiles, n) for n in sorted(profiles)}
    known = _group_names(configs)
    for n in sorted(resolved):
        _check_profile(n, resolved[n], known)
    return {"profiles": [{"name": n, "modules": sorted(resolved[n])} for n in sorted(resolved)]}


def plan(root, os_filter=None, module_filter=None, os_version=None, profile=None):
    if os_version is not None and os_version not in OS_VERSIONS:
        raise PlanError("unknown_os_version", f"unknown version '{os_version}'")
    configs = discover(root)
    report = validate_all(configs)
    if not report["valid"]:
        raise PlanError("validation_failed", report)
    if not configs:
        raise PlanError("no_configs", f"no rig config files found in '{root}'")

    profile_order = None
    if profile is not None:
        man = find_manifest(configs)
        if man is None:
            raise PlanError("no_manifest", "no manifest found but --profile was specified")
        profiles = man.data["profiles"]
        if profile not in profiles:
            raise PlanError("unknown_profile", f"unknown profile '{profile}'")
        # Resolve and check every profile, as list-profiles does; the
        # alphabetically first invalid profile is reported.
        all_resolved = {n: resolve_profile(profiles, n) for n in sorted(profiles)}
        known = _group_names(configs)
        for n in sorted(all_resolved):
            _check_profile(n, all_resolved[n], known)
        resolved = all_resolved[profile]
        if module_filter is not None:
            resolved = [m for m in resolved if m in module_filter]
        profile_order = resolved

    groups = {}
    for cfg in configs:
        name = cfg.module_dir_rel
        if name is None or cfg.schema not in SCHEMAS or cfg.schema == "manifest":
            continue
        groups.setdefault(name, {"module": None, "prefs": [], "dock": None, "envs": [],
                                 "deps": set(), "dir": None})
        g = groups[name]
        g["dir"] = os.path.dirname(os.path.abspath(cfg.abspath))
        g["deps"].update(cfg.data.get("depends_on") or [])
        if cfg.schema == "module":
            g["module"] = cfg
        elif cfg.schema == "preferences":
            g["prefs"].append(cfg)
        elif cfg.schema == "environments":
            g["envs"].append(cfg)
        else:
            g["dock"] = cfg

    if profile_order is not None:
        i = 0
        while i < len(profile_order):
            g = groups.get(profile_order[i])
            if g is not None:
                for d in sorted(g["deps"]):
                    if d not in profile_order:
                        profile_order.append(d)
            i += 1
        module_filter = set(profile_order)

    result = []
    deps = {}
    for name in sorted(groups):
        if module_filter is not None and name not in module_filter:
            continue
        g = groups[name]
        mod_cfg = g["module"]
        if mod_cfg is not None:
            osv = mod_cfg.data.get("os")
            if os_filter is not None and osv is not None and osv.get("name") != os_filter:
                continue
        dock_included = g["dock"] is not None and (os_filter is None or os_filter == "macos")
        if mod_cfg is None and not g["prefs"] and not g["envs"] and not dock_included:
            continue
        deps[name] = g["deps"]

        if mod_cfg is not None:
            entry = build_module_plan(name, g["dir"], mod_cfg.data)
        else:
            entry = {"name": name, "actions": []}
        for pcfg in g["prefs"]:
            for p in pcfg.data["preferences"]:
                if p.get("enabled", True) is False or not _version_ok(p, os_version):
                    continue
                entry["actions"].append(_preference_action(p))
        if dock_included:
            entry["actions"].append(
                {"type": "configure_dock", "items": list(g["dock"].data["items"])})
        for ecfg in g["envs"]:
            for env in ecfg.data["environments"]:
                entry["actions"].extend(_environment_actions(env))
        result.append(entry)

    priority = None
    if profile_order is not None:
        priority = {n: i for i, n in enumerate(profile_order)}
    order = _order_modules(deps, priority)
    by_name = {m["name"]: m for m in result}
    result = [by_name[n] for n in order]

    conflicts = _detect_conflicts(result)
    if conflicts:
        raise PlanError("conflict", None, payload={"error": "conflict", "conflicts": conflicts})
    return {"modules": result}


# --------------------------------------------------------------------------
# Build (standalone installer packages)
# --------------------------------------------------------------------------

INSTALLER_NAME = "install.sh"

_INSTALLER_HEADER = r'''#!/usr/bin/env bash
# Generated by rig. Standalone installer for profile {profile} ({os}).
set -u
SCRIPT_DIR="$(cd "$(dirname "${{BASH_SOURCE[0]}}")" && pwd)"
cd "$SCRIPT_DIR" || exit 1

DRY_RUN=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
  esac
done

RIG_FAILED=0

rig_step() {{
  if [ "$DRY_RUN" -eq 1 ]; then
    printf '%s\n' "$1"
    return 1
  fi
  return 0
}}

rig_fail() {{
  echo "rig: action failed: $1" >&2
  RIG_FAILED=1
}}

rig_sudo() {{
  if [ "$(id -u)" -eq 0 ]; then
    "$@"
  elif command -v sudo >/dev/null 2>&1; then
    sudo "$@"
  else
    "$@"
  fi
}}

rig_run_script() {{
  local elevated="$1" src="$2"
  if [ -x "$src" ]; then
    if [ "$elevated" = 1 ]; then rig_sudo "$src"; else "$src"; fi
  else
    if [ "$elevated" = 1 ]; then rig_sudo bash "$src"; else bash "$src"; fi
  fi
}}

'''

_INSTALLER_FOOTER = '''
if [ "$DRY_RUN" -eq 0 ] && [ "$RIG_FAILED" -ne 0 ]; then
  exit 1
fi
exit 0
'''


def _q(v):
    return shlex.quote(str(v))


def _pkg_cmd(manager, name, application, os_name):
    if manager == "brew":
        return f"brew install --cask {_q(name)}" if application else f"brew install {_q(name)}"
    if manager == "apt":
        return f"rig_sudo apt-get install -y {_q(name)}"
    if manager == "yum":
        return f"rig_sudo yum install -y {_q(name)}"
    return f"{_q(manager)} install {_q(name)}"


def _dock_cmds(items):
    lines = ["defaults write com.apple.dock persistent-apps -array"]
    for item in items:
        path = item if item.startswith("/") else f"/Applications/{item}.app"
        tile = ("<dict><key>tile-data</key><dict><key>file-data</key><dict>"
                "<key>_CFURLString</key><string>" + path + "</string>"
                "<key>_CFURLStringType</key><integer>0</integer>"
                "</dict></dict></dict>")
        lines.append(f"defaults write com.apple.dock persistent-apps -array-add {_q(tile)}")
    lines.append("killall Dock")
    return lines


def _runtime_cmds(a):
    mgr, lang, ver = a["manager"], a["language"], a["version"]
    if mgr == "pyenv":
        return [f"pyenv install -s {_q(ver)}"]
    if mgr == "asdf":
        return [f"asdf plugin add {_q(lang)} || true", f"asdf install {_q(lang)} {_q(ver)}"]
    return [f"{_q(mgr)} install {_q(lang)} {_q(ver)}"]


def _plugin_cmds(a):
    mgr, plug = a["manager"], a["plugin"]
    if mgr == "pyenv":
        return [
            'RIG_PYENV_ROOT="${PYENV_ROOT:-$HOME/.pyenv}"',
            f'RIG_PLUGIN_DIR="$RIG_PYENV_ROOT/plugins/"{_q(plug)}',
            'mkdir -p "$RIG_PYENV_ROOT/plugins"',
            'if [ ! -d "$RIG_PLUGIN_DIR" ]; then git clone '
            f'{_q("https://github.com/pyenv/" + plug + ".git")} "$RIG_PLUGIN_DIR"; fi',
        ]
    if mgr == "asdf":
        return [f"asdf plugin add {_q(plug)} || true"]
    return [f"{_q(mgr)} plugin install {_q(plug)}"]


def _venv_cmds(a):
    mgr, plug, ver, name = a["manager"], a["plugin"], a["version"], a["name"]
    if mgr == "pyenv":
        return [f"pyenv virtualenv {_q(ver)} {_q(name)}"]
    if mgr == "asdf":
        return [f"asdf {_q(plug.replace('asdf-', '', 1))} {_q(a['language'])} "
                f"{_q(ver)} {_q(name)}"]
    return [f"{_q(mgr)} {_q(plug)} {_q(ver)} {_q(name)}"]


def _action_block(a, rel_sources, os_name):
    t = a["type"]
    if t == "install_package":
        line = f"install_package {a['manager']} {a['package']}"
        cmds = [_pkg_cmd(a["manager"], a["package"], False, os_name)]
    elif t == "install_application":
        line = f"install_application {a['manager']} {a['application']}"
        cmds = [_pkg_cmd(a["manager"], a["application"], True, os_name)]
    elif t in ("link", "copy", "run"):
        rel = rel_sources[a["source"]]
        src = f'"$SCRIPT_DIR"/{_q(rel)}'
        sudo = "rig_sudo " if a.get("elevated") else ""
        if t == "run":
            line = f"run {rel}"
            cmds = [f"rig_run_script {1 if a.get('elevated') else 0} {src}"]
        else:
            dest = a["destination"]
            line = f"{t} {rel} {dest}"
            parent = os.path.dirname(dest) or "/"
            op = f"ln -sfn {src} {_q(dest)}" if t == "link" else f"cp -f {src} {_q(dest)}"
            cmds = [f"{sudo}mkdir -p {_q(parent)}", f"{sudo}{op}"]
    elif t == "set_preference":
        line = f"set_preference {a['name']}"
        apply = f"bash -c {_q(a['apply_command'])}"
        if "check_command" in a and "expected_state" in a:
            cmds = [
                f"RIG_CURRENT=\"$(bash -c {_q(a['check_command'])} 2>/dev/null)\"",
                f"if [ \"$RIG_CURRENT\" != {_q(a['expected_state'])} ]; then {apply}; fi",
            ]
        else:
            cmds = [apply]
    elif t == "configure_dock":
        line = f"configure_dock {len(a['items'])} items"
        cmds = _dock_cmds(a["items"])
    elif t == "install_runtime":
        line = f"install_runtime {a['manager']} {a['language']} {a['version']}"
        cmds = _runtime_cmds(a)
    elif t == "install_plugin":
        line = f"install_plugin {a['manager']} {a['plugin']}"
        cmds = _plugin_cmds(a)
    elif t == "create_virtual_env":
        line = f"create_virtual_env {a['manager']} {a['plugin']} {a['name']}"
        cmds = _venv_cmds(a)
    else:  # pragma: no cover - plan never emits other types
        raise ValueError(t)
    full = "[rig] " + line
    body = " &&\n".join("    " + c for c in cmds)
    return (f"if rig_step {_q(full)}; then\n"
            f"  if ! {{\n{body}\n  }}; then rig_fail {_q(line)}; fi\n"
            f"fi\n")


def _render_installer(profile, os_name, modules, rel_sources):
    parts = [_INSTALLER_HEADER.format(profile=profile, os=os_name)]
    for mod in modules:
        for a in mod["actions"]:
            parts.append(_action_block(a, rel_sources, os_name))
    parts.append(_INSTALLER_FOOTER)
    return "".join(parts)


def _leaf_profiles(profiles):
    extended = {p.get("extends") for p in profiles.values() if isinstance(p, dict)}
    return sorted(n for n in profiles if n not in extended)


def _write_package(root, output, profile, os_name, result, release):
    name = f"{profile}-{os_name}-package"
    pdir = os.path.join(output, name)
    rel_sources = {}
    for mod in result["modules"]:
        for a in mod["actions"]:
            if a["type"] in ("link", "copy", "run"):
                rel_sources[a["source"]] = os.path.relpath(a["source"], root).replace(os.sep, "/")
    if os.path.lexists(pdir):
        if os.path.isdir(pdir) and not os.path.islink(pdir):
            shutil.rmtree(pdir)
        else:
            os.remove(pdir)
    os.makedirs(pdir)
    for src, rel in rel_sources.items():
        dst = os.path.join(pdir, *rel.split("/"))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
    inst = os.path.join(pdir, INSTALLER_NAME)
    with open(inst, "w", encoding="utf-8") as fh:
        fh.write(_render_installer(profile, os_name, result["modules"], rel_sources))
    os.chmod(inst, 0o755)
    entry = {"profile": profile, "os": os_name, "directory": pdir,
             "modules": [m["name"] for m in result["modules"]]}
    if release:
        arc = os.path.join(output, name + ".tar.gz")
        if os.path.lexists(arc):
            os.remove(arc)
        with tarfile.open(arc, "w:gz") as tf:
            for child in sorted(os.listdir(pdir)):
                tf.add(os.path.join(pdir, child), arcname=child)
        entry["archive"] = arc
    return entry


def build(root, os_name, os_version=None, profile=None, output=None, release=False):
    if not os_name:
        raise PlanError("missing_flag", "--os is required for build")
    configs = discover(root)
    report = validate_all(configs)
    if not report["valid"]:
        raise PlanError("validation_failed", report)
    man = find_manifest(configs)
    if profile is not None:
        targets = [profile]
    elif man is not None:
        profiles = man.data["profiles"]
        for n in sorted(profiles):
            resolve_profile(profiles, n)
        targets = _leaf_profiles(profiles)
    else:
        targets = [None]
    results = []
    for prof in targets:
        results.append((prof or "default",
                        plan(root, os_name, None, os_version, prof)))
    if output is None:
        output = "build"
    os.makedirs(output, exist_ok=True)
    packages = [_write_package(root, output, prof, os_name, res, release)
                for prof, res in sorted(results, key=lambda x: x[0])]
    return {"packages": packages}


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig", description="Dry-run provisioning planner")
    sub = parser.add_subparsers(dest="command", required=True)
    p_val = sub.add_parser("validate", help="validate rig configs")
    p_val.add_argument("dir")
    p_plan = sub.add_parser("plan", help="generate a provisioning plan")
    p_plan.add_argument("dir")
    p_plan.add_argument("--os", dest="os_name")
    p_plan.add_argument("--module", dest="modules", nargs="+", action="extend")
    p_plan.add_argument("--os-version", dest="os_version")
    p_plan.add_argument("--profile", dest="profile")
    p_lp = sub.add_parser("list-profiles", help="list resolved profiles")
    p_lp.add_argument("dir")
    p_b = sub.add_parser("build", help="generate standalone installer packages")
    p_b.add_argument("dir")
    p_b.add_argument("--os", dest="os_name")
    p_b.add_argument("--os-version", dest="os_version")
    p_b.add_argument("--profile", dest="profile")
    p_b.add_argument("--output", dest="output")
    p_b.add_argument("--release", action="store_true")
    args = parser.parse_args(argv)

    root = os.path.abspath(args.dir)

    if args.command == "validate":
        report = validate_all(discover(root))
        print(json.dumps(report))
        return 0 if report["valid"] else 1

    try:
        if args.command == "list-profiles":
            result = list_profiles(root)
        elif args.command == "build":
            result = build(root, args.os_name, args.os_version, args.profile,
                           args.output, args.release)
        else:
            result = plan(root, args.os_name, set(args.modules) if args.modules else None,
                          args.os_version, args.profile)
    except PlanError as exc:
        sys.stderr.write(json.dumps(exc.payload) + "\n")
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
