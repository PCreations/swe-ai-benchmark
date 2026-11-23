#!/usr/bin/env python3
"""rig: dry-run system provisioning planner."""

import argparse
import heapq
import json
import os
import sys

import yaml

CONFIG_EXTENSIONS = (".yaml", ".yml", ".json")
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
DOCK_MULTIPLE_ERROR = "multiple 'dock' schemas found \u2014 only one is allowed"
MANIFEST_MULTIPLE_ERROR = "multiple 'manifest' schemas found \u2014 only one is allowed"


# --------------------------------------------------------------- discovery


class ConfigFile:
    def __init__(self, rel_path, data=None, parse_error=None):
        self.rel_path = rel_path  # relative to root, '/'-separated
        self.data = data
        self.parse_error = parse_error
        self.errors = []

    @property
    def rel_dir(self):
        d = os.path.dirname(self.rel_path)
        return d  # '' for root-level files

    @property
    def schema(self):
        if self.parse_error is not None or not isinstance(self.data, dict):
            return None
        return self.data.get("schema")

    @property
    def is_module(self):
        return self.rel_dir != "" and self.schema == "module"

    @property
    def is_module_member(self):
        return self.rel_dir != "" and self.schema in SCHEMAS and self.schema != "manifest"

    @property
    def is_root_manifest(self):
        return self.rel_dir == "" and self.schema == "manifest"


def _parse(abs_path):
    with open(abs_path, "r", encoding="utf-8") as fh:
        text = fh.read()
    if abs_path.endswith(".json"):
        return json.loads(text)
    return yaml.safe_load(text)


def discover(root):
    configs = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(filenames):
            if not name.endswith(CONFIG_EXTENSIONS):
                continue
            abs_path = os.path.join(dirpath, name)
            rel = os.path.relpath(abs_path, root).replace(os.sep, "/")
            try:
                data = _parse(abs_path)
            except Exception as exc:  # parse/decode/IO errors
                msg = " ".join(str(exc).split()) or exc.__class__.__name__
                configs.append(ConfigFile(rel, parse_error=f"parse error: {msg}"))
                continue
            if isinstance(data, dict) and "version" in data:
                configs.append(ConfigFile(rel, data=data))
    configs.sort(key=lambda c: c.rel_path)
    return configs


# -------------------------------------------------------------- validation


def _is_nonempty_str(v):
    return isinstance(v, str) and v != ""


def _check_string_list(errors, value, field):
    if not isinstance(value, list):
        errors.append(f"{field}: must be a list")
        return
    for i, item in enumerate(value):
        if not _is_nonempty_str(item):
            errors.append(f"{field}[{i}]: must be a non-empty string")


def validate_config(data):
    errors = []

    # version
    version = data.get("version")
    if not isinstance(version, str):
        errors.append("version: must be a string")
    elif version != "1":
        errors.append(f"unsupported version '{version}'")

    # schema
    if "schema" not in data:
        errors.append("schema: required")
    elif not isinstance(data["schema"], str):
        errors.append("schema: must be a string")
    elif data["schema"] not in SCHEMAS:
        errors.append(f"schema: unrecognized schema '{data['schema']}'")

    if "depends_on" in data:
        deps = data["depends_on"]
        if not isinstance(deps, list):
            errors.append("depends_on: must be a list of non-empty strings")
        else:
            for i, dep in enumerate(deps):
                if not _is_nonempty_str(dep):
                    errors.append(f"depends_on[{i}]: must be a non-empty string")

    schema = data.get("schema")
    if schema == "environments":
        _validate_environments(errors, data)
        return errors
    if schema == "preferences":
        _validate_preferences(errors, data)
        return errors
    if schema == "dock":
        _validate_dock(errors, data)
        return errors
    if schema == "manifest":
        _validate_manifest(errors, data)
        return errors

    # os
    if "os" in data:
        os_cfg = data["os"]
        if not isinstance(os_cfg, dict):
            errors.append("os: must be an object")
        else:
            _validate_os(errors, os_cfg)

    # actions
    if "actions" in data:
        actions = data["actions"]
        if not isinstance(actions, list):
            errors.append("actions: must be a list")
        else:
            for i, action in enumerate(actions):
                if not isinstance(action, dict):
                    errors.append(f"actions[{i}]: must be an object")
            for i, action in enumerate(actions):
                if isinstance(action, dict):
                    _validate_action(errors, i, action)

    return errors


def _validate_os(errors, os_cfg):
    if "name" not in os_cfg:
        errors.append("os.name: required")
    elif not isinstance(os_cfg["name"], str):
        errors.append("os.name: must be a string")
    elif os_cfg["name"] not in OS_NAMES:
        errors.append(f"os.name: invalid value '{os_cfg['name']}': unsupported os; must be one of 'macos' or 'linux'")

    if "package_manager" in os_cfg:
        pm = os_cfg["package_manager"]
        if not isinstance(pm, str):
            errors.append("os.package_manager: must be a string")
        elif pm not in PACKAGE_MANAGERS:
            errors.append(f"os.package_manager: invalid value '{pm}': unsupported package manager; must be one of 'brew', 'apt', or 'yum'")
    elif "packages" in os_cfg or "applications" in os_cfg:
        errors.append(
            "os.package_manager: required when packages or applications are specified"
        )

    if "packages" in os_cfg:
        _check_string_list(errors, os_cfg["packages"], "os.packages")
    if "applications" in os_cfg:
        _check_string_list(errors, os_cfg["applications"], "os.applications")


def _validate_action(errors, i, action):
    prefix = f"actions[{i}]"

    atype = action.get("type")
    if "type" not in action:
        errors.append(f"{prefix}.type: required")
    elif not isinstance(atype, str):
        errors.append(f"{prefix}.type: must be a string")
    elif atype not in ACTION_TYPES:
        errors.append(f"{prefix}.type: unknown action type '{atype}'")

    source = action.get("source")
    if "source" not in action:
        errors.append(f"{prefix}.source: required")
    elif not isinstance(source, str):
        errors.append(f"{prefix}.source: must be a string")
    elif source == "":
        errors.append(f"{prefix}.source: must be a non-empty string (source must not be empty)")
    elif source != WILDCARD and source.startswith("/"):
        errors.append(f"{prefix}.source: must be module-relative and must not start with '/' (absolute source paths are invalid; must be relative to the module directory)")

    if "destination" not in action:
        if atype in ("link", "copy"):
            errors.append(f"{prefix}.destination: required for '{atype}' actions")
    else:
        dest = action["destination"]
        if not isinstance(dest, str):
            errors.append(f"{prefix}.destination: must be a string")
        elif not (dest.startswith("/") or dest.startswith("~")):
            errors.append(f"{prefix}.destination: must start with '/' or '~'")
        elif source == WILDCARD and atype != "run" and not dest.endswith("/"):
            errors.append(
                f"{prefix}.destination: must end with '/' for wildcard source"
            )

    for flag in ("hidden", "elevated"):
        if flag in action and not isinstance(action[flag], bool):
            errors.append(f"{prefix}.{flag}: must be a boolean")


def _validate_preferences(errors, data):
    if "preferences" not in data:
        errors.append("preferences: required")
        return
    prefs = data["preferences"]
    if not isinstance(prefs, list):
        errors.append("preferences: must be a list")
        return
    for i, p in enumerate(prefs):
        prefix = f"preferences[{i}]"
        if not isinstance(p, dict):
            errors.append(f"{prefix}: must be an object")
            continue
        for field in ("name", "domain", "key", "apply_command"):
            if field not in p:
                errors.append(f"{prefix}.{field}: required")
            elif not _is_nonempty_str(p[field]):
                errors.append(f"{prefix}.{field}: must be a non-empty string")
        if "value" not in p:
            errors.append(f"{prefix}.value: required")
        if "value_type" not in p:
            errors.append(f"{prefix}.value_type: required")
        elif p["value_type"] not in VALUE_TYPES:
            errors.append(
                f"{prefix}.value_type: must be 'bool', 'int', 'string', or 'float', "
                f"got '{p['value_type']}'"
            )
        for field in ("check_command", "expected_state"):
            if field in p and not isinstance(p[field], str):
                errors.append(f"{prefix}.{field}: must be a string")
        versions_ok = True
        for field in ("min_version", "max_version"):
            if field in p and p[field] not in OS_VERSIONS:
                errors.append(f"{prefix}.{field}: unknown version '{p[field]}'")
                versions_ok = False
        if versions_ok and "min_version" in p and "max_version" in p:
            if OS_VERSIONS.index(p["min_version"]) > OS_VERSIONS.index(p["max_version"]):
                errors.append(
                    f"{prefix}: min_version '{p['min_version']}' is later than "
                    f"max_version '{p['max_version']}'"
                )
        if "enabled" in p and not isinstance(p["enabled"], bool):
            errors.append(f"{prefix}.enabled: must be a boolean")


def _validate_environments(errors, data):
    if "environments" not in data:
        errors.append("environments: required")
        return
    envs = data["environments"]
    if not isinstance(envs, list) or not envs:
        errors.append("environments: must be a non-empty list")
        return
    for i, env in enumerate(envs):
        prefix = f"environments[{i}]"
        if not isinstance(env, dict):
            errors.append(f"{prefix}: must be an object")
            continue
        if "language" not in env:
            errors.append(f"{prefix}.language: required")
        elif not _is_nonempty_str(env["language"]):
            errors.append(f"{prefix}.language: must be a non-empty string")

        versions = []
        if "versions" not in env:
            errors.append(f"{prefix}.versions: required")
        elif not isinstance(env["versions"], list) or not env["versions"]:
            errors.append(f"{prefix}.versions: must be a non-empty list of non-empty strings")
        else:
            for j, v in enumerate(env["versions"]):
                if not _is_nonempty_str(v):
                    errors.append(f"{prefix}.versions[{j}]: must be a non-empty string")
                else:
                    versions.append(v)

        if "manager" not in env:
            errors.append(f"{prefix}.manager: required")
            continue
        manager = env["manager"]
        mprefix = f"{prefix}.manager"
        if not isinstance(manager, dict):
            errors.append(f"{mprefix}: must be an object")
            continue
        if "name" not in manager:
            errors.append(f"{mprefix}.name: required")
        elif not _is_nonempty_str(manager["name"]):
            errors.append(f"{mprefix}.name: must be a non-empty string")
        if "plugins" not in manager:
            continue
        plugins = manager["plugins"]
        if not isinstance(plugins, list):
            errors.append(f"{mprefix}.plugins: must be a list")
            continue
        for j, plugin in enumerate(plugins):
            pprefix = f"{mprefix}.plugins[{j}]"
            if not isinstance(plugin, dict):
                errors.append(f"{pprefix}: must be an object")
                continue
            if "name" not in plugin:
                errors.append(f"{pprefix}.name: required")
            elif not _is_nonempty_str(plugin["name"]):
                errors.append(f"{pprefix}.name: must be a non-empty string")
            if "virtual_environments" not in plugin:
                continue
            venvs = plugin["virtual_environments"]
            if not isinstance(venvs, list):
                errors.append(f"{pprefix}.virtual_environments: must be a list")
                continue
            for k, venv in enumerate(venvs):
                vprefix = f"{pprefix}.virtual_environments[{k}]"
                if not isinstance(venv, dict):
                    errors.append(f"{vprefix}: must be an object")
                    continue
                if "version" not in venv:
                    errors.append(f"{vprefix}.version: required")
                elif not _is_nonempty_str(venv["version"]):
                    errors.append(f"{vprefix}.version: must be a non-empty string")
                elif venv["version"] not in versions:
                    errors.append(
                        f"{vprefix}.version: '{venv['version']}' is not in the "
                        "environment's versions list"
                    )
                if "name" not in venv:
                    errors.append(f"{vprefix}.name: required")
                elif not _is_nonempty_str(venv["name"]):
                    errors.append(f"{vprefix}.name: must be a non-empty string")


def _validate_manifest(errors, data):
    if "profiles" not in data:
        errors.append("profiles: required")
        return
    profiles = data["profiles"]
    if not isinstance(profiles, dict) or not profiles:
        errors.append("profiles: must be a non-empty object")
        return
    for name, prof in profiles.items():
        prefix = f"profiles.{name}"
        if not isinstance(prof, dict):
            errors.append(f"{prefix}: must be an object")
            continue
        if "modules" not in prof:
            errors.append(f"{prefix}.modules: required")
        elif not isinstance(prof["modules"], list) or not prof["modules"]:
            errors.append(f"{prefix}.modules: must be a non-empty list of non-empty strings")
        else:
            for i, m in enumerate(prof["modules"]):
                if not _is_nonempty_str(m):
                    errors.append(f"{prefix}.modules[{i}]: must be a non-empty string")
        if "extends" in prof:
            ext = prof["extends"]
            if not _is_nonempty_str(ext):
                errors.append(f"{prefix}.extends: must be a non-empty string")
            elif ext not in profiles:
                errors.append(f"{prefix}.extends: unknown profile '{ext}'")


def _validate_dock(errors, data):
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


def validate_all(configs):
    for cfg in configs:
        if cfg.parse_error is not None:
            cfg.errors = [cfg.parse_error]
        else:
            cfg.errors = validate_config(cfg.data)

    by_dir = {}
    for cfg in configs:
        if cfg.is_module:
            by_dir.setdefault(cfg.rel_dir, []).append(cfg)
    for module_name, group in by_dir.items():
        if len(group) > 1:
            for cfg in group:
                cfg.errors.append(f"duplicate 'module' schema in '{module_name}'")

    docks = [cfg for cfg in configs if cfg.schema == "dock"]
    if len(docks) > 1:
        for cfg in docks:
            cfg.errors.append(DOCK_MULTIPLE_ERROR)

    manifests = [cfg for cfg in configs if cfg.schema == "manifest"]
    root_manifests = [cfg for cfg in manifests if cfg.rel_dir == ""]
    for cfg in manifests:
        if cfg.rel_dir != "":
            cfg.errors.append(
                f"manifest schema must be in the root directory, found in '{cfg.rel_dir}'")
    if len(root_manifests) > 1:
        for cfg in root_manifests:
            cfg.errors.append(MANIFEST_MULTIPLE_ERROR)

    files = []
    for cfg in configs:
        entry = {"path": cfg.rel_path, "valid": not cfg.errors}
        if cfg.errors:
            entry["errors"] = list(cfg.errors)
        files.append(entry)
    return {"valid": all(f["valid"] for f in files), "files": files}


# ---------------------------------------------------------------- planning


class PlanError(Exception):
    def __init__(self, kind, details=None, payload=None):
        super().__init__(kind)
        self.kind = kind
        self.details = details
        self.payload = payload

    def to_json(self):
        if self.payload is not None:
            return dict(self.payload)
        return {"error": self.kind, "details": self.details}


def _expand_home(path):
    if path.startswith("~"):
        home = os.environ.get("HOME") or os.path.expanduser("~")
        return home.rstrip("/") + path[1:] if path != "~" else home
    return path


def _apply_hidden(path):
    head, base = os.path.split(path)
    if base and not base.startswith("."):
        base = "." + base
    return os.path.join(head, base)


def _wildcard_files(module_dir):
    names = []
    for name in os.listdir(module_dir):
        if name.startswith(".") or name.endswith(CONFIG_EXTENSIONS):
            continue
        if os.path.isdir(os.path.join(module_dir, name)):
            continue
        names.append(name)
    return sorted(names)


def _file_action(atype, source_abs, dest, action):
    elevated = action.get("elevated", False)
    if atype == "run":
        return {"type": "run", "source": source_abs, "elevated": elevated}
    dest = _expand_home(dest)
    if action.get("source") != WILDCARD:
        dest = os.path.normpath(dest)
    if action.get("hidden", False):
        dest = _apply_hidden(dest)
    return {"type": atype, "source": source_abs, "destination": dest, "elevated": elevated}


def plan_module(name, module_dir, data):
    actions = []
    os_cfg = data.get("os") or {}
    pm = os_cfg.get("package_manager")
    for pkg in sorted(os_cfg.get("packages") or []):
        actions.append({"type": "install_package", "manager": pm, "package": pkg})
    for app in sorted(os_cfg.get("applications") or []):
        actions.append(
            {"type": "install_application", "manager": pm, "application": app}
        )

    for action in data.get("actions") or []:
        atype = action["type"]
        source = action["source"]
        dest = action.get("destination")
        if source == WILDCARD:
            for fname in _wildcard_files(module_dir):
                src = os.path.join(module_dir, fname)
                d = (dest + fname) if dest is not None else None
                actions.append(_file_action(atype, src, d, action))
        else:
            src = os.path.normpath(os.path.join(module_dir, source))
            if not os.path.exists(src):
                raise PlanError(
                    "file_not_found",
                    f"module '{name}': missing source file '{source}'",
                )
            actions.append(_file_action(atype, src, dest, action))
    return actions


def _pref_in_range(pref, os_version):
    if os_version is None:
        return True
    idx = OS_VERSIONS.index(os_version)
    lo = OS_VERSIONS.index(pref["min_version"]) if "min_version" in pref else 0
    hi = OS_VERSIONS.index(pref["max_version"]) if "max_version" in pref else len(OS_VERSIONS) - 1
    return lo <= idx <= hi


def _pref_action(pref):
    action = {
        "type": "set_preference",
        "name": pref["name"],
        "domain": pref["domain"],
        "key": pref["key"],
        "value": pref["value"],
        "value_type": pref["value_type"],
        "apply_command": pref["apply_command"],
    }
    if "check_command" in pref:
        action["check_command"] = pref["check_command"]
        if "expected_state" in pref:
            action["expected_state"] = pref["expected_state"]
    return action


def module_groups(configs):
    groups = {}
    for cfg in configs:
        if cfg.is_module_member:
            groups.setdefault(cfg.rel_dir, []).append(cfg)
    return groups


def _eligible(group, os_filter):
    """Return the module's dependency set if it is eligible under the OS filter, else None."""
    module_cfgs = [c for c in group if c.schema == "module"]
    has_prefs = any(c.schema == "preferences" for c in group)
    has_dock = any(c.schema == "dock" for c in group)
    has_envs = any(c.schema == "environments" for c in group)
    if os_filter is not None and module_cfgs:
        os_cfg = module_cfgs[0].data.get("os")
        if os_cfg is not None and os_cfg.get("name") != os_filter:
            return None
    include_dock = has_dock and (os_filter is None or os_filter == "macos")
    if not module_cfgs and not has_prefs and not include_dock and not has_envs:
        return None
    deps = set()
    for cfg in group:
        deps.update(cfg.data.get("depends_on") or [])
    return deps


def build_plan(root, configs, os_filter, module_filter, os_version=None,
               profile_order=None):
    """Build the plan.

    module_filter: optional set of names (plain --module filtering).
    profile_order: optional ordered list of module names selected through a
    profile; when given, dependencies are auto-included and ties in ordering
    follow this list.
    """
    groups = module_groups(configs)
    eligible = {}
    for name in sorted(groups):
        deps = _eligible(groups[name], os_filter)
        if deps is not None:
            eligible[name] = deps

    if profile_order is not None:
        selected = [n for n in profile_order if n in eligible]
        seen = set(selected)
        i = 0
        while i < len(selected):
            for dep in sorted(eligible[selected[i]]):
                if dep in eligible and dep not in seen:
                    seen.add(dep)
                    selected.append(dep)
            i += 1
        rank = {n: i for i, n in enumerate(selected)}
    else:
        selected = [n for n in eligible
                    if module_filter is None or n in module_filter]
        rank = None

    result = []
    dependencies = {}
    for name in sorted(selected):
        group = groups[name]
        module_cfgs = [c for c in group if c.schema == "module"]
        pref_cfgs = [c for c in group if c.schema == "preferences"]
        dock_cfgs = [c for c in group if c.schema == "dock"]
        env_cfgs = [c for c in group if c.schema == "environments"]
        include_dock = bool(dock_cfgs) and (os_filter is None or os_filter == "macos")
        dependencies[name] = eligible[name]

        module_dir = os.path.join(root, *name.split("/"))
        actions = []
        for cfg in module_cfgs:
            actions.extend(plan_module(name, module_dir, cfg.data))
        for cfg in pref_cfgs:
            for pref in cfg.data.get("preferences") or []:
                if not pref.get("enabled", True):
                    continue
                if not _pref_in_range(pref, os_version):
                    continue
                actions.append(_pref_action(pref))
        if include_dock:
            for cfg in dock_cfgs:
                actions.append({"type": "configure_dock", "items": list(cfg.data["items"])})
        for cfg in env_cfgs:
            actions.extend(_environment_actions(cfg.data))
        result.append({"name": name, "actions": actions})

    order = order_modules(dependencies, rank)
    by_name = {m["name"]: m for m in result}
    return {"modules": [by_name[n] for n in order]}


def _environment_actions(data):
    actions = []
    for env in data.get("environments") or []:
        language = env["language"]
        manager = env["manager"]["name"]
        plugins = env["manager"].get("plugins") or []
        for version in env["versions"]:
            actions.append({"type": "install_runtime", "language": language,
                            "version": version, "manager": manager})
        for plugin in plugins:
            actions.append({"type": "install_plugin", "manager": manager,
                            "plugin": plugin["name"]})
        for plugin in plugins:
            for venv in plugin.get("virtual_environments") or []:
                actions.append({
                    "type": "create_virtual_env",
                    "language": language,
                    "manager": manager,
                    "plugin": plugin["name"],
                    "version": venv["version"],
                    "name": venv["name"],
                })
    return actions


def _find_cycle(dependencies):
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {n: WHITE for n in dependencies}
    stack = []

    def visit(node):
        color[node] = GRAY
        stack.append(node)
        for dep in sorted(dependencies[node]):
            if color[dep] == GRAY:
                return stack[stack.index(dep):] + [dep]
            if color[dep] == WHITE:
                found = visit(dep)
                if found:
                    return found
        stack.pop()
        color[node] = BLACK
        return None

    for node in sorted(dependencies):
        if color[node] == WHITE:
            found = visit(node)
            if found:
                return found
    return None


def order_modules(dependencies, rank=None):
    """Topologically order modules; ties broken by rank (else alphabetically)."""
    def key(n):
        return (rank[n], n) if rank is not None else n

    for name in sorted(dependencies):
        for dep in sorted(dependencies[name]):
            if dep not in dependencies:
                raise PlanError("missing_dependency", payload={
                    "error": "missing_dependency", "module": name, "missing": dep})
    cycle = _find_cycle(dependencies)
    if cycle:
        raise PlanError("circular_dependency", payload={
            "error": "circular_dependency", "cycle": cycle})

    remaining = {n: len(d) for n, d in dependencies.items()}
    dependents = {n: [] for n in dependencies}
    for name, deps in dependencies.items():
        for dep in deps:
            dependents[dep].append(name)
    heap = [(key(n), n) for n, c in remaining.items() if c == 0]
    heapq.heapify(heap)
    order = []
    while heap:
        _, name = heapq.heappop(heap)
        order.append(name)
        for dependent in dependents[name]:
            remaining[dependent] -= 1
            if remaining[dependent] == 0:
                heapq.heappush(heap, (key(dependent), dependent))
    return order


# ---------------------------------------------------------------- profiles


def find_manifest(configs):
    for cfg in configs:
        if cfg.is_root_manifest:
            return cfg.data
    return None


def resolve_profile(profiles, name):
    """Return the ordered, deduplicated module list of a profile."""
    chain = []
    current = name
    while current is not None:
        if current in chain:
            cycle = chain[chain.index(current):] + [current]
            raise PlanError("circular_inheritance", payload={
                "error": "circular_inheritance", "cycle": cycle})
        chain.append(current)
        current = profiles[current].get("extends")
    modules = []
    seen = set()
    for prof in reversed(chain):
        for m in profiles[prof]["modules"]:
            if m not in seen:
                seen.add(m)
                modules.append(m)
    return modules


def check_profile(profile, modules, known):
    missing = sorted({m for m in modules if m not in known})
    if missing:
        raise PlanError("invalid_profile", payload={
            "error": "invalid_profile", "profile": profile,
            "missing_modules": missing})


def resolve_all_profiles(profiles, known):
    resolved = {name: resolve_profile(profiles, name) for name in sorted(profiles)}
    for name in sorted(resolved):
        check_profile(name, resolved[name], known)
    return resolved


def find_conflicts(plan):
    by_dest = {}
    for module in plan["modules"]:
        for action in module["actions"]:
            if action["type"] in ("link", "copy"):
                by_dest.setdefault(action["destination"], []).append(
                    {"module": module["name"], "type": action["type"], "source": action["source"]}
                )
    conflicts = []
    for dest in sorted(by_dest):
        sources = by_dest[dest]
        if len(sources) > 1:
            sources.sort(key=lambda e: (e["module"], e["source"], e["type"]))
            conflicts.append({"destination": dest, "sources": sources})
    return conflicts


# --------------------------------------------------------------------- CLI


def _emit(obj, stream=sys.stdout):
    stream.write(json.dumps(obj) + "\n")
    stream.flush()


def cmd_validate(args):
    root = os.path.abspath(args.dir)
    payload = validate_all(discover(root))
    _emit(payload)
    return 0 if payload["valid"] else 1


def cmd_plan(args):
    root = os.path.abspath(args.dir)
    configs = discover(root)
    payload = validate_all(configs)
    try:
        if not payload["valid"]:
            raise PlanError("validation_failed", payload)
        if not configs:
            raise PlanError("no_configs", f"no rig config files found in '{args.dir}'")
        if args.os_version is not None and args.os_version not in OS_VERSIONS:
            raise PlanError("unknown_os_version", f"unknown version '{args.os_version}'")
        module_filter = set(args.module) if args.module is not None else None
        profile_order = None
        if args.profile is not None:
            manifest = find_manifest(configs)
            if manifest is None:
                raise PlanError("no_manifest",
                                "no manifest found but --profile was specified")
            profiles = manifest["profiles"]
            if args.profile not in profiles:
                raise PlanError("unknown_profile", f"unknown profile '{args.profile}'")
            # Resolve the requested profile first so its own errors (e.g. a
            # cycle) surface, then validate every profile: the manifest is
            # invalid as a whole and the alphabetically first invalid profile
            # is reported.
            resolve_profile(profiles, args.profile)
            resolved = resolve_all_profiles(
                profiles, set(module_groups(configs)))[args.profile]
            profile_order = [m for m in resolved
                             if module_filter is None or m in module_filter]
        plan = build_plan(root, configs, args.os, module_filter, args.os_version,
                          profile_order)
    except PlanError as err:
        _emit(err.to_json(), sys.stderr)
        return 1
    conflicts = find_conflicts(plan)
    if conflicts:
        _emit({"error": "conflict", "conflicts": conflicts}, sys.stderr)
        return 1
    _emit(plan)
    return 0


def cmd_list_profiles(args):
    root = os.path.abspath(args.dir)
    configs = discover(root)
    payload = validate_all(configs)
    try:
        if not payload["valid"]:
            raise PlanError("validation_failed", payload)
        manifest = find_manifest(configs)
        if manifest is None:
            _emit({"profiles": []})
            return 0
        resolved = resolve_all_profiles(manifest["profiles"], set(module_groups(configs)))
    except PlanError as err:
        _emit(err.to_json(), sys.stderr)
        return 1
    _emit({"profiles": [{"name": n, "modules": sorted(resolved[n])}
                        for n in sorted(resolved)]})
    return 0


def _select_build_profiles(configs, requested):
    """Return a list of (profile_name, ordered_modules_or_None)."""
    manifest = find_manifest(configs)
    known = set(module_groups(configs))
    if requested is not None:
        if manifest is None:
            raise PlanError("no_manifest",
                            "no manifest found but --profile was specified")
        profiles = manifest["profiles"]
        if requested not in profiles:
            raise PlanError("unknown_profile", f"unknown profile '{requested}'")
        resolve_profile(profiles, requested)
        resolved = resolve_all_profiles(profiles, known)
        return [(requested, resolved[requested])]
    if manifest is None:
        return [("default", None)]
    profiles = manifest["profiles"]
    resolved = {name: resolve_profile(profiles, name) for name in sorted(profiles)}
    extended = {p.get("extends") for p in profiles.values()}
    leaves = sorted(n for n in profiles if n not in extended)
    for name in leaves:
        check_profile(name, resolved[name], known)
    return [(name, resolved[name]) for name in leaves]


def _safe_name(text):
    return "".join(c if (c.isalnum() or c in "-_.") else "_" for c in text)


def cmd_build(args):
    if args.os is None:
        _emit({"error": "missing_flag", "details": "--os is required for build"}, sys.stderr)
        return 1
    root = os.path.abspath(args.dir)
    configs = discover(root)
    payload = validate_all(configs)
    try:
        if not payload["valid"]:
            raise PlanError("validation_failed", payload)
        if not configs:
            raise PlanError("no_configs", f"no rig config files found in '{args.dir}'")
        if args.os not in OS_NAMES:
            raise PlanError("invalid_os", f"unsupported os '{args.os}'")
        if args.os_version is not None and args.os_version not in OS_VERSIONS:
            raise PlanError("unknown_os_version", f"unknown version '{args.os_version}'")
        selected = _select_build_profiles(configs, args.profile)
        plans = []
        for name, order in selected:
            plan = build_plan(root, configs, args.os, None, args.os_version, order)
            plans.append((name, plan))
        for name, plan in plans:
            conflicts = find_conflicts(plan)
            if conflicts:
                _emit({"error": "conflict", "conflicts": conflicts}, sys.stderr)
                return 1
    except PlanError as err:
        _emit(err.to_json(), sys.stderr)
        return 1

    import buildgen
    output = args.output if args.output is not None else "build"
    packages = []
    try:
        for name, plan in sorted(plans, key=lambda p: p[0]):
            base = f"{_safe_name(name)}-{args.os}-package"
            directory = os.path.join(output, base)
            buildgen.write_package(root, plan, directory, args.os)
            entry = {"profile": name, "os": args.os, "directory": directory,
                     "modules": [m["name"] for m in plan["modules"]]}
            if args.release:
                archive = os.path.join(output, base + ".tar.gz")
                buildgen.write_archive(directory, archive)
                entry["archive"] = archive
            packages.append(entry)
    except OSError as exc:
        _emit({"error": "build_failed", "details": str(exc)}, sys.stderr)
        return 1
    _emit({"packages": packages})
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig", description="Dry-run provisioning planner")
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="validate rig configs")
    p_val.add_argument("dir")
    p_val.set_defaults(func=cmd_validate)

    p_plan = sub.add_parser("plan", help="generate a dry-run plan")
    p_plan.add_argument("dir")
    p_plan.add_argument("--os", dest="os", default=None)
    p_plan.add_argument("--os-version", dest="os_version", default=None)
    p_plan.add_argument("--module", dest="module", nargs="+", action="extend", default=None)
    p_plan.add_argument("--profile", dest="profile", default=None)
    p_plan.set_defaults(func=cmd_plan)

    p_lp = sub.add_parser("list-profiles", help="list resolved profiles")
    p_lp.add_argument("dir")
    p_lp.set_defaults(func=cmd_list_profiles)

    p_build = sub.add_parser("build", help="generate standalone installer packages")
    p_build.add_argument("dir")
    p_build.add_argument("--os", dest="os", default=None)
    p_build.add_argument("--os-version", dest="os_version", default=None)
    p_build.add_argument("--profile", dest="profile", default=None)
    p_build.add_argument("--output", dest="output", default=None)
    p_build.add_argument("--release", action="store_true")
    p_build.set_defaults(func=cmd_build)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
