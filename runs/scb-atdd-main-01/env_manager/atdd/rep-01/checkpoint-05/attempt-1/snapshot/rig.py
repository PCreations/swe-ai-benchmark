"""rig: dry-run system provisioning planner."""

import argparse
import heapq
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
PREF_REQUIRED = ("name", "domain", "key", "value", "value_type",
                 "apply_command")
MULTI_DOCK = "multiple 'dock' schemas found — only one is allowed"
MULTI_MANIFEST = "multiple 'manifest' schemas found — only one is allowed"
MISSING = object()


# --------------------------------------------------------------------------
# Discovery
# --------------------------------------------------------------------------

class ConfigFile:
    def __init__(self, rel_path, abs_path):
        self.path = rel_path
        self.abs_path = abs_path
        self.data = None
        self.errors = []
        directory = os.path.dirname(rel_path)
        self.module_name = directory if directory else None

    @property
    def schema(self):
        if isinstance(self.data, dict):
            return self.data.get("schema")
        return None

    @property
    def is_module(self):
        return self.module_name is not None and self.schema == "module"


def _parse(abs_path):
    with open(abs_path, "r", encoding="utf-8") as fh:
        text = fh.read()
    if abs_path.endswith(".json"):
        return json.loads(text)
    return yaml.safe_load(text)


def discover(root):
    """Return list of ConfigFile (rig configs and parse failures), sorted."""
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(filenames):
            if not name.endswith(CONFIG_EXTS):
                continue
            abs_path = os.path.join(dirpath, name)
            if not os.path.isfile(abs_path):
                continue
            rel = os.path.relpath(abs_path, root).replace(os.sep, "/")
            cf = ConfigFile(rel, abs_path)
            try:
                data = _parse(abs_path)
            except Exception as exc:  # parse failure -> file-level error
                msg = " ".join(str(exc).split())
                cf.errors.append(f"parse error: {msg}")
                found.append(cf)
                continue
            if not isinstance(data, dict) or "version" not in data:
                continue
            cf.data = data
            found.append(cf)
    found.sort(key=lambda c: c.path)
    return found


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def _is_nonempty_str(v):
    return isinstance(v, str) and v != ""


def _validate_str_list(errors, osobj, key):
    if key not in osobj:
        return
    value = osobj[key]
    if not isinstance(value, list):
        errors.append(f"os.{key}: must be a list")
        return
    for i, item in enumerate(value):
        if not isinstance(item, str):
            errors.append(f"os.{key}[{i}]: must be a string")
        elif item == "":
            errors.append(f"os.{key}[{i}]: must be a non-empty string")


def validate_data(data):
    errors = []

    # 2. version
    version = data.get("version")
    if not isinstance(version, str):
        errors.append("version: must be a string")
    elif version != "1":
        errors.append(f"unsupported version '{version}'")

    # 3. schema
    if "schema" not in data:
        errors.append("schema: required")
        return errors
    schema = data["schema"]
    if not isinstance(schema, str):
        errors.append("schema: must be a string")
        return errors
    if schema not in SCHEMAS:
        errors.append(f"schema: unrecognized schema '{schema}'")
        return errors
    if schema == "manifest":
        errors.extend(_validate_manifest(data))
        return errors
    errors.extend(_validate_depends_on(data))
    if schema == "environments":
        errors.extend(_validate_environments(data))
        return errors
    if schema == "preferences":
        errors.extend(_validate_preferences(data))
        return errors
    if schema == "dock":
        errors.extend(_validate_dock(data))
        return errors

    # 4-8. os
    if "os" in data:
        osobj = data["os"]
        if not isinstance(osobj, dict):
            errors.append("os: must be an object")
        else:
            if "name" not in osobj:
                errors.append("os.name: required")
            elif not isinstance(osobj["name"], str):
                errors.append("os.name: must be a string")
            elif osobj["name"] not in OS_NAMES:
                errors.append(
                    f"os.name: unsupported value '{osobj['name']}' "
                    f"(expected one of: {', '.join(OS_NAMES)})"
                )

            if "package_manager" in osobj:
                pm = osobj["package_manager"]
                if not isinstance(pm, str):
                    errors.append("os.package_manager: must be a string")
                elif pm not in PACKAGE_MANAGERS:
                    errors.append(
                        f"os.package_manager: unsupported value '{pm}' "
                        f"(expected one of: {', '.join(PACKAGE_MANAGERS)})"
                    )
            elif "packages" in osobj or "applications" in osobj:
                errors.append(
                    "os.package_manager: required when packages or "
                    "applications are present"
                )

            _validate_str_list(errors, osobj, "packages")
            _validate_str_list(errors, osobj, "applications")

    # 9-13. actions
    if "actions" in data:
        actions = data["actions"]
        if not isinstance(actions, list):
            errors.append("actions: must be a list")
        else:
            for i, action in enumerate(actions):
                errors.extend(_validate_action(i, action))

    return errors


def _validate_manifest(data):
    profiles = data.get("profiles", MISSING)
    if profiles is MISSING:
        return ["profiles: required"]
    if not isinstance(profiles, dict):
        return ["profiles: must be an object"]
    if not profiles:
        return ["profiles: must be a non-empty object"]
    errors = []
    for name, prof in profiles.items():
        p = f"profiles.{name}"
        if not isinstance(prof, dict):
            errors.append(f"{p}: must be an object")
            continue
        mods = prof.get("modules", MISSING)
        if mods is MISSING:
            errors.append(f"{p}.modules: required")
        elif not isinstance(mods, list):
            errors.append(f"{p}.modules: must be a list")
        elif not mods:
            errors.append(f"{p}.modules: must be a non-empty list")
        else:
            for i, m in enumerate(mods):
                if not _is_nonempty_str(m):
                    errors.append(
                        f"{p}.modules[{i}]: must be a non-empty string")
        if "extends" in prof:
            ext = prof["extends"]
            if not _is_nonempty_str(ext):
                errors.append(f"{p}.extends: must be a non-empty string")
            elif ext not in profiles:
                errors.append(f"{p}.extends: unknown profile '{ext}'")
    return errors


def _validate_depends_on(data):
    if "depends_on" not in data:
        return []
    deps = data["depends_on"]
    if not isinstance(deps, list):
        return ["depends_on: must be a list"]
    errors = []
    for i, dep in enumerate(deps):
        if not _is_nonempty_str(dep):
            errors.append(f"depends_on[{i}]: must be a non-empty string")
    return errors


def _validate_environments(data):
    envs = data.get("environments", MISSING)
    if envs is MISSING:
        return ["environments: required"]
    if not isinstance(envs, list):
        return ["environments: must be a list"]
    if not envs:
        return ["environments: must be a non-empty list"]
    errors = []
    for i, env in enumerate(envs):
        p = f"environments[{i}]"
        if not isinstance(env, dict):
            errors.append(f"{p}: must be an object")
            continue
        for key in ("language", "versions", "manager"):
            if key not in env:
                errors.append(f"{p}.{key}: required")
        if "language" in env and not _is_nonempty_str(env["language"]):
            errors.append(f"{p}.language: must be a non-empty string")
        versions = []
        if "versions" in env:
            vs = env["versions"]
            if not isinstance(vs, list):
                errors.append(f"{p}.versions: must be a list")
            elif not vs:
                errors.append(f"{p}.versions: must be a non-empty list")
            else:
                for j, v in enumerate(vs):
                    if not _is_nonempty_str(v):
                        errors.append(
                            f"{p}.versions[{j}]: must be a non-empty string")
                    else:
                        versions.append(v)
        if "manager" not in env:
            continue
        manager = env["manager"]
        mp = f"{p}.manager"
        if not isinstance(manager, dict):
            errors.append(f"{mp}: must be an object")
            continue
        if "name" not in manager:
            errors.append(f"{mp}.name: required")
        elif not _is_nonempty_str(manager["name"]):
            errors.append(f"{mp}.name: must be a non-empty string")
        if "plugins" not in manager:
            continue
        plugins = manager["plugins"]
        if not isinstance(plugins, list):
            errors.append(f"{mp}.plugins: must be a list")
            continue
        for m, plugin in enumerate(plugins):
            pp = f"{mp}.plugins[{m}]"
            if not isinstance(plugin, dict):
                errors.append(f"{pp}: must be an object")
                continue
            if "name" not in plugin:
                errors.append(f"{pp}.name: required")
            elif not _is_nonempty_str(plugin["name"]):
                errors.append(f"{pp}.name: must be a non-empty string")
            if "virtual_environments" not in plugin:
                continue
            venvs = plugin["virtual_environments"]
            if not isinstance(venvs, list):
                errors.append(f"{pp}.virtual_environments: must be a list")
                continue
            for k, venv in enumerate(venvs):
                vp = f"{pp}.virtual_environments[{k}]"
                if not isinstance(venv, dict):
                    errors.append(f"{vp}: must be an object")
                    continue
                if "version" not in venv:
                    errors.append(f"{vp}.version: required")
                elif not _is_nonempty_str(venv["version"]):
                    errors.append(f"{vp}.version: must be a non-empty string")
                elif venv["version"] not in versions:
                    errors.append(
                        f"{vp}.version: '{venv['version']}' is not in the "
                        "environment's versions list")
                if "name" not in venv:
                    errors.append(f"{vp}.name: required")
                elif not _is_nonempty_str(venv["name"]):
                    errors.append(f"{vp}.name: must be a non-empty string")
    return errors


def _validate_preferences(data):
    errors = []
    prefs = data.get("preferences", MISSING)
    if prefs is MISSING:
        return ["preferences: required"]
    if not isinstance(prefs, list):
        return ["preferences: must be a list"]
    for i, entry in enumerate(prefs):
        p = f"preferences[{i}]"
        if not isinstance(entry, dict):
            errors.append(f"{p}: must be an object")
            continue
        for key in PREF_REQUIRED:
            if key not in entry:
                errors.append(f"{p}.{key}: required")
        for key in ("name", "domain", "key", "apply_command"):
            if key in entry and not _is_nonempty_str(entry[key]):
                errors.append(f"{p}.{key}: must be a non-empty string")
        for key in ("check_command", "expected_state"):
            if key in entry and not isinstance(entry[key], str):
                errors.append(f"{p}.{key}: must be a string")
        if "value_type" in entry:
            vt = entry["value_type"]
            if not isinstance(vt, str) or vt not in VALUE_TYPES:
                errors.append(
                    f"{p}.value_type: must be 'bool', 'int', 'string', or "
                    f"'float', got '{vt}'"
                )
        versions_ok = True
        for key in ("min_version", "max_version"):
            if key in entry:
                v = entry[key]
                if not isinstance(v, str) or v not in OS_VERSIONS:
                    errors.append(f"{p}.{key}: unknown version '{v}'")
                    versions_ok = False
        if versions_ok and "min_version" in entry and "max_version" in entry:
            lo, hi = entry["min_version"], entry["max_version"]
            if OS_VERSIONS.index(lo) > OS_VERSIONS.index(hi):
                errors.append(
                    f"{p}: min_version '{lo}' is later than max_version '{hi}'"
                )
        if "enabled" in entry and not isinstance(entry["enabled"], bool):
            errors.append(f"{p}.enabled: must be a boolean")
    return errors


def _validate_dock(data):
    errors = []
    if data.get("os") != "macos":
        errors.append("dock: 'os' is required and must be 'macos'")
    items = data.get("items", MISSING)
    if items is MISSING:
        errors.append("dock.items: required")
    elif not isinstance(items, list):
        errors.append("dock.items: must be a list")
    elif not items:
        errors.append("dock.items: must be a non-empty list")
    else:
        for i, item in enumerate(items):
            if not isinstance(item, str):
                errors.append(f"dock.items[{i}]: must be a string")
            elif item == "":
                errors.append(f"dock.items[{i}]: must be a non-empty string")
    return errors


def _validate_action(i, action):
    p = f"actions[{i}]"
    if not isinstance(action, dict):
        return [f"{p}: must be an object"]
    errors = []

    atype = action.get("type", MISSING)
    if atype is MISSING:
        errors.append(f"{p}.type: required")
        atype = None
    elif not isinstance(atype, str):
        errors.append(f"{p}.type: must be a string")
        atype = None
    elif atype not in ACTION_TYPES:
        errors.append(
            f"{p}.type: unknown type '{atype}' "
            f"(expected one of: {', '.join(ACTION_TYPES)})"
        )
        atype = None

    source = action.get("source", MISSING)
    wildcard = False
    if source is MISSING:
        errors.append(f"{p}.source: required")
    elif not isinstance(source, str):
        errors.append(f"{p}.source: must be a string")
    elif source == "":
        errors.append(f"{p}.source: must be a non-empty string")
    elif source == "*":
        wildcard = True
    elif source.startswith("/"):
        errors.append(f"{p}.source: must be relative to the module directory")

    dest = action.get("destination", MISSING)
    if dest is MISSING:
        if atype in ("link", "copy"):
            errors.append(f"{p}.destination: required for '{atype}' actions")
    elif not isinstance(dest, str):
        errors.append(f"{p}.destination: must be a string")
    elif not (dest.startswith("/") or dest.startswith("~")):
        errors.append(f"{p}.destination: must start with '/' or '~'")
    elif wildcard and not dest.endswith("/"):
        errors.append(
            f"{p}.destination: must end with '/' for wildcard source"
        )

    for key in ("hidden", "elevated"):
        if key in action and not isinstance(action[key], bool):
            errors.append(f"{p}.{key}: must be a boolean")

    return errors


def validate_tree(root):
    configs = discover(root)
    for cf in configs:
        if cf.data is not None:
            cf.errors.extend(validate_data(cf.data))

    # 14. duplicate module schema
    seen = {}
    for cf in configs:
        if cf.is_module:
            if cf.module_name in seen:
                cf.errors.append(
                    f"duplicate 'module' schema in '{cf.module_name}'"
                )
            else:
                seen[cf.module_name] = cf

    manifests = [cf for cf in configs if cf.schema == "manifest"]
    for cf in manifests:
        if cf.module_name is not None:
            cf.errors.append("manifest schema must be in the root directory, "
                             f"found in '{cf.module_name}'")
    root_manifests = [cf for cf in manifests if cf.module_name is None]
    if len(root_manifests) > 1:
        for cf in root_manifests:
            cf.errors.append(MULTI_MANIFEST)

    docks = [cf for cf in configs if cf.schema == "dock"]
    if len(docks) > 1:
        for cf in docks:
            cf.errors.append(MULTI_DOCK)

    files = []
    for cf in configs:
        entry = {"path": cf.path, "valid": not cf.errors}
        if cf.errors:
            entry["errors"] = list(cf.errors)
        files.append(entry)
    payload = {"valid": all(f["valid"] for f in files), "files": files}
    return payload, configs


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
        home = os.environ.get("HOME", os.path.expanduser("~"))
        return home + path[1:]
    return path


def _apply_hidden(dest):
    head, tail = os.path.split(dest)
    if tail and not tail.startswith("."):
        return os.path.join(head, "." + tail)
    return dest


def _file_action(atype, source, dest, elevated):
    out = {"type": atype, "source": source}
    if atype != "run":
        out["destination"] = dest
    out["elevated"] = elevated
    return out


def _wildcard_matches(module_dir):
    names = []
    for name in sorted(os.listdir(module_dir)):
        if name.startswith("."):
            continue
        if name.endswith(CONFIG_EXTS):
            continue
        if not os.path.isfile(os.path.join(module_dir, name)):
            continue
        names.append(name)
    return names


def plan_module(name, module_dir, data):
    actions = []
    osobj = data.get("os") or {}
    pm = osobj.get("package_manager")
    for pkg in sorted(osobj.get("packages") or []):
        actions.append({"type": "install_package", "manager": pm, "package": pkg})
    for app in sorted(osobj.get("applications") or []):
        actions.append(
            {"type": "install_application", "manager": pm, "application": app}
        )

    for action in data.get("actions") or []:
        atype = action["type"]
        source = action["source"]
        hidden = action.get("hidden", False)
        elevated = action.get("elevated", False)
        dest = action.get("destination") if atype != "run" else None
        if dest is not None:
            dest = _expand_home(dest)

        if source == "*":
            for fname in _wildcard_matches(module_dir):
                d = None
                if dest is not None:
                    d = dest + fname
                    if hidden:
                        d = _apply_hidden(d)
                actions.append(_file_action(
                    atype, os.path.join(module_dir, fname), d, elevated))
            continue

        src = os.path.normpath(os.path.join(module_dir, source))
        if not os.path.exists(src):
            raise PlanError(
                "file_not_found",
                f"module '{name}': missing source file '{source}'",
            )
        if dest is not None and hidden:
            dest = _apply_hidden(dest)
        actions.append(_file_action(atype, src, dest, elevated))

    return {"name": name, "actions": actions}


def _pref_in_range(entry, os_version):
    if os_version is None:
        return True
    idx = OS_VERSIONS.index(os_version)
    lo = OS_VERSIONS.index(entry.get("min_version", OS_VERSIONS[0]))
    hi = OS_VERSIONS.index(entry.get("max_version", OS_VERSIONS[-1]))
    return lo <= idx <= hi


def _pref_action(entry):
    out = {"type": "set_preference"}
    for key in ("name", "domain", "key", "value", "value_type",
                "apply_command"):
        out[key] = entry[key]
    if "check_command" in entry:
        out["check_command"] = entry["check_command"]
        if "expected_state" in entry:
            out["expected_state"] = entry["expected_state"]
    return out


def _find_conflicts(modules):
    by_dest = {}
    for mod in modules:
        for action in mod["actions"]:
            if action["type"] not in ("link", "copy"):
                continue
            by_dest.setdefault(action["destination"], []).append({
                "module": mod["name"],
                "type": action["type"],
                "source": action["source"],
            })
    conflicts = []
    for dest in sorted(by_dest):
        sources = by_dest[dest]
        if len(sources) < 2:
            continue
        sources.sort(key=lambda s: (s["module"], s["source"], s["type"]))
        conflicts.append({"destination": dest, "sources": sources})
    return conflicts


def _environment_actions(env):
    language = env["language"]
    manager = env["manager"]
    mname = manager["name"]
    plugins = manager.get("plugins") or []
    actions = [{"type": "install_runtime", "language": language,
                "version": v, "manager": mname} for v in env["versions"]]
    for plugin in plugins:
        actions.append({"type": "install_plugin", "manager": mname,
                        "plugin": plugin["name"]})
    for plugin in plugins:
        for venv in plugin.get("virtual_environments") or []:
            actions.append({
                "type": "create_virtual_env", "language": language,
                "manager": mname, "plugin": plugin["name"],
                "version": venv["version"], "name": venv["name"]})
    return actions


class DependencyError(Exception):
    def __init__(self, payload):
        super().__init__(payload["error"])
        self.payload = payload


def _order_modules(mods, deps, priority=None):
    """Topologically order module names.

    Ties are broken by ``priority`` (name -> rank) when given, otherwise
    alphabetically.
    """
    def key(n):
        return (priority[n], n) if priority is not None else n
    included = set(mods)
    for name in sorted(mods):
        for dep in sorted(deps.get(name, ())):
            if dep not in included:
                raise DependencyError({"error": "missing_dependency",
                                       "module": name, "missing": dep})
    remaining = {n: set(deps.get(n, ())) for n in mods}
    dependents = {n: [] for n in mods}
    for n, ds in remaining.items():
        for d in ds:
            dependents[d].append(n)
    heap = [(key(n), n) for n, ds in remaining.items() if not ds]
    heapq.heapify(heap)
    order = []
    while heap:
        _, n = heapq.heappop(heap)
        order.append(n)
        for m in dependents[n]:
            remaining[m].discard(n)
            if not remaining[m]:
                heapq.heappush(heap, (key(m), m))
    if len(order) < len(mods):
        done = set(order)
        left = {n for n in mods if n not in done}
        node = min(left)
        path, seen = [], {}
        while node not in seen:
            seen[node] = len(path)
            path.append(node)
            node = min(d for d in remaining[node] if d in left)
        cycle = path[seen[node]:] + [node]
        raise DependencyError({"error": "circular_dependency",
                               "cycle": cycle})
    return order


class ModuleDir:
    def __init__(self, name):
        self.name = name
        self.module = None
        self.preferences = []
        self.dock = None
        self.environments = []
        self.depends_on = set()


class ProfileError(Exception):
    def __init__(self, payload):
        super().__init__(payload["error"])
        self.payload = payload


def _find_manifest(configs):
    for cf in configs:
        if cf.module_name is None and cf.schema == "manifest":
            return cf.data
    return None


def _resolve_profile(profiles, name, cache):
    """Return the resolved, de-duplicated module list for profile ``name``."""
    if name in cache:
        return cache[name]
    chain, seen = [], {}
    node = name
    while node is not None and node not in cache:
        if node in seen:
            cycle = chain[seen[node]:] + [node]
            raise ProfileError({"error": "circular_inheritance",
                                "cycle": cycle})
        seen[node] = len(chain)
        chain.append(node)
        node = profiles[node].get("extends")
    base = list(cache[node]) if node is not None else []
    for prof_name in reversed(chain):
        result = list(base)
        present = set(result)
        for m in profiles[prof_name]["modules"]:
            if m not in present:
                present.add(m)
                result.append(m)
        cache[prof_name] = result
        base = result
    return cache[name]


def _check_profile(name, resolved, known):
    missing = sorted({m for m in resolved if m not in known})
    if missing:
        raise ProfileError({"error": "invalid_profile", "profile": name,
                            "missing_modules": missing})


def _collect_dirs(configs):
    dirs = {}
    for cf in configs:
        if (cf.module_name is None or cf.schema not in SCHEMAS
                or cf.schema == "manifest"):
            continue
        md = dirs.setdefault(cf.module_name, ModuleDir(cf.module_name))
        md.depends_on.update(cf.data.get("depends_on") or [])
        if cf.schema == "module":
            md.module = cf.data
        elif cf.schema == "preferences":
            md.preferences.extend(cf.data.get("preferences") or [])
        elif cf.schema == "dock":
            md.dock = cf.data
        elif cf.schema == "environments":
            md.environments.extend(cf.data.get("environments") or [])
    return dirs


def _load_tree(root):
    payload, configs = validate_tree(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    return configs, _collect_dirs(configs)


def list_profiles(root):
    configs, dirs = _load_tree(root)
    manifest = _find_manifest(configs)
    if manifest is None:
        return {"profiles": []}
    profiles = manifest["profiles"]
    cache = {}
    for name in sorted(profiles):
        _resolve_profile(profiles, name, cache)
    for name in sorted(profiles):
        _check_profile(name, cache[name], dirs)
    return {"profiles": [{"name": n, "modules": sorted(cache[n])}
                         for n in sorted(profiles)]}


def _profile_selection(configs, dirs, profile, module_filter):
    """Return the ordered list of modules selected by ``profile``."""
    manifest = _find_manifest(configs)
    if manifest is None:
        raise PlanError("no_manifest",
                        "no manifest found but --profile was specified")
    profiles = manifest["profiles"]
    if profile not in profiles:
        raise PlanError("unknown_profile", f"unknown profile '{profile}'")
    resolved = _resolve_profile(profiles, profile, {})
    _check_profile(profile, resolved, dirs)
    selected = [m for m in resolved
                if module_filter is None or m in module_filter]
    # Auto-include dependencies (transitively), appended after the profile's
    # own modules; missing ones are reported later by ordering.
    present = set(selected)
    i = 0
    while i < len(selected):
        md = dirs.get(selected[i])
        for dep in sorted(md.depends_on) if md else ():
            if dep not in present and dep in dirs:
                present.add(dep)
                selected.append(dep)
        i += 1
    return selected


def build_plan(root, os_filter=None, module_filter=None, os_version=None,
               profile=None):
    if os_version is not None and os_version not in OS_VERSIONS:
        raise PlanError("unknown_os_version",
                        f"unknown version '{os_version}'")
    configs, dirs = _load_tree(root)
    if not configs:
        raise PlanError("no_configs", f"no rig config files found in '{root}'")

    abs_root = os.path.abspath(root)
    priority = None
    if profile is not None:
        candidates = _profile_selection(configs, dirs, profile, module_filter)
        priority = {n: i for i, n in enumerate(candidates)}
    else:
        candidates = [n for n in sorted(dirs)
                      if module_filter is None or n in module_filter]

    out = []
    for name in candidates:
        md = dirs[name]
        include_dock = md.dock is not None
        if os_filter is not None:
            osobj = md.module.get("os") if md.module else None
            if isinstance(osobj, dict) and osobj.get("name") != os_filter:
                continue
            if include_dock and os_filter != "macos":
                include_dock = False
                if (md.module is None and not md.preferences
                        and not md.environments):
                    continue
        module_dir = os.path.join(abs_root, *name.split("/"))
        mod = plan_module(name, module_dir, md.module or {})
        for entry in md.preferences:
            if entry.get("enabled", True) is False:
                continue
            if not _pref_in_range(entry, os_version):
                continue
            mod["actions"].append(_pref_action(entry))
        if include_dock:
            mod["actions"].append(
                {"type": "configure_dock", "items": list(md.dock["items"])})
        for env in md.environments:
            mod["actions"].extend(_environment_actions(env))
        out.append(mod)

    by_name = {m["name"]: m for m in out}
    order = _order_modules(list(by_name), {n: dirs[n].depends_on
                                           for n in by_name}, priority)
    out = [by_name[n] for n in order]

    conflicts = _find_conflicts(out)
    if conflicts:
        raise ConflictError(conflicts)
    return {"modules": out}


class ConflictError(Exception):
    def __init__(self, conflicts):
        super().__init__("conflict")
        self.conflicts = conflicts


# --------------------------------------------------------------------------
# Build (standalone installer packages)
# --------------------------------------------------------------------------

INSTALLER_NAME = "install.sh"


def _build_profiles(root, profile):
    """Return the list of profile names to build (None means 'default').

    Performs profile selection and validation before any planning.
    """
    configs, dirs = _load_tree(root)
    manifest = _find_manifest(configs)
    if profile is not None:
        if manifest is None:
            raise PlanError("no_manifest",
                            "no manifest found but --profile was specified")
        profiles = manifest["profiles"]
        if profile not in profiles:
            raise PlanError("unknown_profile", f"unknown profile '{profile}'")
        resolved = _resolve_profile(profiles, profile, {})
        _check_profile(profile, resolved, dirs)
        return [profile]
    if manifest is None:
        return [None]
    profiles = manifest["profiles"]
    cache = {}
    for name in sorted(profiles):
        _resolve_profile(profiles, name, cache)
    extended = {p.get("extends") for p in profiles.values()}
    leaves = sorted(n for n in profiles if n not in extended)
    for name in leaves:
        _check_profile(name, cache[name], dirs)
    return leaves


def _safe_name(text):
    out = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in text)
    return out.strip(".") or "_"


def _q(text):
    """Quote a string for bash."""
    return "'" + str(text).replace("'", "'\"'\"'") + "'"


def _packaged_rel(abs_root, module_name, source):
    rel = os.path.relpath(source, abs_root).replace(os.sep, "/")
    if rel.startswith("../") or rel == "..":
        rel = module_name + "/" + os.path.basename(source)
    return rel


def _dry_line(action, rel):
    t = action["type"]
    if t == "install_package":
        return f"install_package {action['manager']} {action['package']}"
    if t == "install_application":
        return (f"install_application {action['manager']} "
                f"{action['application']}")
    if t in ("link", "copy"):
        return f"{t} {rel} {action['destination']}"
    if t == "run":
        return f"run {rel}"
    if t == "set_preference":
        return f"set_preference {action['name']}"
    if t == "configure_dock":
        return f"configure_dock {len(action['items'])} items"
    if t == "install_runtime":
        return (f"install_runtime {action['manager']} {action['language']} "
                f"{action['version']}")
    if t == "install_plugin":
        return f"install_plugin {action['manager']} {action['plugin']}"
    if t == "create_virtual_env":
        return (f"create_virtual_env {action['manager']} {action['plugin']} "
                f"{action['name']}")
    raise ValueError(t)


def _pkg_cmds(os_name, manager, name, app):
    if manager == "brew":
        return [f"brew install {'--cask ' if app else ''}{_q(name)}"]
    if manager == "apt":
        return ["rig_sudo apt-get update -y >/dev/null 2>&1 || true",
                f"rig_sudo apt-get install -y {_q(name)}"]
    if manager == "yum":
        return [f"rig_sudo yum install -y {_q(name)}"]
    return [f"{_q(manager)} install {_q(name)}"]


def _dock_cmds(items):
    cmds = ["if command -v dockutil >/dev/null 2>&1; then",
            "  dockutil --remove all --no-restart"]
    for item in items:
        cmds.append(f"  dockutil --add {_q(item)} --no-restart")
    cmds += ["else",
             "  defaults write com.apple.dock persistent-apps -array"]
    for item in items:
        tile = ("<dict><key>tile-data</key><dict><key>file-data</key><dict>"
                f"<key>_CFURLString</key><string>{item}</string>"
                "<key>_CFURLStringType</key><integer>0</integer>"
                "</dict></dict></dict>")
        cmds.append("  defaults write com.apple.dock persistent-apps "
                    f"-array-add {_q(tile)}")
    cmds += ["fi", "killall Dock >/dev/null 2>&1 || true"]
    return cmds


def _env_cmds(action):
    t = action["type"]
    mgr = action["manager"]
    if t == "install_runtime":
        lang, ver = action["language"], action["version"]
        if mgr == "pyenv":
            return [f"pyenv install -s {_q(ver)}"]
        if mgr in ("rbenv", "nodenv"):
            return [f"{mgr} install -s {_q(ver)}"]
        if mgr == "asdf":
            return [f"asdf plugin add {_q(lang)} >/dev/null 2>&1 || true",
                    f"asdf install {_q(lang)} {_q(ver)}"]
        if mgr == "nvm":
            return [f"nvm install {_q(ver)}"]
        return [f"{_q(mgr)} install {_q(lang)} {_q(ver)}"]
    if t == "install_plugin":
        plugin = action["plugin"]
        if mgr in ("pyenv", "rbenv", "nodenv"):
            owner = {"pyenv": "pyenv", "rbenv": "rbenv",
                     "nodenv": "nodenv"}[mgr]
            return [
                f'plugin_dir="$({mgr} root)/plugins/"{_q(plugin)}',
                'if [ ! -d "$plugin_dir" ]; then',
                f"  git clone https://github.com/{owner}/{plugin}.git "
                '"$plugin_dir"',
                "fi"]
        if mgr == "asdf":
            return [f"asdf plugin add {_q(plugin)} || true"]
        return [f"{_q(mgr)} plugin add {_q(plugin)}"]
    if t == "create_virtual_env":
        plugin, ver, name = action["plugin"], action["version"], action["name"]
        if mgr == "pyenv":
            return [
                f'if [ ! -d "$(pyenv root)/versions/"{_q(name)} ]; then',
                f"  pyenv virtualenv {_q(ver)} {_q(name)}",
                "fi"]
        if mgr == "asdf":
            return [f"asdf {_q(plugin)} create {_q(ver)} {_q(name)}"]
        return [f"{_q(mgr)} {_q(plugin)} create {_q(ver)} {_q(name)}"]
    raise ValueError(t)


def _exec_cmds(os_name, action, rel):
    t = action["type"]
    elev = "rig_sudo " if action.get("elevated") else ""
    if t in ("install_package", "install_application"):
        name = action["package"] if t == "install_package" \
            else action["application"]
        return _pkg_cmds(os_name, action["manager"], name,
                         t == "install_application")
    if t == "link":
        dest = _q(action["destination"])
        return [f'{elev}mkdir -p "$(dirname {dest})"',
                f'{elev}rm -rf {dest}',
                f'{elev}ln -s "$SCRIPT_DIR/"{_q(rel)} {dest}']
    if t == "copy":
        dest = _q(action["destination"])
        return [f'{elev}mkdir -p "$(dirname {dest})"',
                f'{elev}rm -rf {dest}',
                f'{elev}cp "$SCRIPT_DIR/"{_q(rel)} {dest}']
    if t == "run":
        return [f'rig_run_script {_q(rel)} {"1" if elev else "0"}']
    if t == "set_preference":
        apply_cmd = _q(action["apply_command"])
        if "check_command" in action and "expected_state" in action:
            return [
                f"current=\"$(bash -c {_q(action['check_command'])} "
                "2>/dev/null || true)\"",
                f"if [ \"$current\" != {_q(action['expected_state'])} ]; then",
                f"  bash -c {apply_cmd}",
                "fi"]
        return [f"bash -c {apply_cmd}"]
    if t == "configure_dock":
        return _dock_cmds(action["items"])
    return _env_cmds(action)


INSTALLER_HEADER = """\
#!/usr/bin/env bash
# Generated by rig. Standalone installer for profile {profile} ({os}).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${{BASH_SOURCE[0]}}")" && pwd -P)"
cd "$SCRIPT_DIR"

DRY_RUN=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    -h|--help) echo "usage: $0 [--dry-run]"; exit 0 ;;
    *) echo "unknown argument: $arg" >&2; exit 2 ;;
  esac
done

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
  local path="$SCRIPT_DIR/$1"
  if [ "$2" = "1" ]; then
    if [ -x "$path" ]; then rig_sudo "$path"; else rig_sudo bash "$path"; fi
  else
    if [ -x "$path" ]; then "$path"; else bash "$path"; fi
  fi
}}
"""


def _render_installer(profile, os_name, items):
    out = [INSTALLER_HEADER.format(profile=profile, os=os_name)]
    out.append('if [ "$DRY_RUN" -eq 1 ]; then')
    for line, _ in items:
        out.append(f"  printf '%s\\n' {_q('[rig] ' + line)}")
    out.append("  exit 0")
    out.append("fi")
    out.append("")
    for line, cmds in items:
        out.append(f"echo {_q('[rig] ' + line)}")
        out.extend(cmds)
        out.append("")
    out.append("exit 0")
    return "\n".join(out) + "\n"


def _prepare_package(root, os_name, plan):
    abs_root = os.path.abspath(root)
    files = {}  # rel -> abs source
    items = []
    for mod in plan["modules"]:
        for action in mod["actions"]:
            rel = None
            if action["type"] in ("link", "copy", "run"):
                rel = _packaged_rel(abs_root, mod["name"], action["source"])
                files.setdefault(rel, action["source"])
            items.append((_dry_line(action, rel),
                          _exec_cmds(os_name, action, rel)))
    return files, items


def _write_package(pkg_dir, profile, os_name, files, items):
    import shutil
    parent = os.path.dirname(pkg_dir)
    os.makedirs(parent, exist_ok=True)
    tmp = pkg_dir + ".tmp-build"
    if os.path.lexists(tmp):
        shutil.rmtree(tmp)
    os.makedirs(tmp)
    for rel in sorted(files):
        dst = os.path.join(tmp, *rel.split("/"))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(files[rel], dst)
    inst = os.path.join(tmp, INSTALLER_NAME)
    with open(inst, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(_render_installer(profile, os_name, items))
    os.chmod(inst, 0o755)
    if os.path.isdir(pkg_dir) and not os.path.islink(pkg_dir):
        shutil.rmtree(pkg_dir)
    elif os.path.lexists(pkg_dir):
        os.remove(pkg_dir)
    os.rename(tmp, pkg_dir)


def _write_archive(pkg_dir, archive):
    import tarfile
    tmp = archive + ".tmp"
    with tarfile.open(tmp, "w:gz") as tf:
        tf.add(pkg_dir, arcname=os.path.basename(pkg_dir))
    os.replace(tmp, archive)


def build_packages(root, os_name, os_version, profile, output, release):
    names = _build_profiles(root, profile)
    plans = []
    for name in names:
        plans.append((name, build_plan(root, os_name, None, os_version,
                                       name)))
    out_dir = os.path.abspath(output if output is not None else "rig-build")
    packages = []
    for name, plan in plans:
        label = name if name is not None else "default"
        files, items = _prepare_package(root, os_name, plan)
        base = f"{_safe_name(label)}-{_safe_name(os_name)}"
        pkg_dir = os.path.join(out_dir, base)
        _write_package(pkg_dir, label, os_name, files, items)
        entry = {"profile": label, "os": os_name, "directory": pkg_dir,
                 "modules": [m["name"] for m in plan["modules"]]}
        if release:
            archive = os.path.join(out_dir, base + ".tar.gz")
            _write_archive(pkg_dir, archive)
            entry["archive"] = archive
        packages.append(entry)
    packages.sort(key=lambda p: p["profile"])
    return {"packages": packages}


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _emit(obj, stream=sys.stdout):
    stream.write(json.dumps(obj, indent=2) + "\n")


def cmd_validate(args):
    payload, _ = validate_tree(args.dir)
    _emit(payload)
    return 0 if payload["valid"] else 1


def cmd_plan(args):
    try:
        plan = build_plan(args.dir, args.os, args.module, args.os_version,
                          args.profile)
    except ProfileError as exc:
        _emit(exc.payload, sys.stderr)
        return 1
    except ConflictError as exc:
        _emit({"error": "conflict", "conflicts": exc.conflicts}, sys.stderr)
        return 1
    except DependencyError as exc:
        _emit(exc.payload, sys.stderr)
        return 1
    except PlanError as exc:
        _emit({"error": exc.kind, "details": exc.details}, sys.stderr)
        return 1
    _emit(plan)
    return 0


def cmd_build(args):
    if args.os is None:
        _emit({"error": "missing_flag",
               "details": "--os is required for build"}, sys.stderr)
        return 1
    try:
        result = build_packages(args.dir, args.os, args.os_version,
                                args.profile, args.output, args.release)
    except ProfileError as exc:
        _emit(exc.payload, sys.stderr)
        return 1
    except ConflictError as exc:
        _emit({"error": "conflict", "conflicts": exc.conflicts}, sys.stderr)
        return 1
    except DependencyError as exc:
        _emit(exc.payload, sys.stderr)
        return 1
    except PlanError as exc:
        _emit({"error": exc.kind, "details": exc.details}, sys.stderr)
        return 1
    except OSError as exc:
        _emit({"error": "build_failed", "details": str(exc)}, sys.stderr)
        return 1
    _emit(result)
    return 0


def cmd_list_profiles(args):
    try:
        result = list_profiles(args.dir)
    except ProfileError as exc:
        _emit(exc.payload, sys.stderr)
        return 1
    except PlanError as exc:
        _emit({"error": exc.kind, "details": exc.details}, sys.stderr)
        return 1
    _emit(result)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    pv = sub.add_parser("validate", help="validate rig configs")
    pv.add_argument("dir")
    pv.set_defaults(func=cmd_validate)

    pp = sub.add_parser("plan", help="generate a dry-run plan")
    pp.add_argument("dir")
    pp.add_argument("--os", dest="os", default=None)
    pp.add_argument("--os-version", dest="os_version", default=None)
    pp.add_argument("--module", dest="module", nargs="+", action="extend",
                    default=None)
    pp.add_argument("--profile", dest="profile", default=None)
    pp.set_defaults(func=cmd_plan)

    pl = sub.add_parser("list-profiles", help="list resolved profiles")
    pl.add_argument("dir")
    pl.set_defaults(func=cmd_list_profiles)

    pb = sub.add_parser("build", help="generate standalone installers")
    pb.add_argument("dir")
    pb.add_argument("--os", dest="os", default=None)
    pb.add_argument("--os-version", dest="os_version", default=None)
    pb.add_argument("--profile", dest="profile", default=None)
    pb.add_argument("--output", dest="output", default=None)
    pb.add_argument("--release", action="store_true")
    pb.set_defaults(func=cmd_build)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
