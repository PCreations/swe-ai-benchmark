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
SCHEMAS = ("module", "preferences", "dock", "environments", "manifest")
PART_SCHEMAS = ("module", "preferences", "dock", "environments")
VALUE_TYPES = ("bool", "int", "string", "float")
OS_VERSIONS = (
    "yosemite", "el_capitan", "sierra", "high_sierra", "mojave",
    "catalina", "big_sur", "monterey", "ventura", "sonoma",
)
MULTI_DOCK_ERROR = "multiple 'dock' schemas found \u2014 only one is allowed"
MULTI_MANIFEST_ERROR = "multiple 'manifest' schemas found \u2014 only one is allowed"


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
    def schema(self):
        if self.parse_error is None and isinstance(self.data, dict):
            return self.data.get("schema")
        return None

    @property
    def is_module(self):
        return self.schema == "module" and self.rel_dir != ""

    @property
    def is_module_part(self):
        return self.schema in PART_SCHEMAS and self.rel_dir != ""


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


def _validate_preference(i, entry, errors):
    p = f"preferences[{i}]"
    if not isinstance(entry, dict):
        errors.append(f"{p}: must be an object")
        return
    for key in ("name", "domain", "key", "apply_command"):
        if key not in entry:
            errors.append(f"{p}.{key}: is required")
        elif not _is_str(entry[key]):
            errors.append(f"{p}.{key}: must be a string")
        elif not entry[key].strip():
            errors.append(f"{p}.{key}: must be a non-empty string")
    if "value" not in entry:
        errors.append(f"{p}.value: is required")
    if "value_type" not in entry:
        errors.append(f"{p}.value_type: is required")
    elif entry["value_type"] not in VALUE_TYPES or not _is_str(entry["value_type"]):
        errors.append(
            f"{p}.value_type: must be 'bool', 'int', 'string', or 'float', "
            f"got '{entry['value_type']}'"
        )
    if "check_command" in entry and not _is_str(entry["check_command"]):
        errors.append(f"{p}.check_command: must be a string")
    if "expected_state" in entry:
        es = entry["expected_state"]
        if isinstance(es, (dict, list)) or es is None:
            errors.append(f"{p}.expected_state: must be a string")
    if "enabled" in entry and not isinstance(entry["enabled"], bool):
        errors.append(f"{p}.enabled: must be a boolean")
    ok = True
    for key in ("min_version", "max_version"):
        if key in entry:
            v = entry[key]
            if not _is_str(v) or v not in OS_VERSIONS:
                errors.append(f"{p}.{key}: unknown version '{v}'")
                ok = False
    if ok and "min_version" in entry and "max_version" in entry:
        lo, hi = entry["min_version"], entry["max_version"]
        if OS_VERSIONS.index(lo) > OS_VERSIONS.index(hi):
            errors.append(f"{p}: min_version '{lo}' is later than max_version '{hi}'")


def _validate_preferences(data, errors):
    if "preferences" not in data:
        errors.append("preferences: is required")
        return
    prefs = data["preferences"]
    if not isinstance(prefs, list):
        errors.append("preferences: must be a list")
        return
    for i, entry in enumerate(prefs):
        _validate_preference(i, entry, errors)


def _validate_dock(data, errors):
    if data.get("os") != "macos":
        errors.append("dock: 'os' is required and must be 'macos'")
    if "items" not in data:
        errors.append("dock.items: is required")
        return
    items = data["items"]
    if not isinstance(items, list) or not items:
        errors.append("dock.items: must be a non-empty list of strings")
        return
    for i, item in enumerate(items):
        if not _is_str(item) or not item.strip():
            errors.append(f"dock.items[{i}]: must be a non-empty string")


def _nonempty_str(v):
    return _is_str(v) and v.strip() != ""


def _validate_depends_on(data, errors):
    if "depends_on" not in data:
        return
    deps = data["depends_on"]
    if not isinstance(deps, list):
        errors.append("depends_on: must be a list of non-empty strings")
        return
    for i, d in enumerate(deps):
        if not _nonempty_str(d):
            errors.append(f"depends_on[{i}]: must be a non-empty string")


def _validate_venv(p, venv, versions, errors):
    if not isinstance(venv, dict):
        errors.append(f"{p}: must be an object")
        return
    if "version" not in venv:
        errors.append(f"{p}.version: is required")
    elif not _nonempty_str(venv["version"]):
        errors.append(f"{p}.version: must be a non-empty string")
    elif versions is not None and venv["version"] not in versions:
        errors.append(
            f"{p}.version: '{venv['version']}' is not in the environment's versions list"
        )
    if "name" not in venv:
        errors.append(f"{p}.name: is required")
    elif not _nonempty_str(venv["name"]):
        errors.append(f"{p}.name: must be a non-empty string")


def _validate_environment(i, env, errors):
    p = f"environments[{i}]"
    if not isinstance(env, dict):
        errors.append(f"{p}: must be an object")
        return
    if "language" not in env:
        errors.append(f"{p}.language: is required")
    elif not _nonempty_str(env["language"]):
        errors.append(f"{p}.language: must be a non-empty string")
    versions = None
    if "versions" not in env:
        errors.append(f"{p}.versions: is required")
    elif not isinstance(env["versions"], list) or not env["versions"]:
        errors.append(f"{p}.versions: must be a non-empty list of strings")
    else:
        versions = []
        for j, v in enumerate(env["versions"]):
            if not _nonempty_str(v):
                errors.append(f"{p}.versions[{j}]: must be a non-empty string")
            else:
                versions.append(v)
    if "manager" not in env:
        errors.append(f"{p}.manager: is required")
        return
    mgr = env["manager"]
    if not isinstance(mgr, dict):
        errors.append(f"{p}.manager: must be an object")
        return
    if "name" not in mgr:
        errors.append(f"{p}.manager.name: is required")
    elif not _nonempty_str(mgr["name"]):
        errors.append(f"{p}.manager.name: must be a non-empty string")
    if "plugins" not in mgr:
        return
    plugins = mgr["plugins"]
    if not isinstance(plugins, list):
        errors.append(f"{p}.manager.plugins: must be a list")
        return
    for j, plugin in enumerate(plugins):
        pp = f"{p}.manager.plugins[{j}]"
        if not isinstance(plugin, dict):
            errors.append(f"{pp}: must be an object")
            continue
        if "name" not in plugin:
            errors.append(f"{pp}.name: is required")
        elif not _nonempty_str(plugin["name"]):
            errors.append(f"{pp}.name: must be a non-empty string")
        if "virtual_environments" in plugin:
            venvs = plugin["virtual_environments"]
            if not isinstance(venvs, list):
                errors.append(f"{pp}.virtual_environments: must be a list")
                continue
            for k, venv in enumerate(venvs):
                _validate_venv(f"{pp}.virtual_environments[{k}]", venv, versions, errors)


def _validate_environments(data, errors):
    if "environments" not in data:
        errors.append("environments: is required")
        return
    envs = data["environments"]
    if not isinstance(envs, list) or not envs:
        errors.append("environments: must be a non-empty list")
        return
    for i, env in enumerate(envs):
        _validate_environment(i, env, errors)


def _validate_manifest(data, errors):
    profiles = data.get("profiles")
    if "profiles" not in data:
        errors.append("profiles: is required")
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
            errors.append(f"{p}.modules: is required")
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
            if not _nonempty_str(ext):
                errors.append(f"{p}.extends: must be a non-empty string")
            elif ext not in profiles:
                errors.append(f"{p}.extends: unknown profile '{ext}'")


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
    elif data["schema"] not in SCHEMAS:
        errors.append(f"schema: unrecognized schema '{data['schema']}'")
    schema = data.get("schema")
    _validate_depends_on(data, errors)
    if schema == "manifest":
        _validate_manifest(data, errors)
        return
    if schema == "environments":
        _validate_environments(data, errors)
        return
    if schema == "preferences":
        _validate_preferences(data, errors)
        return
    if schema == "dock":
        _validate_dock(data, errors)
        return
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
    docks = [c for c in configs if c.schema == "dock"]
    if len(docks) > 1:
        for cfg in docks:
            cfg.errors.append(MULTI_DOCK_ERROR)
    manifests = [c for c in configs if c.schema == "manifest"]
    for cfg in manifests:
        if cfg.rel_dir != "":
            cfg.errors.append(
                f"manifest schema must be in the root directory, found in '{cfg.rel_dir}'"
            )
    root_manifests = [c for c in manifests if c.rel_dir == ""]
    if len(root_manifests) > 1:
        for cfg in root_manifests:
            cfg.errors.append(MULTI_MANIFEST_ERROR)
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


class DependencyError(Exception):
    def __init__(self, payload):
        super().__init__(payload["error"])
        self.payload = payload


class ConflictError(Exception):
    def __init__(self, conflicts):
        super().__init__("conflict")
        self.conflicts = conflicts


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


def _pref_in_range(entry, os_version):
    if os_version is None:
        return True
    idx = OS_VERSIONS.index(os_version)
    lo = OS_VERSIONS.index(entry.get("min_version", OS_VERSIONS[0]))
    hi = OS_VERSIONS.index(entry.get("max_version", OS_VERSIONS[-1]))
    return lo <= idx <= hi


def _pref_action(entry):
    out = {
        "type": "set_preference",
        "name": entry["name"],
        "domain": entry["domain"],
        "key": entry["key"],
        "value": entry["value"],
        "value_type": entry["value_type"],
        "apply_command": entry["apply_command"],
    }
    if "check_command" in entry:
        out["check_command"] = entry["check_command"]
        if "expected_state" in entry:
            out["expected_state"] = entry["expected_state"]
    return out


def _find_conflicts(modules):
    by_dest = {}
    for m in modules:
        for a in m["actions"]:
            if a["type"] in ("link", "copy"):
                by_dest.setdefault(a["destination"], []).append(
                    {"module": m["name"], "type": a["type"], "source": a["source"]}
                )
    conflicts = []
    for dest in sorted(by_dest):
        sources = by_dest[dest]
        if len(sources) > 1:
            sources.sort(key=lambda x: (x["module"], x["source"], x["type"]))
            conflicts.append({"destination": dest, "sources": sources})
    return conflicts


def _env_actions(data):
    actions = []
    for env in data.get("environments") or []:
        lang = env["language"]
        mgr = env["manager"]
        mname = mgr["name"]
        for v in env["versions"]:
            actions.append({"type": "install_runtime", "language": lang,
                            "version": v, "manager": mname})
        plugins = mgr.get("plugins") or []
        for pl in plugins:
            actions.append({"type": "install_plugin", "manager": mname, "plugin": pl["name"]})
        for pl in plugins:
            for venv in pl.get("virtual_environments") or []:
                actions.append({
                    "type": "create_virtual_env", "language": lang, "manager": mname,
                    "plugin": pl["name"], "version": venv["version"], "name": venv["name"],
                })
    return actions


def _order_modules(modules, deps, rank=None):
    """Topologically sort included modules; ties broken by rank, else alphabetically."""
    by_name = {m["name"]: m for m in modules}
    for name in sorted(by_name):
        for d in sorted(deps[name]):
            if d not in by_name:
                raise DependencyError(
                    {"error": "missing_dependency", "module": name, "missing": d}
                )
    remaining = {n: set(deps[n]) for n in by_name}
    ordered = []
    while remaining:
        ready = sorted(
            (n for n, ds in remaining.items() if not ds),
            key=(lambda n: (rank.get(n, len(rank)), n)) if rank is not None else None,
        )
        if not ready:
            raise DependencyError(
                {"error": "circular_dependency", "cycle": _find_cycle(remaining)}
            )
        n = ready[0]
        ordered.append(by_name[n])
        del remaining[n]
        for ds in remaining.values():
            ds.discard(n)
    return ordered


def _find_cycle(graph):
    # Every remaining node has an unresolved dependency within the graph,
    # so walking dependencies from any node must eventually revisit one.
    node = sorted(graph)[0]
    path, seen = [], {}
    while node not in seen:
        seen[node] = len(path)
        path.append(node)
        node = sorted(graph[node])[0]
    return path[seen[node]:] + [node]


class ProfileError(Exception):
    def __init__(self, payload):
        super().__init__(payload["error"])
        self.payload = payload


def _root_manifest(configs):
    for cfg in configs:
        if cfg.schema == "manifest" and cfg.rel_dir == "":
            return cfg
    return None


def _module_groups(configs):
    groups = {}
    for cfg in configs:
        if cfg.is_module_part:
            groups.setdefault(cfg.rel_dir, []).append(cfg)
    return groups


def _resolve_profile(profiles, name):
    """Resolve a profile's modules (inherited first, deduped, order kept)."""
    chain = []
    seen = {}
    node = name
    while node is not None:
        if node in seen:
            cycle = chain[seen[node]:] + [node]
            raise ProfileError({"error": "circular_inheritance", "cycle": cycle})
        seen[node] = len(chain)
        chain.append(node)
        node = profiles[node].get("extends")
    out = []
    for prof in reversed(chain):
        for m in profiles[prof]["modules"]:
            if m not in out:
                out.append(m)
    return out


def _check_profile(name, resolved, known):
    missing = sorted({m for m in resolved if m not in known})
    if missing:
        raise ProfileError(
            {"error": "invalid_profile", "profile": name, "missing_modules": missing}
        )


def list_profiles(base):
    configs = discover(base)
    report = validate_all(configs)
    if not report["valid"]:
        raise PlanError("validation_failed", report)
    manifest = _root_manifest(configs)
    if manifest is None:
        return {"profiles": []}
    profiles = manifest.data["profiles"]
    resolved = {n: _resolve_profile(profiles, n) for n in sorted(profiles)}
    known = set(_module_groups(configs))
    for n in sorted(resolved):
        _check_profile(n, resolved[n], known)
    return {"profiles": [{"name": n, "modules": sorted(resolved[n])} for n in sorted(resolved)]}


def build_plan(base, os_filter, module_filter, os_version=None, profile=None):
    if os_version is not None and os_version not in OS_VERSIONS:
        raise PlanError("unknown_os_version", f"unknown version '{os_version}'")
    configs = discover(base)
    report = validate_all(configs)
    if not report["valid"]:
        raise PlanError("validation_failed", report)
    if not configs:
        raise PlanError("no_configs", f"no rig config files found in '{base}'")
    groups = _module_groups(configs)
    all_deps = {
        name: {d for c in cfgs for d in (c.data.get("depends_on") or [])}
        for name, cfgs in groups.items()
    }
    wanted = set(module_filter) if module_filter is not None else None
    rank = None
    if profile is not None:
        manifest = _root_manifest(configs)
        if manifest is None:
            raise PlanError("no_manifest", "no manifest found but --profile was specified")
        profiles = manifest.data["profiles"]
        if profile not in profiles:
            raise PlanError("unknown_profile", f"unknown profile '{profile}'")
        all_resolved = {n: _resolve_profile(profiles, n) for n in sorted(profiles)}
        for n in sorted(all_resolved):
            _check_profile(n, all_resolved[n], set(groups))
        resolved = all_resolved[profile]
        selected = [m for m in resolved if wanted is None or m in wanted]
        i = 0
        while i < len(selected):
            for d in sorted(all_deps.get(selected[i], ())):
                if d in groups and d not in selected:
                    selected.append(d)
            i += 1
        wanted = set(selected)
        rank = {m: i for i, m in enumerate(selected)}
    out = []
    deps = {}
    for name in sorted(groups):
        if wanted is not None and name not in wanted:
            continue
        cfgs = groups[name]
        mod = next((c for c in cfgs if c.schema == "module"), None)
        prefs = [c for c in cfgs if c.schema == "preferences"]
        dock = next((c for c in cfgs if c.schema == "dock"), None)
        envs = [c for c in cfgs if c.schema == "environments"]
        if mod is not None:
            osd = mod.data.get("os")
            if os_filter is not None and isinstance(osd, dict) and osd.get("name") != os_filter:
                continue
        include_dock = dock is not None and (os_filter is None or os_filter == "macos")
        if mod is None and not prefs and not include_dock and not envs:
            continue
        module_dir = os.path.join(base, *name.split("/"))
        if mod is not None:
            entry = plan_module(name, module_dir, mod.data)
        else:
            entry = {"name": name, "actions": []}
        for pc in prefs:
            for pe in pc.data.get("preferences") or []:
                if pe.get("enabled", True) is False:
                    continue
                if not _pref_in_range(pe, os_version):
                    continue
                entry["actions"].append(_pref_action(pe))
        if include_dock:
            entry["actions"].append({"type": "configure_dock", "items": list(dock.data["items"])})
        for ec in envs:
            entry["actions"].extend(_env_actions(ec.data))
        deps[name] = all_deps[name]
        out.append(entry)
    out = _order_modules(out, deps, rank)
    conflicts = _find_conflicts(out)
    if conflicts:
        raise ConflictError(conflicts)
    return {"modules": out}


# --------------------------------------------------------------------------
# Build (standalone installer packages)
# --------------------------------------------------------------------------

INSTALLER_NAME = "install.sh"

INSTALLER_HEADER = """#!/usr/bin/env bash
# Generated by rig: standalone installer.
set -e
DRY_RUN=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
  esac
done
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

rig_step() {
  local line="$1"
  shift
  if [ "$DRY_RUN" = "1" ]; then
    printf '%s\\n' "$line"
  else
    "$@"
  fi
}

rig_sudo() {
  if [ "$(id -u)" = "0" ]; then
    "$@"
  else
    sudo "$@"
  fi
}
"""


def _leaf_profiles(profiles):
    parents = {p.get("extends") for p in profiles.values() if p.get("extends")}
    return sorted(n for n in profiles if n not in parents)


def _pkg_rel(base, module, source):
    rel = os.path.relpath(source, base)
    if rel.startswith(".." + os.sep) or rel == ".." or os.path.isabs(rel):
        rel = os.path.join(module, os.path.basename(source))
    return rel.replace(os.sep, "/")


def _q(s):
    import shlex
    return shlex.quote(str(s))


def _pkg_cmd(mgr, name, app=False):
    if mgr == "brew":
        return f"brew install {'--cask ' if app else ''}{_q(name)}"
    if mgr == "apt":
        return f"rig_sudo apt-get install -y {_q(name)}"
    if mgr == "yum":
        return f"rig_sudo yum install -y {_q(name)}"
    return f"{_q(mgr)} install {_q(name)}"


def _runtime_cmd(mgr, lang, version):
    if mgr == "pyenv":
        return (f'if [ ! -d "${{PYENV_ROOT:-$HOME/.pyenv}}/versions/"{_q(version)} ]; then\n'
                f'    pyenv install {_q(version)}\n  fi')
    if mgr in ("rbenv", "nodenv", "goenv"):
        return f"{mgr} install -s {_q(version)}"
    if mgr == "asdf":
        return (f"(asdf plugin add {_q(lang)} || true)\n"
                f"  asdf install {_q(lang)} {_q(version)}")
    if mgr == "jenv":
        return f"jenv add \"$(/usr/libexec/java_home -v {_q(version)} 2>/dev/null || echo {_q(version)})\""
    return f"{_q(mgr)} install {_q(version)}"


def _plugin_cmd(mgr, plugin):
    if mgr == "pyenv":
        return (f'rig_pyenv_root="${{PYENV_ROOT:-$HOME/.pyenv}}"\n'
                f'  if [ ! -d "$rig_pyenv_root/plugins/"{_q(plugin)} ]; then\n'
                f'    mkdir -p "$rig_pyenv_root/plugins"\n'
                f'    git clone https://github.com/pyenv/{_q(plugin)}.git '
                f'"$rig_pyenv_root/plugins/"{_q(plugin)}\n  fi')
    if mgr == "asdf":
        return f"asdf plugin add {_q(plugin)} || true"
    return f"{_q(mgr)} plugin add {_q(plugin)}"


def _venv_cmd(a):
    mgr, plugin = a["manager"], a["plugin"]
    if mgr == "pyenv":
        return f"pyenv virtualenv {_q(a['version'])} {_q(a['name'])}"
    if mgr == "asdf":
        short = plugin[len("asdf-"):] if plugin.startswith("asdf-") else plugin
        return f"asdf {_q(short)} create {_q(a['version'])} {_q(a['name'])}"
    return f"{_q(mgr)} {_q(plugin)} {_q(a['version'])} {_q(a['name'])}"


def _action_script(a, rel):
    """Return (dry-run line, bash body) for one plan action."""
    t = a["type"]
    if t == "install_package":
        return (f"[rig] install_package {a['manager']} {a['package']}",
                _pkg_cmd(a["manager"], a["package"]))
    if t == "install_application":
        return (f"[rig] install_application {a['manager']} {a['application']}",
                _pkg_cmd(a["manager"], a["application"], app=True))
    if t in ("link", "copy"):
        sudo = "rig_sudo " if a.get("elevated") else ""
        dest = _q(a["destination"])
        src = f'"$SCRIPT_DIR/"{_q(rel)}'
        op = f"ln -sfn {src} {dest}" if t == "link" else f"cp -f {src} {dest}"
        body = (f'{sudo}mkdir -p "$(dirname {dest})"\n'
                f"  {sudo}rm -f {dest} 2>/dev/null || true\n  {sudo}{op}")
        return (f"[rig] {t} {rel} {a['destination']}", body)
    if t == "run":
        sudo = "rig_sudo " if a.get("elevated") else ""
        src = f'"$SCRIPT_DIR/"{_q(rel)}'
        body = (f"if [ -x {src} ]; then\n    {sudo}{src}\n  else\n"
                f"    {sudo}bash {src}\n  fi")
        return (f"[rig] run {rel}", body)
    if t == "set_preference":
        apply = a["apply_command"]
        if "check_command" in a and "expected_state" in a:
            body = (f"rig_current=\"$( ( {a['check_command']} ) 2>/dev/null || true)\"\n"
                    f"  if [ \"$rig_current\" != {_q(a['expected_state'])} ]; then\n"
                    f"    {apply}\n  fi")
        else:
            body = apply
        return (f"[rig] set_preference {a['name']}", body)
    if t == "configure_dock":
        items = a["items"]
        lines = ["dockutil --remove all --no-restart"]
        for it in items:
            lines.append(f'dockutil --add "/Applications/"{_q(it)}".app" --no-restart || '
                         f"dockutil --add {_q(it)} --no-restart")
        lines.append("killall Dock || true")
        return (f"[rig] configure_dock {len(items)} items", "\n  ".join(lines))
    if t == "install_runtime":
        return (f"[rig] install_runtime {a['manager']} {a['language']} {a['version']}",
                _runtime_cmd(a["manager"], a["language"], a["version"]))
    if t == "install_plugin":
        return (f"[rig] install_plugin {a['manager']} {a['plugin']}",
                _plugin_cmd(a["manager"], a["plugin"]))
    if t == "create_virtual_env":
        return (f"[rig] create_virtual_env {a['manager']} {a['plugin']} {a['name']}",
                _venv_cmd(a))
    raise ValueError(f"unknown action type {t}")


def _render_installer(base, plan):
    parts = [INSTALLER_HEADER]
    files = {}
    n = 0
    for m in plan["modules"]:
        for a in m["actions"]:
            rel = None
            if a["type"] in ACTION_TYPES:
                rel = _pkg_rel(base, m["name"], a["source"])
                files[rel] = a["source"]
            line, body = _action_script(a, rel)
            n += 1
            parts.append(f"\nrig_action_{n}() {{\n  {body}\n}}\n"
                         f"rig_step {_q(line)} rig_action_{n}\n")
    return "".join(parts), files


def build(base, os_name, os_version, profile, output, release):
    import shutil
    import tarfile

    if os_name is None:
        raise PlanError("missing_flag", "--os is required for build")
    if profile is None:
        configs = discover(base)
        report = validate_all(configs)
        if not report["valid"]:
            raise PlanError("validation_failed", report)
        manifest = _root_manifest(configs)
        if manifest is not None:
            profiles = manifest.data["profiles"]
            known = set(_module_groups(configs))
            for n in sorted(profiles):
                _resolve_profile(profiles, n)
            names = _leaf_profiles(profiles)
            for n in names:
                _check_profile(n, _resolve_profile(profiles, n), known)
            targets = [(n, n) for n in names]
        else:
            targets = [("default", None)]
    else:
        targets = [(profile, profile)]

    # Plan everything before touching the filesystem.
    planned = []
    for label, prof in targets:
        plan = build_plan(base, os_name, None, os_version, prof)
        planned.append((label, plan))

    if output is None:
        output = "build"
    results = []
    for label, plan in sorted(planned, key=lambda x: x[0]):
        name = f"{label}-{os_name}"
        pkg = os.path.join(output, name)
        script, files = _render_installer(base, plan)
        if os.path.islink(pkg) or os.path.isfile(pkg):
            os.remove(pkg)
        elif os.path.isdir(pkg):
            shutil.rmtree(pkg)
        os.makedirs(pkg)
        for rel, src in files.items():
            dst = os.path.join(pkg, *rel.split("/"))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
        inst = os.path.join(pkg, INSTALLER_NAME)
        with open(inst, "w", encoding="utf-8") as fh:
            fh.write(script)
        os.chmod(inst, 0o755)
        entry = {
            "profile": label,
            "os": os_name,
            "directory": pkg,
            "modules": [m["name"] for m in plan["modules"]],
        }
        if release:
            archive = pkg + ".tar.gz"
            if os.path.isdir(archive):
                shutil.rmtree(archive)
            elif os.path.lexists(archive):
                os.remove(archive)
            with tarfile.open(archive, "w:gz") as tf:
                for entry_name in sorted(os.listdir(pkg)):
                    tf.add(os.path.join(pkg, entry_name), arcname=entry_name)
            entry["archive"] = archive
        results.append(entry)
    return {"packages": results}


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

    base = os.path.abspath(args.dir)
    if args.command == "validate":
        report = validate_all(discover(base))
        print(json.dumps(report))
        return 0 if report["valid"] else 1

    try:
        if args.command == "list-profiles":
            plan = list_profiles(base)
        elif args.command == "build":
            plan = build(base, args.os_name, args.os_version, args.profile,
                         args.output, args.release)
        else:
            plan = build_plan(base, args.os_name, args.modules, args.os_version, args.profile)
    except (DependencyError, ProfileError) as err:
        print(json.dumps(err.payload), file=sys.stderr)
        return 1
    except ConflictError as err:
        print(json.dumps({"error": "conflict", "conflicts": err.conflicts}), file=sys.stderr)
        return 1
    except PlanError as err:
        print(json.dumps({"error": err.kind, "details": err.details}), file=sys.stderr)
        return 1
    print(json.dumps(plan))
    return 0


if __name__ == "__main__":
    sys.exit(main())
