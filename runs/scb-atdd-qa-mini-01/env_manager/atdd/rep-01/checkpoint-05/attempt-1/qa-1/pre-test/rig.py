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
SCHEMAS = ("module", "preferences", "dock", "environments", "manifest")
VALUE_TYPES = ("bool", "int", "string", "float")
OS_VERSIONS = (
    "yosemite", "el_capitan", "sierra", "high_sierra", "mojave",
    "catalina", "big_sur", "monterey", "ventura", "sonoma",
)
PREF_REQUIRED = ("name", "domain", "key", "value", "value_type", "apply_command")


class PlanError(Exception):
    def __init__(self, error, details):
        super().__init__(error)
        self.error = error
        self.details = details


# --------------------------------------------------------------------------
# Discovery
# --------------------------------------------------------------------------

def parse_file(path):
    """Return (data, error_message)."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
        if path.endswith(".json"):
            return json.loads(text), None
        return yaml.safe_load(text), None
    except Exception as exc:  # noqa: BLE001 - any parse failure is reported
        msg = str(exc).strip().replace("\n", " ") or exc.__class__.__name__
        return None, "parse error: " + msg


def discover(root):
    """Return list of dicts: {path, abs, data, errors} sorted by path."""
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(filenames):
            if not name.lower().endswith(CONFIG_EXTS):
                continue
            abs_path = os.path.join(dirpath, name)
            if not os.path.isfile(abs_path):
                continue
            rel = os.path.relpath(abs_path, root).replace(os.sep, "/")
            data, err = parse_file(abs_path)
            if err is not None:
                found.append({"path": rel, "abs": abs_path, "data": None,
                              "errors": [err], "parse_error": True})
                continue
            if not isinstance(data, dict) or "version" not in data:
                continue
            found.append({"path": rel, "abs": abs_path, "data": data,
                          "errors": [], "parse_error": False})
    found.sort(key=lambda f: f["path"])
    return found


def module_name_of(rel_path):
    d = os.path.dirname(rel_path)
    return d if d else None


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def _is_str(v):
    return isinstance(v, str)


def _check_str_list(value, field, errors):
    if not isinstance(value, list):
        errors.append(f"{field}: must be a list")
        return
    for i, item in enumerate(value):
        if not isinstance(item, str):
            errors.append(f"{field}[{i}]: must be a string")
        elif not item.strip():
            errors.append(f"{field}[{i}]: must be a non-empty string")


def validate_config(data):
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
    if "depends_on" in data:
        _validate_depends_on(data["depends_on"], errors)
    if schema == "environments":
        _validate_environments(data, errors)
        return errors
    if schema == "preferences":
        _validate_preferences(data, errors)
        return errors
    if schema == "dock":
        _validate_dock(data, errors)
        return errors
    if schema == "manifest":
        _validate_manifest(data, errors)
        return errors

    if "os" in data:
        osv = data["os"]
        if not isinstance(osv, dict):
            errors.append("os: must be an object")
        else:
            if "name" not in osv:
                errors.append("os.name: required")
            elif not _is_str(osv["name"]):
                errors.append("os.name: must be a string")
            elif osv["name"] not in OS_NAMES:
                errors.append(f"os.name: must be 'macos' or 'linux' (unsupported value '{osv['name']}')")

            if "package_manager" in osv:
                pm = osv["package_manager"]
                if not _is_str(pm):
                    errors.append("os.package_manager: must be a string")
                elif pm not in PACKAGE_MANAGERS:
                    errors.append(f"os.package_manager: must be 'brew', 'apt', or 'yum' (unsupported value '{pm}')")
            elif "packages" in osv or "applications" in osv:
                errors.append(
                    "os.package_manager: required when packages or applications are present")

            if "packages" in osv:
                _check_str_list(osv["packages"], "os.packages", errors)
            if "applications" in osv:
                _check_str_list(osv["applications"], "os.applications", errors)

    if "actions" in data:
        actions = data["actions"]
        if not isinstance(actions, list):
            errors.append("actions: must be a list")
        else:
            for i, act in enumerate(actions):
                _validate_action(i, act, errors)
    return errors


def _nonempty_str(v):
    return isinstance(v, str) and bool(v.strip())


def _validate_depends_on(value, errors):
    if not isinstance(value, list):
        errors.append("depends_on: must be a list of non-empty strings")
        return
    for i, item in enumerate(value):
        if not _nonempty_str(item):
            errors.append(f"depends_on[{i}]: must be a non-empty string")


def _validate_environments(data, errors):
    if "environments" not in data:
        errors.append("environments: required")
        return
    envs = data["environments"]
    if not isinstance(envs, list) or not envs:
        errors.append("environments: must be a non-empty list")
        return
    for i, env in enumerate(envs):
        p = f"environments[{i}]"
        if not isinstance(env, dict):
            errors.append(f"{p}: must be an object")
            continue
        if "language" not in env:
            errors.append(f"{p}.language: required")
        elif not _nonempty_str(env["language"]):
            errors.append(f"{p}.language: must be a non-empty string")
        versions = []
        if "versions" not in env:
            errors.append(f"{p}.versions: required")
        elif not isinstance(env["versions"], list) or not env["versions"]:
            errors.append(f"{p}.versions: must be a non-empty list of non-empty strings")
        else:
            for j, v in enumerate(env["versions"]):
                if not _nonempty_str(v):
                    errors.append(f"{p}.versions[{j}]: must be a non-empty string")
                else:
                    versions.append(v)
        if "manager" not in env:
            errors.append(f"{p}.manager: required")
            continue
        mgr = env["manager"]
        if not isinstance(mgr, dict):
            errors.append(f"{p}.manager: must be an object")
            continue
        if "name" not in mgr:
            errors.append(f"{p}.manager.name: required")
        elif not _nonempty_str(mgr["name"]):
            errors.append(f"{p}.manager.name: must be a non-empty string")
        if "plugins" not in mgr:
            continue
        plugins = mgr["plugins"]
        if not isinstance(plugins, list):
            errors.append(f"{p}.manager.plugins: must be a list")
            continue
        for k, pl in enumerate(plugins):
            pp = f"{p}.manager.plugins[{k}]"
            if not isinstance(pl, dict):
                errors.append(f"{pp}: must be an object")
                continue
            if "name" not in pl:
                errors.append(f"{pp}.name: required")
            elif not _nonempty_str(pl["name"]):
                errors.append(f"{pp}.name: must be a non-empty string")
            if "virtual_environments" not in pl:
                continue
            venvs = pl["virtual_environments"]
            if not isinstance(venvs, list):
                errors.append(f"{pp}.virtual_environments: must be a list")
                continue
            for m, ve in enumerate(venvs):
                vp = f"{pp}.virtual_environments[{m}]"
                if not isinstance(ve, dict):
                    errors.append(f"{vp}: must be an object")
                    continue
                if "version" not in ve:
                    errors.append(f"{vp}.version: required")
                elif not _is_str(ve["version"]):
                    errors.append(f"{vp}.version: must be a string")
                elif ve["version"] not in versions:
                    errors.append(f"{vp}.version: '{ve['version']}' is not in the "
                                  "environment's versions list")
                if "name" not in ve:
                    errors.append(f"{vp}.name: required")
                elif not _nonempty_str(ve["name"]):
                    errors.append(f"{vp}.name: must be a non-empty string")


def env_actions(env):
    lang = env["language"]
    mgr = env["manager"]["name"]
    out = [{"type": "install_runtime", "language": lang, "version": v, "manager": mgr}
           for v in env["versions"]]
    plugins = env["manager"].get("plugins") or []
    for pl in plugins:
        out.append({"type": "install_plugin", "manager": mgr, "plugin": pl["name"]})
    for pl in plugins:
        for ve in pl.get("virtual_environments") or []:
            out.append({"type": "create_virtual_env", "language": lang, "manager": mgr,
                        "plugin": pl["name"], "version": ve["version"],
                        "name": ve["name"]})
    return out


def order_modules(modules, deps, priority=None):
    """Topologically order modules (ties by priority, else alphabetical)."""
    import heapq
    included = {m["name"] for m in modules}
    for name in sorted(included):
        for d in sorted(deps.get(name, ())):
            if d not in included:
                raise PlanError("missing_dependency", {"module": name, "missing": d})
    indeg = {n: len(deps.get(n, ())) for n in included}
    dependents = {n: [] for n in included}
    for n in included:
        for d in deps.get(n, ()):
            dependents[d].append(n)
    def key(n):
        return (priority.get(n, len(priority)), n) if priority is not None else (0, n)
    heap = [key(n) for n in included if indeg[n] == 0]
    heapq.heapify(heap)
    order = []
    while heap:
        n = heapq.heappop(heap)[1]
        order.append(n)
        for m in dependents[n]:
            indeg[m] -= 1
            if indeg[m] == 0:
                heapq.heappush(heap, key(m))
    if len(order) != len(included):
        remaining = sorted(included - set(order))
        raise PlanError("circular_dependency", find_cycle(remaining, deps))
    by_name = {m["name"]: m for m in modules}
    return [by_name[n] for n in order]


def find_cycle(nodes, deps):
    nodeset = set(nodes)
    # every remaining node has at least one dependency in the remaining set;
    # walk until a node repeats.
    cur = nodes[0]
    path, seen = [], {}
    while cur not in seen:
        seen[cur] = len(path)
        path.append(cur)
        cur = sorted(d for d in deps.get(cur, ()) if d in nodeset)[0]
    return path[seen[cur]:] + [cur]


def _validate_preferences(data, errors):
    if "preferences" not in data:
        errors.append("preferences: required")
        return
    prefs = data["preferences"]
    if not isinstance(prefs, list):
        errors.append("preferences: must be a list")
        return
    for i, pr in enumerate(prefs):
        p = f"preferences[{i}]"
        if not isinstance(pr, dict):
            errors.append(f"{p}: must be an object")
            continue
        for field in PREF_REQUIRED:
            if field not in pr:
                errors.append(f"{p}.{field}: required")
        for field in ("name", "domain", "key", "apply_command",
                      "check_command", "expected_state"):
            if field in pr and not _is_str(pr[field]):
                errors.append(f"{p}.{field}: must be a string")
        if "value_type" in pr and pr["value_type"] not in VALUE_TYPES:
            vt = pr["value_type"]
            errors.append(
                f"{p}.value_type: must be 'bool', 'int', 'string', or 'float', got '{vt}'")
        valid_range = True
        for field in ("min_version", "max_version"):
            if field in pr:
                v = pr[field]
                if not _is_str(v) or v not in OS_VERSIONS:
                    errors.append(f"{p}.{field}: unknown version '{v}'")
                    valid_range = False
        if valid_range and "min_version" in pr and "max_version" in pr:
            lo, hi = pr["min_version"], pr["max_version"]
            if OS_VERSIONS.index(lo) > OS_VERSIONS.index(hi):
                errors.append(f"{p}: min_version '{lo}' is later than max_version '{hi}'")
        if "enabled" in pr and not isinstance(pr["enabled"], bool):
            errors.append(f"{p}.enabled: must be a boolean")


def _validate_manifest(data, errors):
    if "profiles" not in data:
        errors.append("profiles: required")
        return
    profiles = data["profiles"]
    if not isinstance(profiles, dict) or not profiles:
        errors.append("profiles: must be a non-empty object")
        return
    for name, prof in profiles.items():
        p = f"profiles.{name}"
        if not isinstance(prof, dict):
            errors.append(f"{p}: must be an object")
            continue
        if "modules" not in prof:
            errors.append(f"{p}.modules: required")
        else:
            mods = prof["modules"]
            if not isinstance(mods, list) or not mods:
                errors.append(f"{p}.modules: must be a non-empty list of strings")
            else:
                for i, m in enumerate(mods):
                    if not _nonempty_str(m):
                        errors.append(f"{p}.modules[{i}]: must be a non-empty string")
        if "extends" in prof:
            ext = prof["extends"]
            if not _is_str(ext) or ext not in profiles:
                errors.append(f"{p}.extends: unknown profile '{ext}'")


def _validate_dock(data, errors):
    if data.get("os") != "macos":
        errors.append("dock: 'os' is required and must be 'macos'")
    if "items" not in data:
        errors.append("dock.items: required")
        return
    items = data["items"]
    if not isinstance(items, list) or not items:
        errors.append("dock.items: must be a non-empty list of strings")
        return
    for i, item in enumerate(items):
        if not isinstance(item, str):
            errors.append(f"dock.items[{i}]: must be a string")


def _validate_action(i, act, errors):
    p = f"actions[{i}]"
    if not isinstance(act, dict):
        errors.append(f"{p}: must be an object")
        return

    atype = act.get("type")
    if "type" not in act:
        errors.append(f"{p}.type: required")
    elif not _is_str(atype):
        errors.append(f"{p}.type: must be a string")
    elif atype not in ACTION_TYPES:
        errors.append(f"{p}.type: unknown type '{atype}'")

    source = act.get("source")
    if "source" not in act:
        errors.append(f"{p}.source: required")
    elif not _is_str(source):
        errors.append(f"{p}.source: must be a string")
    elif not source:
        errors.append(f"{p}.source: must be a non-empty string")
    elif source != "*" and source.startswith("/"):
        errors.append(f"{p}.source: must be module-relative and must not start with '/'")

    if "destination" in act:
        dest = act["destination"]
        if not _is_str(dest):
            errors.append(f"{p}.destination: must be a string")
        elif not (dest.startswith("/") or dest.startswith("~")):
            errors.append(f"{p}.destination: must be absolute or start with '~'")
        elif source == "*" and not dest.endswith("/"):
            errors.append(f"{p}.destination: must end with '/' for wildcard source")
    elif atype in ("link", "copy"):
        errors.append(f"{p}.destination: required for '{atype}'")

    for flag in ("hidden", "elevated"):
        if flag in act and not isinstance(act[flag], bool):
            errors.append(f"{p}.{flag}: must be a boolean")


def run_validation(root):
    files = discover(root)
    for f in files:
        if not f["parse_error"]:
            f["errors"].extend(validate_config(f["data"]))

    # duplicate module schema check
    by_dir = {}
    for f in files:
        data = f["data"]
        if isinstance(data, dict) and data.get("schema") == "module":
            by_dir.setdefault(os.path.dirname(f["path"]), []).append(f)
    for d, group in by_dir.items():
        if len(group) > 1:
            name = d if d else "."
            for f in group:
                f["errors"].append(f"duplicate 'module' schema in '{name}'")

    docks = [f for f in files
              if isinstance(f["data"], dict) and f["data"].get("schema") == "dock"]
    if len(docks) > 1:
        for f in docks:
            f["errors"].append("multiple 'dock' schemas found \u2014 only one is allowed")

    manifests = [f for f in files
                 if isinstance(f["data"], dict) and f["data"].get("schema") == "manifest"]
    root_manifests = []
    for f in manifests:
        mod = module_name_of(f["path"])
        if mod is not None:
            f["errors"].append(
                f"manifest schema must be in the root directory, found in '{mod}'")
        else:
            root_manifests.append(f)
    if len(root_manifests) > 1:
        for f in root_manifests:
            f["errors"].append("multiple 'manifest' schemas found \u2014 only one is allowed")

    entries = []
    for f in files:
        entry = {"path": f["path"], "valid": not f["errors"]}
        if f["errors"]:
            entry["errors"] = list(f["errors"])
        entries.append(entry)
    payload = {"valid": all(e["valid"] for e in entries), "files": entries}
    return payload, files


# --------------------------------------------------------------------------
# Planning
# --------------------------------------------------------------------------

def resolve_dest(dest, home):
    if dest.startswith("~"):
        rest = dest[1:]
        if rest and not rest.startswith("/"):
            rest = "/" + rest
        return (home.rstrip("/") or "/") + rest if rest else home
    return dest


def apply_hidden(path):
    head, tail = os.path.split(path)
    if tail and not tail.startswith("."):
        tail = "." + tail
    return os.path.join(head, tail) if head else tail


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


def build_module(name, module_dir, data, home):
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
        dest = act.get("destination")

        if source == "*":
            pairs = []
            for fname in wildcard_files(module_dir):
                d = None
                if dest is not None:
                    d = dest + ("." + fname if hidden and not fname.startswith(".") else fname)
                pairs.append((os.path.join(module_dir, fname), d))
        else:
            src = os.path.normpath(os.path.join(module_dir, source))
            if not os.path.exists(src):
                raise PlanError(
                    "file_not_found",
                    f"module '{name}': missing source file '{source}'")
            d = dest
            if d is not None and len(d) > 1:
                d = d.rstrip("/") or "/"
            if d is not None and hidden:
                d = apply_hidden(d)
            pairs = [(src, d)]

        for src, d in pairs:
            if atype == "run":
                actions.append({"type": "run", "source": src, "elevated": elevated})
            else:
                actions.append({"type": atype, "source": src,
                                "destination": resolve_dest(d, home),
                                "elevated": elevated})
    return {"name": name, "actions": actions}


def pref_in_range(pr, os_version):
    if os_version is None:
        return True
    idx = OS_VERSIONS.index(os_version)
    lo = OS_VERSIONS.index(pr["min_version"]) if "min_version" in pr else 0
    hi = OS_VERSIONS.index(pr["max_version"]) if "max_version" in pr else len(OS_VERSIONS) - 1
    return lo <= idx <= hi


def pref_action(pr):
    a = {
        "type": "set_preference",
        "name": pr["name"],
        "domain": pr["domain"],
        "key": pr["key"],
        "value": pr["value"],
        "value_type": pr["value_type"],
        "apply_command": pr["apply_command"],
    }
    if "check_command" in pr:
        a["check_command"] = pr["check_command"]
        if "expected_state" in pr:
            a["expected_state"] = pr["expected_state"]
    return a


def find_conflicts(modules):
    by_dest = {}
    for mod in modules:
        for act in mod["actions"]:
            if act["type"] in ("link", "copy"):
                by_dest.setdefault(act["destination"], []).append(
                    {"module": mod["name"], "type": act["type"], "source": act["source"]})
    conflicts = []
    for dest in sorted(by_dest):
        srcs = by_dest[dest]
        if len(srcs) > 1:
            srcs.sort(key=lambda x: (x["module"], x["source"], x["type"]))
            conflicts.append({"destination": dest, "sources": srcs})
    return conflicts


def find_manifest(files):
    for f in files:
        if module_name_of(f["path"]) is None and f["data"].get("schema") == "manifest":
            return f["data"]
    return None


def discovered_modules(files):
    return {module_name_of(f["path"]) for f in files
            if module_name_of(f["path"]) is not None
            and f["data"].get("schema") != "manifest"}


def resolve_profile(profiles, name):
    """Return ordered, de-duplicated module list. Raises PlanError on cycles."""
    chain, seen = [], {}
    cur = name
    while cur is not None:
        if cur in seen:
            raise PlanError("circular_inheritance", chain[seen[cur]:] + [cur])
        seen[cur] = len(chain)
        chain.append(cur)
        cur = profiles[cur].get("extends")
    out = []
    for prof in reversed(chain):
        for m in profiles[prof]["modules"]:
            if m not in out:
                out.append(m)
    return out


def check_profile(profiles, name, known):
    resolved = resolve_profile(profiles, name)
    missing = sorted({m for m in resolved if m not in known})
    if missing:
        raise PlanError("invalid_profile", {"profile": name, "missing_modules": missing})
    return resolved


def list_profiles(root):
    payload, files = run_validation(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    manifest = find_manifest(files)
    if manifest is None:
        return {"profiles": []}
    profiles = manifest["profiles"]
    # resolve every profile first so inheritance cycles are reported before
    # missing modules; then report the alphabetically first invalid profile.
    for n in sorted(profiles):
        resolve_profile(profiles, n)
    known = discovered_modules(files)
    out = [{"name": n, "modules": sorted(check_profile(profiles, n, known))}
           for n in sorted(profiles)]
    return {"profiles": out}


class ConflictError(Exception):
    def __init__(self, conflicts):
        super().__init__("conflict")
        self.conflicts = conflicts


def make_plan(root, os_filter, module_filter, os_version=None, profile=None):
    payload, files = run_validation(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    if not files:
        raise PlanError("no_configs", "no valid rig config files discovered")
    if os_version is not None and os_version not in OS_VERSIONS:
        raise PlanError("unknown_os_version", f"unknown version '{os_version}'")

    home = os.environ.get("HOME") or os.path.expanduser("~")
    groups = {}
    for f in files:
        data = f["data"]
        name = module_name_of(f["path"])
        if name is None or data.get("schema") == "manifest":
            continue
        g = groups.setdefault(name, {"dir": os.path.dirname(f["abs"]),
                                     "module": None, "prefs": [], "dock": None,
                                     "envs": [], "deps": set()})
        schema = data.get("schema")
        g["deps"].update(data.get("depends_on") or [])
        if schema == "environments":
            g["envs"].append(data)
        if schema == "module":
            g["module"] = data
        elif schema == "preferences":
            g["prefs"].append(data)
        elif schema == "dock":
            g["dock"] = data

    def os_ok(name):
        data = groups[name]["module"]
        return not (data is not None and os_filter is not None and "os" in data
                    and data["os"].get("name") != os_filter)

    priority = None
    if profile is not None:
        manifest = find_manifest(files)
        if manifest is None:
            raise PlanError("no_manifest", "no manifest found but --profile was specified")
        profiles = manifest["profiles"]
        if profile not in profiles:
            raise PlanError("unknown_profile", f"unknown profile '{profile}'")
        # mirror list-profiles: resolve all profiles (cycles first), then
        # report the alphabetically first invalid profile in the manifest.
        known = set(groups)
        for n in sorted(profiles):
            resolve_profile(profiles, n)
        for n in sorted(profiles):
            check_profile(profiles, n, known)
        selected = resolve_profile(profiles, profile)
        if module_filter is not None:
            selected = [m for m in selected if m in module_filter]
        selected = [m for m in selected if os_ok(m)]
        i = 0
        while i < len(selected):
            for d in sorted(groups[selected[i]]["deps"]):
                if d in groups and d not in selected and os_ok(d):
                    selected.append(d)
            i += 1
        priority = {m: idx for idx, m in enumerate(selected)}
        module_filter = set(selected)

    modules = []
    for name in sorted(groups):
        g = groups[name]
        if module_filter is not None and name not in module_filter:
            continue
        data = g["module"]
        if not os_ok(name):
            continue
        dock = g["dock"]
        if dock is not None and os_filter is not None and os_filter != "macos":
            dock = None
        if data is None and not g["prefs"] and dock is None and not g["envs"]:
            continue
        mod = build_module(name, g["dir"], data or {}, home)
        for pdata in g["prefs"]:
            for pr in pdata.get("preferences") or []:
                if not pr.get("enabled", True):
                    continue
                if not pref_in_range(pr, os_version):
                    continue
                mod["actions"].append(pref_action(pr))
        if dock is not None:
            mod["actions"].append({"type": "configure_dock", "items": list(dock["items"])})
        for edata in g["envs"]:
            for env in edata["environments"]:
                mod["actions"].extend(env_actions(env))
        modules.append(mod)

    modules = order_modules(modules, {n: g["deps"] for n, g in groups.items()}, priority)

    conflicts = find_conflicts(modules)
    if conflicts:
        raise ConflictError(conflicts)
    return {"modules": modules}


# --------------------------------------------------------------------------
# Build
# --------------------------------------------------------------------------

def leaf_profiles(profiles):
    extended = {p.get("extends") for p in profiles.values()}
    return sorted(n for n in profiles if n not in extended)


def build(root, os_name, os_version, profile, output, release):
    import rig_build

    if os_name is None:
        raise PlanError("missing_flag", "--os is required for build")
    payload, files = run_validation(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    if profile is None:
        manifest = find_manifest(files)
        if manifest is None:
            targets = [("default", None)]
        else:
            targets = [(n, n) for n in leaf_profiles(manifest["profiles"])]
    else:
        targets = [(profile, profile)]

    # plan everything before emitting any artifact
    plans = [(label, make_plan(root, os_name, None, os_version, prof))
             for label, prof in targets]

    out_dir = output if output is not None else "rig-build"
    os.makedirs(out_dir, exist_ok=True)
    packages = []
    for label, plan in sorted(plans, key=lambda x: x[0]):
        name = f"{label}-{os_name}-package"
        pkg_dir = os.path.join(out_dir, name)
        rig_build.write_package(root, plan, pkg_dir)
        entry = {"profile": label, "os": os_name, "directory": pkg_dir,
                 "modules": [m["name"] for m in plan["modules"]]}
        if release:
            archive = pkg_dir + ".tar.gz"
            rig_build.write_archive(pkg_dir, archive)
            entry["archive"] = archive
        packages.append(entry)
    return {"packages": packages}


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
    pp.add_argument("--os", dest="os_name", default=None)
    pp.add_argument("--os-version", dest="os_version", default=None)
    pp.add_argument("--module", dest="modules", nargs="+", action="extend", default=None)
    pp.add_argument("--profile", dest="profile", default=None)
    pl = sub.add_parser("list-profiles")
    pl.add_argument("dir")
    pb = sub.add_parser("build")
    pb.add_argument("dir")
    pb.add_argument("--os", dest="os_name", default=None)
    pb.add_argument("--os-version", dest="os_version", default=None)
    pb.add_argument("--profile", dest="profile", default=None)
    pb.add_argument("--output", dest="output", default=None)
    pb.add_argument("--release", action="store_true")
    args = parser.parse_args(argv)

    root = os.path.abspath(args.dir)

    if args.command == "validate":
        payload, _ = run_validation(root)
        print(json.dumps(payload))
        return 0 if payload["valid"] else 1

    try:
        if args.command == "list-profiles":
            plan = list_profiles(root)
        elif args.command == "build":
            plan = build(root, args.os_name, args.os_version, args.profile,
                         args.output, args.release)
        else:
            plan = make_plan(root, args.os_name,
                             set(args.modules) if args.modules else None,
                             args.os_version, args.profile)
    except ConflictError as exc:
        print(json.dumps({"error": "conflict", "conflicts": exc.conflicts}), file=sys.stderr)
        return 1
    except PlanError as exc:
        if exc.error == "missing_dependency":
            print(json.dumps({"error": exc.error, **exc.details}), file=sys.stderr)
            return 1
        if exc.error == "invalid_profile":
            print(json.dumps({"error": exc.error, **exc.details}), file=sys.stderr)
            return 1
        if exc.error in ("circular_dependency", "circular_inheritance"):
            print(json.dumps({"error": exc.error, "cycle": exc.details}), file=sys.stderr)
            return 1
        print(json.dumps({"error": exc.error, "details": exc.details}), file=sys.stderr)
        return 1
    print(json.dumps(plan))
    return 0


if __name__ == "__main__":
    sys.exit(main())
