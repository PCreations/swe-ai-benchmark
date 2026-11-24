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
OS_VERSIONS = ("yosemite", "el_capitan", "sierra", "high_sierra", "mojave",
               "catalina", "big_sur", "monterey", "ventura", "sonoma")


# ---------------------------------------------------------------- discovery

def parse_file(path):
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    if path.endswith(".json"):
        return json.loads(text)
    return yaml.safe_load(text)


def discover(root):
    """Return list of dicts: {path, abs, data, parse_error}."""
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(filenames):
            if not name.endswith(CONFIG_EXTS):
                continue
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            try:
                data = parse_file(full)
            except Exception as exc:  # noqa: BLE001
                msg = " ".join(str(exc).split())
                found.append({"path": rel, "abs": full, "data": None,
                              "parse_error": f"parse error: {msg}"})
                continue
            if not isinstance(data, dict) or "version" not in data:
                continue
            found.append({"path": rel, "abs": full, "data": data, "parse_error": None})
    found.sort(key=lambda f: f["path"])
    return found


def module_name_of(rel_path):
    d = os.path.dirname(rel_path)
    return d  # '' for root-level files


# --------------------------------------------------------------- validation

def is_nonempty_str(v):
    return isinstance(v, str) and v != ""


def validate_string_list(errors, value, field):
    if not isinstance(value, list):
        errors.append(f"{field}: must be a list")
        return
    for i, item in enumerate(value):
        if not is_nonempty_str(item):
            errors.append(f"{field}[{i}]: must be a non-empty string")


def _choices(values):
    return ", ".join(f"'{v}'" for v in values)


def validate_module(data, errors):
    osv = data.get("os")
    if "os" in data:
        if not isinstance(osv, dict):
            errors.append("os: must be an object")
        else:
            if "name" not in osv:
                errors.append("os.name: required")
            elif not isinstance(osv["name"], str):
                errors.append("os.name: must be a string")
            elif osv["name"] not in OS_NAMES:
                errors.append(f"os.name: unsupported value '{osv['name']}' (must be one of {_choices(OS_NAMES)})")

            needs_pm = "packages" in osv or "applications" in osv
            if "package_manager" in osv:
                pm = osv["package_manager"]
                if not isinstance(pm, str):
                    errors.append("os.package_manager: must be a string")
                elif pm not in PACKAGE_MANAGERS:
                    errors.append(f"os.package_manager: unsupported value '{pm}' "
                                  f"(must be one of {_choices(PACKAGE_MANAGERS)})")
            elif needs_pm:
                errors.append("os.package_manager: required when packages or applications are present")

            if "packages" in osv:
                validate_string_list(errors, osv["packages"], "os.packages")
            if "applications" in osv:
                validate_string_list(errors, osv["applications"], "os.applications")

    if "actions" not in data:
        return
    actions = data["actions"]
    if not isinstance(actions, list):
        errors.append("actions: must be a list")
        return
    items = []
    for i, act in enumerate(actions):
        if not isinstance(act, dict):
            errors.append(f"actions[{i}]: must be an object")
        else:
            items.append((i, act))

    for i, act in items:
        p = f"actions[{i}]"
        atype = act.get("type")
        if "type" not in act:
            errors.append(f"{p}.type: required")
            atype = None
        elif not isinstance(atype, str):
            errors.append(f"{p}.type: must be a string")
            atype = None
        elif atype not in ACTION_TYPES:
            errors.append(f"{p}.type: unknown type '{atype}' (must be one of {_choices(ACTION_TYPES)})")
            atype = None

        src = act.get("source")
        if "source" not in act:
            errors.append(f"{p}.source: required")
        elif not isinstance(src, str):
            errors.append(f"{p}.source: must be a string")
        elif src == "":
            errors.append(f"{p}.source: must be a non-empty string")
        elif src != "*" and src.startswith("/"):
            errors.append(f"{p}.source: must be module-relative, got absolute path '{src}'")

        wildcard = src == "*"
        if "destination" not in act:
            if atype in ("link", "copy"):
                errors.append(f"{p}.destination: required for '{atype}' actions")
        elif atype != "run":
            dst = act["destination"]
            if not isinstance(dst, str):
                errors.append(f"{p}.destination: must be a string")
            elif not (dst.startswith("/") or dst.startswith("~")):
                errors.append(f"{p}.destination: must be absolute or start with '~', got '{dst}'")
            elif wildcard and not dst.endswith("/"):
                errors.append(f"{p}.destination: must end with '/' for wildcard source")

        for flag in ("hidden", "elevated"):
            if flag in act and not isinstance(act[flag], bool):
                errors.append(f"{p}.{flag}: must be a boolean")


def validate_preferences(data, errors):
    if "preferences" not in data:
        errors.append("preferences: required")
        return
    prefs = data["preferences"]
    if not isinstance(prefs, list):
        errors.append("preferences: must be a list")
        return
    for i, pref in enumerate(prefs):
        p = f"preferences[{i}]"
        if not isinstance(pref, dict):
            errors.append(f"{p}: must be an object")
            continue
        for field in ("name", "domain", "key", "apply_command"):
            if field not in pref:
                errors.append(f"{p}.{field}: required")
            elif not is_nonempty_str(pref[field]):
                errors.append(f"{p}.{field}: must be a non-empty string")
        if "value" not in pref:
            errors.append(f"{p}.value: required")
        if "value_type" not in pref:
            errors.append(f"{p}.value_type: required")
        elif pref["value_type"] not in VALUE_TYPES or not isinstance(pref["value_type"], str):
            errors.append(f"{p}.value_type: must be 'bool', 'int', 'string', or 'float', "
                          f"got '{pref['value_type']}'")
        for field in ("check_command", "expected_state"):
            if field in pref and not isinstance(pref[field], str):
                errors.append(f"{p}.{field}: must be a string")
        bounds_ok = True
        for field in ("min_version", "max_version"):
            if field in pref:
                v = pref[field]
                if not isinstance(v, str) or v not in OS_VERSIONS:
                    errors.append(f"{p}.{field}: unknown version '{v}'")
                    bounds_ok = False
        if bounds_ok and "min_version" in pref and "max_version" in pref:
            lo, hi = pref["min_version"], pref["max_version"]
            if OS_VERSIONS.index(lo) > OS_VERSIONS.index(hi):
                errors.append(f"{p}: min_version '{lo}' is later than max_version '{hi}'")
        if "enabled" in pref and not isinstance(pref["enabled"], bool):
            errors.append(f"{p}.enabled: must be a boolean")


def validate_dock(data, errors):
    if data.get("os") != "macos":
        errors.append("dock: 'os' is required and must be 'macos'")
    items = data.get("items")
    if "items" not in data:
        errors.append("dock.items: required")
    elif not isinstance(items, list) or not items:
        errors.append("dock.items: must be a non-empty list of strings")
    else:
        for i, item in enumerate(items):
            if not is_nonempty_str(item):
                errors.append(f"dock.items[{i}]: must be a non-empty string")


def validate_environments(data, errors):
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
        elif not is_nonempty_str(env["language"]):
            errors.append(f"{p}.language: must be a non-empty string")
        versions = []
        if "versions" not in env:
            errors.append(f"{p}.versions: required")
        elif not isinstance(env["versions"], list) or not env["versions"]:
            errors.append(f"{p}.versions: must be a non-empty list of strings")
        else:
            versions = env["versions"]
            for j, v in enumerate(versions):
                if not is_nonempty_str(v):
                    errors.append(f"{p}.versions[{j}]: must be a non-empty string")
        if "manager" not in env:
            errors.append(f"{p}.manager: required")
            continue
        mgr = env["manager"]
        if not isinstance(mgr, dict):
            errors.append(f"{p}.manager: must be an object")
            continue
        if "name" not in mgr:
            errors.append(f"{p}.manager.name: required")
        elif not is_nonempty_str(mgr["name"]):
            errors.append(f"{p}.manager.name: must be a non-empty string")
        if "plugins" not in mgr:
            continue
        plugins = mgr["plugins"]
        if not isinstance(plugins, list):
            errors.append(f"{p}.manager.plugins: must be a list")
            continue
        for j, plug in enumerate(plugins):
            pp = f"{p}.manager.plugins[{j}]"
            if not isinstance(plug, dict):
                errors.append(f"{pp}: must be an object")
                continue
            if "name" not in plug:
                errors.append(f"{pp}.name: required")
            elif not is_nonempty_str(plug["name"]):
                errors.append(f"{pp}.name: must be a non-empty string")
            if "virtual_environments" not in plug:
                continue
            venvs = plug["virtual_environments"]
            if not isinstance(venvs, list):
                errors.append(f"{pp}.virtual_environments: must be a list")
                continue
            for k, ve in enumerate(venvs):
                vp = f"{pp}.virtual_environments[{k}]"
                if not isinstance(ve, dict):
                    errors.append(f"{vp}: must be an object")
                    continue
                if "version" not in ve:
                    errors.append(f"{vp}.version: required")
                elif not is_nonempty_str(ve["version"]):
                    errors.append(f"{vp}.version: must be a non-empty string")
                elif ve["version"] not in versions:
                    errors.append(f"{vp}.version: '{ve['version']}' is not in the "
                                  "environment's versions list")
                if "name" not in ve:
                    errors.append(f"{vp}.name: required")
                elif not is_nonempty_str(ve["name"]):
                    errors.append(f"{vp}.name: must be a non-empty string")


def validate_manifest(data, errors):
    profiles = data.get("profiles")
    if "profiles" not in data:
        errors.append("profiles: required")
        return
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
        elif not isinstance(prof["modules"], list) or not prof["modules"]:
            errors.append(f"{p}.modules: must be a non-empty list of strings")
        else:
            for i, m in enumerate(prof["modules"]):
                if not is_nonempty_str(m):
                    errors.append(f"{p}.modules[{i}]: must be a non-empty string")
        if "extends" in prof:
            ext = prof["extends"]
            if not is_nonempty_str(ext):
                errors.append(f"{p}.extends: must be a non-empty string")
            elif ext not in profiles:
                errors.append(f"{p}.extends: unknown profile '{ext}'")


def validate_depends_on(data, errors):
    if "depends_on" not in data:
        return
    deps = data["depends_on"]
    if not isinstance(deps, list):
        errors.append("depends_on: must be a list of non-empty strings")
        return
    for i, d in enumerate(deps):
        if not is_nonempty_str(d):
            errors.append(f"depends_on[{i}]: must be a non-empty string")


def validate_file(entry):
    errors = []
    if entry["parse_error"]:
        return [entry["parse_error"]]
    data = entry["data"]
    ver = data.get("version")
    if not isinstance(ver, str):
        errors.append("version: must be a string")
    elif ver != "1":
        errors.append(f"unsupported version '{ver}'")

    if "schema" not in data:
        errors.append("schema: required")
    elif not isinstance(data["schema"], str):
        errors.append("schema: must be a string")
    elif data["schema"] not in SCHEMAS:
        errors.append(f"schema: unrecognized schema '{data['schema']}'")
    elif data["schema"] == "module":
        validate_module(data, errors)
    elif data["schema"] == "preferences":
        validate_preferences(data, errors)
    elif data["schema"] == "environments":
        validate_environments(data, errors)
    elif data["schema"] == "manifest":
        validate_manifest(data, errors)
    else:
        validate_dock(data, errors)
    validate_depends_on(data, errors)
    return errors


def run_validation(entries):
    results = {}
    for e in entries:
        results[e["path"]] = validate_file(e)

    by_dir = {}
    for e in entries:
        if e["data"] is not None and e["data"].get("schema") == "module":
            name = module_name_of(e["path"])
            if name:
                by_dir.setdefault(name, []).append(e["path"])
    for name, paths in by_dir.items():
        if len(paths) > 1:
            for path in paths:
                results[path].append(f"duplicate 'module' schema in '{name}'")

    docks = [e["path"] for e in entries
             if e["data"] is not None and e["data"].get("schema") == "dock"]
    if len(docks) > 1:
        for path in docks:
            results[path].append("multiple 'dock' schemas found — only one is allowed")

    manifests = []
    for e in entries:
        if e["data"] is not None and e["data"].get("schema") == "manifest":
            name = module_name_of(e["path"])
            if name:
                results[e["path"]].append(
                    f"manifest schema must be in the root directory, found in '{name}'")
            else:
                manifests.append(e["path"])
    if len(manifests) > 1:
        for path in manifests:
            results[path].append("multiple 'manifest' schemas found — only one is allowed")

    files = []
    for e in entries:
        errs = results[e["path"]]
        item = {"path": e["path"], "valid": not errs}
        if errs:
            item["errors"] = errs
        files.append(item)
    payload = {"valid": all(f["valid"] for f in files), "files": files}
    return payload


# ----------------------------------------------------------------- planning

class PlanError(Exception):
    def __init__(self, kind, details):
        super().__init__(details)
        self.kind = kind
        self.details = details


def resolve_dest(dst):
    if dst.startswith("~"):
        home = os.environ.get("HOME") or os.path.expanduser("~")
        return home + dst[1:]
    return dst


def apply_hidden(dst):
    head, sep, base = dst.rpartition("/")
    if base and not base.startswith("."):
        base = "." + base
    return head + sep + base


def wildcard_files(module_dir):
    out = []
    for name in sorted(os.listdir(module_dir)):
        if name.startswith(".") or name.endswith(CONFIG_EXTS):
            continue
        if os.path.isfile(os.path.join(module_dir, name)):
            out.append(name)
    return out


def file_action(atype, src, dst, elevated):
    act = {"type": atype, "source": src}
    if atype != "run":
        act["destination"] = dst
    act["elevated"] = elevated
    return act


def version_ok(pref, os_version):
    if os_version is None:
        return True
    idx = OS_VERSIONS.index(os_version)
    lo = OS_VERSIONS.index(pref.get("min_version", OS_VERSIONS[0]))
    hi = OS_VERSIONS.index(pref.get("max_version", OS_VERSIONS[-1]))
    return lo <= idx <= hi


def preference_action(pref):
    act = {"type": "set_preference"}
    for field in ("name", "domain", "key", "value", "value_type", "apply_command"):
        act[field] = pref[field]
    if "check_command" in pref:
        act["check_command"] = pref["check_command"]
        if "expected_state" in pref:
            act["expected_state"] = pref["expected_state"]
    return act


def plan_module(name, module_dir, data):
    actions = []
    osv = data.get("os") or {}
    pm = osv.get("package_manager")
    for pkg in sorted(osv.get("packages") or []):
        actions.append({"type": "install_package", "manager": pm, "package": pkg})
    for app in sorted(osv.get("applications") or []):
        actions.append({"type": "install_application", "manager": pm, "application": app})

    for act in data.get("actions") or []:
        atype = act["type"]
        src = act["source"]
        hidden = act.get("hidden", False)
        elevated = act.get("elevated", False)
        dst = act.get("destination") if atype != "run" else None
        if src == "*":
            for fname in wildcard_files(module_dir):
                d = None
                if dst is not None:
                    d = resolve_dest(dst) + fname
                    if hidden:
                        d = apply_hidden(d)
                actions.append(file_action(atype, os.path.join(module_dir, fname), d, elevated))
            continue
        src_abs = os.path.normpath(os.path.join(module_dir, src))
        if not os.path.exists(src_abs):
            raise PlanError("file_not_found",
                            f"module '{name}': missing source file '{src}'")
        d = None
        if dst is not None:
            d = resolve_dest(dst)
            if len(d) > 1:
                d = d.rstrip("/") or "/"
            if hidden:
                d = apply_hidden(d)
        actions.append(file_action(atype, src_abs, d, elevated))
    return {"name": name, "actions": actions}


def build_plan(root, os_filter, module_filter, os_version=None, profile=None):
    entries = discover(root)
    payload = run_validation(entries)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    if not entries:
        raise PlanError("no_configs", f"no rig config files found in '{root}'")

    modules = {}
    for e in entries:
        name = module_name_of(e["path"])
        if not name:
            continue
        slot = modules.setdefault(name, {"module": None, "prefs": [], "dock": None,
                                         "envs": [], "deps": set()})
        schema = e["data"].get("schema")
        slot["deps"].update(e["data"].get("depends_on") or [])
        if schema == "environments":
            slot["envs"].extend(e["data"].get("environments") or [])
        if schema == "module":
            slot["module"] = e["data"]
        elif schema == "preferences":
            slot["prefs"].extend(e["data"].get("preferences") or [])
        elif schema == "dock":
            slot["dock"] = e["data"]

    def plan_slot(name):
        slot = modules[name]
        data = slot["module"]
        include_dock = slot["dock"] is not None
        if os_filter is not None:
            if data is not None:
                osv = data.get("os")
                if isinstance(osv, dict) and osv.get("name") != os_filter:
                    return None
            if include_dock and os_filter != "macos":
                include_dock = False
                if data is None and not slot["prefs"] and not slot["envs"]:
                    return None
        module_dir = os.path.join(root, *name.split("/"))
        mod = plan_module(name, module_dir, data or {})
        for pref in slot["prefs"]:
            if pref.get("enabled", True) and version_ok(pref, os_version):
                mod["actions"].append(preference_action(pref))
        if include_dock:
            mod["actions"].append({"type": "configure_dock",
                                   "items": list(slot["dock"]["items"])})
        mod["actions"].extend(environment_actions(slot["envs"]))
        return mod

    rank = None
    if profile is not None:
        resolved = resolve_requested_profile(entries, modules, profile)
        seeds = [n for n in resolved if module_filter is None or n in module_filter]
        result = []
        seen = set()
        queue = list(seeds)
        while queue:
            name = queue.pop(0)
            if name in seen or name not in modules:
                continue
            seen.add(name)
            mod = plan_slot(name)
            if mod is None:
                continue
            result.append(mod)
            queue.extend(sorted(modules[name]["deps"]))
        rank = {m["name"]: i for i, m in enumerate(result)}
    else:
        result = []
        for name in sorted(modules):
            if module_filter is not None and name not in module_filter:
                continue
            mod = plan_slot(name)
            if mod is not None:
                result.append(mod)

    included = {m["name"]: m for m in result}
    deps = {n: sorted(modules[n]["deps"]) for n in included}
    for n in sorted(included):
        for d in deps[n]:
            if d not in included:
                raise DependencyError({"error": "missing_dependency", "module": n,
                                       "missing": d})
    cycle = find_cycle(deps)
    if cycle:
        raise DependencyError({"error": "circular_dependency", "cycle": cycle})
    result = [included[n] for n in topo_order(deps, rank)]

    check_conflicts(result)
    return {"modules": result}


class ProfileError(Exception):
    def __init__(self, payload):
        super().__init__(payload["error"])
        self.payload = payload


def find_manifest(entries):
    for e in entries:
        if (e["data"] is not None and e["data"].get("schema") == "manifest"
                and not module_name_of(e["path"])):
            return e["data"]
    return None


def resolve_all_profiles(manifest, module_names, check=None):
    """Resolve every profile; raise ProfileError on cycles or missing modules.

    ``check`` limits the missing-module check to the given profile names."""
    profiles = manifest["profiles"]
    for start in sorted(profiles):
        path = [start]
        cur = start
        while True:
            ext = profiles[cur].get("extends")
            if ext is None:
                break
            if ext in path:
                raise ProfileError({"error": "circular_inheritance",
                                    "cycle": path[path.index(ext):] + [ext]})
            path.append(ext)
            cur = ext
    resolved = {}

    def resolve(name):
        if name in resolved:
            return resolved[name]
        prof = profiles[name]
        out = list(resolve(prof["extends"])) if prof.get("extends") else []
        for m in prof["modules"]:
            if m not in out:
                out.append(m)
        resolved[name] = out
        return out

    for name in sorted(profiles):
        resolve(name)
    for name in sorted(profiles if check is None else check):
        missing = sorted({m for m in resolved[name] if m not in module_names})
        if missing:
            raise ProfileError({"error": "invalid_profile", "profile": name,
                                "missing_modules": missing})
    return resolved


def resolve_requested_profile(entries, modules, profile):
    manifest = find_manifest(entries)
    if manifest is None:
        raise PlanError("no_manifest", "no manifest found but --profile was specified")
    if profile not in manifest["profiles"]:
        raise PlanError("unknown_profile", f"unknown profile '{profile}'")
    return resolve_all_profiles(manifest, set(modules))[profile]


def discovered_module_names(entries):
    return {module_name_of(e["path"]) for e in entries
            if e["data"] is not None and module_name_of(e["path"])}


def list_profiles(root):
    entries = discover(root)
    payload = run_validation(entries)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    manifest = find_manifest(entries)
    if manifest is None:
        return {"profiles": []}
    resolved = resolve_all_profiles(manifest, discovered_module_names(entries))
    return {"profiles": [{"name": n, "modules": sorted(resolved[n])}
                         for n in sorted(resolved)]}


class DependencyError(Exception):
    def __init__(self, payload):
        super().__init__(payload["error"])
        self.payload = payload


def environment_actions(envs):
    actions = []
    for env in envs:
        lang = env["language"]
        mgr = env["manager"]["name"]
        plugins = env["manager"].get("plugins") or []
        for ver in env["versions"]:
            actions.append({"type": "install_runtime", "language": lang,
                            "version": ver, "manager": mgr})
        for plug in plugins:
            actions.append({"type": "install_plugin", "manager": mgr,
                            "plugin": plug["name"]})
        for plug in plugins:
            for ve in plug.get("virtual_environments") or []:
                actions.append({"type": "create_virtual_env", "language": lang,
                                "manager": mgr, "plugin": plug["name"],
                                "version": ve["version"], "name": ve["name"]})
    return actions


def find_cycle(deps):
    """Return a closed cycle [a, ..., a] if the graph has one, else None."""
    state = {}  # 1 = on stack, 2 = done
    for start in sorted(deps):
        if state.get(start):
            continue
        stack = [(start, iter(deps[start]))]
        path = [start]
        state[start] = 1
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                stack.pop()
                path.pop()
                state[node] = 2
                continue
            st = state.get(nxt)
            if st == 1:
                return path[path.index(nxt):] + [nxt]
            if st is None:
                state[nxt] = 1
                path.append(nxt)
                stack.append((nxt, iter(deps[nxt])))
    return None


def topo_order(deps, rank=None):
    import heapq
    if rank is not None:
        order = []
        remaining = {n: set(d) for n, d in deps.items()}
        while remaining:
            ready = sorted((n for n, ds in remaining.items() if not ds), key=rank.get)
            if not ready:
                break
            n = ready[0]
            order.append(n)
            del remaining[n]
            for ds in remaining.values():
                ds.discard(n)
        return order
    remaining = {n: set(d) for n, d in deps.items()}
    dependents = {n: [] for n in deps}
    for n, ds in deps.items():
        for d in ds:
            dependents[d].append(n)
    ready = [n for n, ds in remaining.items() if not ds]
    heapq.heapify(ready)
    order = []
    while ready:
        n = heapq.heappop(ready)
        order.append(n)
        for m in dependents[n]:
            remaining[m].discard(n)
            if not remaining[m]:
                heapq.heappush(ready, m)
    return order


class ConflictError(Exception):
    def __init__(self, conflicts):
        super().__init__("conflict")
        self.conflicts = conflicts


def check_conflicts(modules):
    by_dest = {}
    for mod in modules:
        for act in mod["actions"]:
            if act["type"] in ("link", "copy"):
                by_dest.setdefault(act["destination"], []).append(
                    {"module": mod["name"], "type": act["type"], "source": act["source"]})
    conflicts = []
    for dest in sorted(by_dest):
        sources = by_dest[dest]
        if len(sources) > 1:
            sources.sort(key=lambda s: (s["module"], s["source"], s["type"]))
            conflicts.append({"destination": dest, "sources": sources})
    if conflicts:
        raise ConflictError(conflicts)


# -------------------------------------------------------------------- build

def build_profiles(root):
    """Return the profile names to build when --profile is omitted."""
    entries = discover(root)
    payload = run_validation(entries)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    if not entries:
        raise PlanError("no_configs", f"no rig config files found in '{root}'")
    manifest = find_manifest(entries)
    if manifest is None:
        return None
    profiles = manifest["profiles"]
    extended = {p.get("extends") for p in profiles.values()}
    leaves = sorted(n for n in profiles if n not in extended)
    resolve_all_profiles(manifest, discovered_module_names(entries), check=leaves)
    return leaves


def run_build(root, args):
    import rig_build
    if args.profile is not None:
        selected = [args.profile]
    else:
        selected = build_profiles(root)
    plans = []
    if selected is None:
        plans.append(("default", build_plan(root, args.os_name, None, args.os_version)))
    else:
        for prof in selected:
            plans.append((prof, build_plan(root, args.os_name, None, args.os_version, prof)))
    output = args.output if args.output is not None else "build"
    os.makedirs(output, exist_ok=True)
    packages = [rig_build.emit_package(plan, root, prof, args.os_name, output, args.release)
                for prof, plan in sorted(plans, key=lambda x: x[0])]
    return {"packages": packages}


# ---------------------------------------------------------------------- CLI

def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig")
    sub = parser.add_subparsers(dest="command", required=True)
    pv = sub.add_parser("validate")
    pv.add_argument("dir")
    pp = sub.add_parser("plan")
    pp.add_argument("dir")
    pp.add_argument("--os", dest="os_name")
    pp.add_argument("--os-version", dest="os_version")
    pp.add_argument("--module", dest="modules", nargs="+", action="extend")
    pp.add_argument("--profile", dest="profile")
    pl = sub.add_parser("list-profiles")
    pl.add_argument("dir")
    pb = sub.add_parser("build")
    pb.add_argument("dir")
    pb.add_argument("--os", dest="os_name")
    pb.add_argument("--os-version", dest="os_version")
    pb.add_argument("--profile", dest="profile")
    pb.add_argument("--output", dest="output")
    pb.add_argument("--release", action="store_true")
    args = parser.parse_args(argv)

    root = os.path.abspath(args.dir)
    if args.command == "validate":
        payload = run_validation(discover(root))
        print(json.dumps(payload))
        return 0 if payload["valid"] else 1

    if args.command == "list-profiles":
        try:
            out = list_profiles(root)
        except ProfileError as exc:
            sys.stderr.write(json.dumps(exc.payload) + "\n")
            return 1
        except PlanError as exc:
            sys.stderr.write(json.dumps({"error": exc.kind, "details": exc.details}) + "\n")
            return 1
        print(json.dumps(out))
        return 0

    if args.command == "build" and not args.os_name:
        sys.stderr.write(json.dumps({"error": "missing_flag",
                                     "details": "--os is required for build"}) + "\n")
        return 1
    if args.os_version is not None and args.os_version not in OS_VERSIONS:
        sys.stderr.write(json.dumps({"error": "unknown_os_version",
                                     "details": f"unknown version '{args.os_version}'"}) + "\n")
        return 1
    try:
        if args.command == "build":
            plan = run_build(root, args)
        else:
            plan = build_plan(root, args.os_name, set(args.modules) if args.modules else None,
                              args.os_version, args.profile)
    except (DependencyError, ProfileError) as exc:
        sys.stderr.write(json.dumps(exc.payload) + "\n")
        return 1
    except ConflictError as exc:
        sys.stderr.write(json.dumps({"error": "conflict", "conflicts": exc.conflicts}) + "\n")
        return 1
    except PlanError as exc:
        sys.stderr.write(json.dumps({"error": exc.kind, "details": exc.details}) + "\n")
        return 1
    print(json.dumps(plan))
    return 0


if __name__ == "__main__":
    sys.exit(main())
