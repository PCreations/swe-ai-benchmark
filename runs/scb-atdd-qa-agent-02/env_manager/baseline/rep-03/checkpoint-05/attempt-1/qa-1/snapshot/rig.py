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
KNOWN_SCHEMAS = ("module", "preferences", "dock", "environments", "manifest")
VALUE_TYPES = ("bool", "int", "string", "float")
OS_VERSIONS = ("yosemite", "el_capitan", "sierra", "high_sierra", "mojave",
               "catalina", "big_sur", "monterey", "ventura", "sonoma")


# --------------------------------------------------------------------------- #
# Discovery
# --------------------------------------------------------------------------- #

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
        if isinstance(self.data, dict):
            return self.data.get("schema")
        return None

    @property
    def is_module_schema(self):
        return self.schema == "module"


def parse_file(path):
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    if path.endswith(".json"):
        return json.loads(text)
    return yaml.safe_load(text)


def discover(root):
    configs = []
    if not os.path.isdir(root):
        return configs
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(filenames):
            if not name.lower().endswith(CONFIG_EXTS):
                continue
            abs_path = os.path.join(dirpath, name)
            if not os.path.isfile(abs_path):
                continue
            rel = os.path.relpath(abs_path, root).replace(os.sep, "/")
            try:
                data = parse_file(abs_path)
            except Exception as exc:  # parse/decoding errors
                msg = str(exc).strip().replace("\n", " ")
                configs.append(Config(rel, abs_path, parse_error="parse error: %s" % msg))
                continue
            if not isinstance(data, dict) or "version" not in data:
                continue
            configs.append(Config(rel, abs_path, data=data))
    configs.sort(key=lambda c: c.rel_path)
    return configs


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #

def _type_name(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "list"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _validate_string_list(errors, field, value):
    if not isinstance(value, list):
        errors.append("%s: must be a list" % field)
        return
    for i, item in enumerate(value):
        if not isinstance(item, str):
            errors.append("%s[%d]: must be a string" % (field, i))
        elif not item.strip():
            errors.append("%s[%d]: must be a non-empty string" % (field, i))


def validate_config(cfg):
    if cfg.parse_error is not None:
        cfg.errors.append(cfg.parse_error)
        return
    data = cfg.data
    errors = cfg.errors

    # 2. version
    version = data.get("version")
    if not isinstance(version, str):
        errors.append("version: must be a string")
    elif version != "1":
        errors.append("unsupported version '%s'" % version)

    # 3. schema
    if "schema" not in data:
        errors.append("schema: required")
        return
    schema = data["schema"]
    if not isinstance(schema, str):
        errors.append("schema: must be a string")
        return
    if schema not in KNOWN_SCHEMAS:
        errors.append("schema: unrecognized schema '%s'" % schema)
        return
    if "depends_on" in data:
        _validate_string_list(errors, "depends_on", data["depends_on"])
    if schema == "manifest":
        _validate_manifest(errors, data)
        if cfg.rel_dir:
            errors.append("manifest schema must be in the root directory, found in '%s'"
                          % cfg.rel_dir)
        return
    if schema == "environments":
        _validate_environments(errors, data)
        return
    if schema == "preferences":
        _validate_preferences(errors, data)
        return
    if schema == "dock":
        _validate_dock(errors, data)
        return

    # 4-8. os
    if "os" in data:
        os_block = data["os"]
        if not isinstance(os_block, dict):
            errors.append("os: must be an object")
        else:
            if "name" not in os_block:
                errors.append("os.name: required")
            else:
                name = os_block["name"]
                if not isinstance(name, str):
                    errors.append("os.name: must be a string")
                elif name not in OS_NAMES:
                    errors.append("os.name: unsupported value '%s' (expected one of: %s)"
                                  % (name, ", ".join(OS_NAMES)))

            needs_pm = "packages" in os_block or "applications" in os_block
            if "package_manager" in os_block:
                pm = os_block["package_manager"]
                if not isinstance(pm, str):
                    errors.append("os.package_manager: must be a string")
                elif pm not in PACKAGE_MANAGERS:
                    errors.append(
                        "os.package_manager: unsupported value '%s' (expected one of: %s)"
                        % (pm, ", ".join(PACKAGE_MANAGERS)))
            elif needs_pm:
                errors.append(
                    "os.package_manager: required when packages or applications are present")

            if "packages" in os_block:
                _validate_string_list(errors, "os.packages", os_block["packages"])
            if "applications" in os_block:
                _validate_string_list(errors, "os.applications", os_block["applications"])

    # 9-13. actions
    if "actions" in data:
        actions = data["actions"]
        if not isinstance(actions, list):
            errors.append("actions: must be a list")
        else:
            for i, action in enumerate(actions):
                prefix = "actions[%d]" % i
                if not isinstance(action, dict):
                    errors.append("%s: must be an object" % prefix)
                    continue
                _validate_action(errors, prefix, action)


def _validate_preferences(errors, data):
    if "preferences" not in data:
        errors.append("preferences: required")
        return
    prefs = data["preferences"]
    if not isinstance(prefs, list):
        errors.append("preferences: must be a list")
        return
    for i, pref in enumerate(prefs):
        prefix = "preferences[%d]" % i
        if not isinstance(pref, dict):
            errors.append("%s: must be an object" % prefix)
            continue
        for field in ("name", "domain", "key"):
            if field not in pref:
                errors.append("%s.%s: required" % (prefix, field))
            elif not isinstance(pref[field], str):
                errors.append("%s.%s: must be a string" % (prefix, field))
            elif not pref[field].strip():
                errors.append("%s.%s: must be a non-empty string" % (prefix, field))
        if "value" not in pref:
            errors.append("%s.value: required" % prefix)
        if "value_type" not in pref:
            errors.append("%s.value_type: required" % prefix)
        elif not isinstance(pref["value_type"], str) or pref["value_type"] not in VALUE_TYPES:
            errors.append("%s.value_type: must be 'bool', 'int', 'string', or 'float', got '%s'"
                          % (prefix, pref["value_type"]))
        if "apply_command" not in pref:
            errors.append("%s.apply_command: required" % prefix)
        elif not isinstance(pref["apply_command"], str):
            errors.append("%s.apply_command: must be a string" % prefix)
        elif not pref["apply_command"].strip():
            errors.append("%s.apply_command: must be a non-empty string" % prefix)
        if ("check_command" in pref and pref["check_command"] is not None
                and not isinstance(pref["check_command"], str)):
            errors.append("%s.check_command: must be a string" % prefix)
        versions_ok = True
        for field in ("min_version", "max_version"):
            if field in pref and pref[field] is not None:
                v = pref[field]
                if not isinstance(v, str) or v not in OS_VERSIONS:
                    errors.append("%s.%s: unknown version '%s'" % (prefix, field, v))
                    versions_ok = False
        if (versions_ok and pref.get("min_version") is not None
                and pref.get("max_version") is not None):
            if OS_VERSIONS.index(pref["min_version"]) > OS_VERSIONS.index(pref["max_version"]):
                errors.append("%s: min_version '%s' is later than max_version '%s'"
                              % (prefix, pref["min_version"], pref["max_version"]))
        if "enabled" in pref and not isinstance(pref["enabled"], bool):
            errors.append("%s.enabled: must be a boolean" % prefix)


def _check_nonempty_str(errors, obj, field, prefix):
    if field not in obj:
        errors.append("%s.%s: required" % (prefix, field))
        return False
    val = obj[field]
    if not isinstance(val, str):
        errors.append("%s.%s: must be a string" % (prefix, field))
        return False
    if not val.strip():
        errors.append("%s.%s: must be a non-empty string" % (prefix, field))
        return False
    return True


def _validate_environments(errors, data):
    if "environments" not in data:
        errors.append("environments: required")
        return
    envs = data["environments"]
    if not isinstance(envs, list) or not envs:
        errors.append("environments: must be a non-empty list")
        return
    for i, env in enumerate(envs):
        prefix = "environments[%d]" % i
        if not isinstance(env, dict):
            errors.append("%s: must be an object" % prefix)
            continue
        _check_nonempty_str(errors, env, "language", prefix)
        versions = []
        if "versions" not in env:
            errors.append("%s.versions: required" % prefix)
        elif not isinstance(env["versions"], list) or not env["versions"]:
            errors.append("%s.versions: must be a non-empty list" % prefix)
        else:
            for j, v in enumerate(env["versions"]):
                if not isinstance(v, str):
                    errors.append("%s.versions[%d]: must be a string" % (prefix, j))
                elif not v.strip():
                    errors.append("%s.versions[%d]: must be a non-empty string" % (prefix, j))
                else:
                    versions.append(v)
        if "manager" not in env:
            errors.append("%s.manager: required" % prefix)
            continue
        mgr = env["manager"]
        mprefix = prefix + ".manager"
        if not isinstance(mgr, dict):
            errors.append("%s: must be an object" % mprefix)
            continue
        _check_nonempty_str(errors, mgr, "name", mprefix)
        if mgr.get("plugins") is None:
            continue
        plugins = mgr["plugins"]
        if not isinstance(plugins, list):
            errors.append("%s.plugins: must be a list" % mprefix)
            continue
        for m, plugin in enumerate(plugins):
            pprefix = "%s.plugins[%d]" % (mprefix, m)
            if not isinstance(plugin, dict):
                errors.append("%s: must be an object" % pprefix)
                continue
            _check_nonempty_str(errors, plugin, "name", pprefix)
            if plugin.get("virtual_environments") is None:
                continue
            venvs = plugin["virtual_environments"]
            if not isinstance(venvs, list):
                errors.append("%s.virtual_environments: must be a list" % pprefix)
                continue
            for k, venv in enumerate(venvs):
                vprefix = "%s.virtual_environments[%d]" % (pprefix, k)
                if not isinstance(venv, dict):
                    errors.append("%s: must be an object" % vprefix)
                    continue
                if "version" not in venv:
                    errors.append("%s.version: required" % vprefix)
                elif not isinstance(venv["version"], str):
                    errors.append("%s.version: must be a string" % vprefix)
                elif venv["version"] not in versions:
                    errors.append("%s.version: '%s' is not in the environment's versions list"
                                  % (vprefix, venv["version"]))
                _check_nonempty_str(errors, venv, "name", vprefix)


def _validate_manifest(errors, data):
    if "profiles" not in data:
        errors.append("profiles: required")
        return
    profiles = data["profiles"]
    if not isinstance(profiles, dict) or not profiles:
        errors.append("profiles: must be a non-empty object")
        return
    for name, prof in profiles.items():
        prefix = "profiles.%s" % name
        if not isinstance(prof, dict):
            errors.append("%s: must be an object" % prefix)
            continue
        if "modules" not in prof:
            errors.append("%s.modules: required" % prefix)
        elif not isinstance(prof["modules"], list) or not prof["modules"]:
            errors.append("%s.modules: must be a non-empty list" % prefix)
        else:
            for i, item in enumerate(prof["modules"]):
                if not isinstance(item, str) or not item.strip():
                    errors.append("%s.modules[%d]: must be a non-empty string" % (prefix, i))
        if "extends" in prof:
            ext = prof["extends"]
            if not isinstance(ext, str) or ext not in profiles:
                errors.append("%s.extends: unknown profile '%s'" % (prefix, ext))


def _validate_dock(errors, data):
    if data.get("os") != "macos":
        errors.append("dock: 'os' is required and must be 'macos'")
    items = data.get("items")
    if (not isinstance(items, list) or not items
            or not all(isinstance(it, str) for it in items)):
        errors.append("dock.items: must be a non-empty list of strings")


def _validate_action(errors, prefix, action):
    atype = None
    if "type" not in action:
        errors.append("%s.type: required" % prefix)
    elif not isinstance(action["type"], str):
        errors.append("%s.type: must be a string" % prefix)
    elif action["type"] not in ACTION_TYPES:
        errors.append("%s.type: unsupported value '%s' (expected one of: %s)"
                      % (prefix, action["type"], ", ".join(ACTION_TYPES)))
    else:
        atype = action["type"]

    wildcard = False
    if "source" not in action:
        errors.append("%s.source: required" % prefix)
    elif not isinstance(action["source"], str):
        errors.append("%s.source: must be a string" % prefix)
    elif not action["source"].strip():
        errors.append("%s.source: must be a non-empty string" % prefix)
    elif action["source"] == "*":
        wildcard = True
    elif action["source"].startswith("/"):
        errors.append("%s.source: must be module-relative (must not start with '/')" % prefix)

    if "destination" not in action or (atype == "run" and action.get("destination") is None):
        if atype in ("link", "copy"):
            errors.append("%s.destination: required" % prefix)
    else:
        dest = action["destination"]
        if not isinstance(dest, str):
            errors.append("%s.destination: must be a string" % prefix)
        elif not (dest.startswith("/") or dest.startswith("~")):
            errors.append("%s.destination: must be absolute or start with '~'" % prefix)
        elif wildcard and not dest.endswith("/"):
            errors.append("%s.destination: must end with '/' for wildcard source" % prefix)

    for flag in ("hidden", "elevated"):
        if flag in action and not isinstance(action[flag], bool):
            errors.append("%s.%s: must be a boolean" % (prefix, flag))


def validate_all(configs):
    for cfg in configs:
        validate_config(cfg)

    # 14. duplicate module schema check (per directory)
    by_dir = {}
    for cfg in configs:
        if cfg.is_module_schema:
            by_dir.setdefault(cfg.rel_dir, []).append(cfg)
    for rel_dir, group in by_dir.items():
        if len(group) > 1:
            name = rel_dir if rel_dir else "."
            for cfg in group:
                cfg.errors.append("duplicate 'module' schema in '%s'" % name)

    docks = [cfg for cfg in configs if cfg.schema == "dock"]
    if len(docks) > 1:
        for cfg in docks:
            cfg.errors.append("multiple 'dock' schemas found — only one is allowed")

    manifests = [cfg for cfg in configs if cfg.schema == "manifest" and not cfg.rel_dir]
    if len(manifests) > 1:
        for cfg in manifests:
            cfg.errors.append("multiple 'manifest' schemas found — only one is allowed")

    files = []
    all_valid = True
    for cfg in configs:
        entry = {"path": cfg.rel_path, "valid": not cfg.errors}
        if cfg.errors:
            entry["errors"] = list(cfg.errors)
            all_valid = False
        files.append(entry)
    return {"valid": all_valid, "files": files}


# --------------------------------------------------------------------------- #
# Planning
# --------------------------------------------------------------------------- #

class PlanError(Exception):
    def __init__(self, kind, details):
        super().__init__(kind)
        self.kind = kind
        self.details = details


def expand_home(path):
    if path.startswith("~"):
        home = os.environ.get("HOME") or os.path.expanduser("~")
        rest = path[1:]
        if rest and not rest.startswith("/"):
            # "~user" style: fall back to standard expansion
            return os.path.expanduser(path)
        return home.rstrip("/") + rest if rest else home
    return path


def apply_hidden(dest):
    head, tail = os.path.split(dest)
    if tail and not tail.startswith("."):
        tail = "." + tail
    return os.path.join(head, tail) if head else tail


def wildcard_matches(module_dir):
    out = []
    try:
        names = os.listdir(module_dir)
    except OSError:
        return out
    for name in sorted(names):
        if name.startswith("."):
            continue
        if name.lower().endswith(CONFIG_EXTS):
            continue
        if not os.path.isfile(os.path.join(module_dir, name)):
            continue
        out.append(name)
    return out


def file_action(atype, source, dest, elevated):
    act = {"type": atype, "source": source}
    if atype != "run":
        act["destination"] = dest
    act["elevated"] = elevated
    return act


def pref_in_range(pref, os_version):
    if os_version is None:
        return True
    idx = OS_VERSIONS.index(os_version)
    lo = pref.get("min_version")
    hi = pref.get("max_version")
    lo_i = OS_VERSIONS.index(lo) if lo is not None else 0
    hi_i = OS_VERSIONS.index(hi) if hi is not None else len(OS_VERSIONS) - 1
    return lo_i <= idx <= hi_i


def build_preference_actions(pref_cfgs, os_version):
    actions = []
    for cfg in pref_cfgs:
        for pref in cfg.data.get("preferences") or []:
            if pref.get("enabled", True) is False:
                continue
            if not pref_in_range(pref, os_version):
                continue
            act = {
                "type": "set_preference",
                "name": pref["name"],
                "domain": pref["domain"],
                "key": pref["key"],
                "value": pref["value"],
                "value_type": pref["value_type"],
                "apply_command": pref["apply_command"],
            }
            if pref.get("check_command") is not None:
                act["check_command"] = pref["check_command"]
                if pref.get("expected_state") is not None:
                    act["expected_state"] = pref["expected_state"]
            actions.append(act)
    return actions


def build_module(name, module_dir, data):
    actions = []
    if data is None:
        return {"name": name, "actions": actions}
    os_block = data.get("os") or {}
    pm = os_block.get("package_manager")
    for pkg in sorted(os_block.get("packages") or []):
        actions.append({"type": "install_package", "manager": pm, "package": pkg})
    for app in sorted(os_block.get("applications") or []):
        actions.append({"type": "install_application", "manager": pm, "application": app})

    for action in data.get("actions") or []:
        atype = action["type"]
        source = action["source"]
        hidden = action.get("hidden", False)
        elevated = action.get("elevated", False)
        dest_raw = action.get("destination") if atype != "run" else None

        if source == "*":
            for fname in wildcard_matches(module_dir):
                src = os.path.join(module_dir, fname)
                dest = None
                if dest_raw is not None:
                    target = ("." + fname) if (hidden and not fname.startswith(".")) else fname
                    dest = os.path.normpath(expand_home(dest_raw) + target)
                actions.append(file_action(atype, src, dest, elevated))
            continue

        src = os.path.normpath(os.path.join(module_dir, source))
        if not os.path.exists(src):
            raise PlanError(
                "file_not_found",
                "module '%s': missing source file '%s'" % (name, source))
        dest = None
        if dest_raw is not None:
            dest = os.path.normpath(expand_home(dest_raw))
            if hidden:
                dest = apply_hidden(dest)
        actions.append(file_action(atype, src, dest, elevated))
    return {"name": name, "actions": actions}


def build_environment_actions(env_cfgs):
    actions = []
    for cfg in env_cfgs:
        for env in cfg.data.get("environments") or []:
            lang = env["language"]
            mgr = env["manager"]
            mname = mgr["name"]
            for v in env["versions"]:
                actions.append({"type": "install_runtime", "language": lang,
                                "version": v, "manager": mname})
            plugins = mgr.get("plugins") or []
            for plugin in plugins:
                actions.append({"type": "install_plugin", "manager": mname,
                                "plugin": plugin["name"]})
            for plugin in plugins:
                for venv in plugin.get("virtual_environments") or []:
                    actions.append({"type": "create_virtual_env", "language": lang,
                                    "manager": mname, "plugin": plugin["name"],
                                    "version": venv["version"], "name": venv["name"]})
    return actions


class DependencyError(Exception):
    def __init__(self, payload):
        super().__init__(payload["error"])
        self.payload = payload


def order_modules(names, deps, rank=None):
    """Topologically order module names; ties broken alphabetically or by rank."""
    import heapq
    names = set(names)
    if rank is not None:
        order = _order_ranked(names, deps, rank)
        if order is not None:
            return order
    for name in sorted(names):
        for dep in sorted(deps.get(name, ())):
            if dep not in names:
                raise DependencyError({"error": "missing_dependency",
                                       "module": name, "missing": dep})
    indeg = {n: len(deps.get(n, ())) for n in names}
    dependents = {n: [] for n in names}
    for n in names:
        for d in deps.get(n, ()):
            dependents[d].append(n)
    heap = [n for n in names if indeg[n] == 0]
    heapq.heapify(heap)
    order = []
    while heap:
        n = heapq.heappop(heap)
        order.append(n)
        for m in dependents[n]:
            indeg[m] -= 1
            if indeg[m] == 0:
                heapq.heappush(heap, m)
    if len(order) != len(names):
        remaining = names - set(order)
        raise DependencyError({"error": "circular_dependency",
                               "cycle": find_cycle(remaining, deps)})
    return order


def _order_ranked(names, deps, rank):
    import heapq
    for name in names:
        for dep in deps.get(name, ()):
            if dep not in names:
                return None  # fall back to default path for error reporting
    key = lambda n: (rank.get(n, len(rank)), n)
    indeg = {n: len(deps.get(n, ())) for n in names}
    dependents = {n: [] for n in names}
    for n in names:
        for d in deps.get(n, ()):
            dependents[d].append(n)
    heap = [key(n) for n in names if indeg[n] == 0]
    heapq.heapify(heap)
    order = []
    while heap:
        _, n = heapq.heappop(heap)
        order.append(n)
        for m in dependents[n]:
            indeg[m] -= 1
            if indeg[m] == 0:
                heapq.heappush(heap, key(m))
    if len(order) != len(names):
        return None
    return order


def find_cycle(nodes, deps):
    # Every unordered node keeps at least one unordered dependency, so walking
    # dependencies within the remaining set must eventually revisit a node.
    start = min(nodes)
    path = [start]
    pos = {start: 0}
    cur = start
    while True:
        nxt = min(d for d in deps[cur] if d in nodes)
        if nxt in pos:
            return path[pos[nxt]:] + [nxt]
        pos[nxt] = len(path)
        path.append(nxt)
        cur = nxt


class ConflictError(Exception):
    def __init__(self, conflicts):
        super().__init__("conflict")
        self.conflicts = conflicts


def detect_conflicts(modules):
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
    return conflicts


class ProfileError(Exception):
    def __init__(self, payload):
        super().__init__(payload["error"])
        self.payload = payload


def find_manifest(configs):
    for cfg in configs:
        if cfg.schema == "manifest" and not cfg.rel_dir:
            return cfg
    return None


def resolve_profiles(manifest, known_modules):
    """Resolve every profile to an ordered, deduplicated module list."""
    profiles = manifest.data["profiles"]
    for start in sorted(profiles):
        path = [start]
        pos = {start: 0}
        cur = start
        while True:
            nxt = profiles[cur].get("extends")
            if nxt is None:
                break
            if nxt in pos:
                raise ProfileError({"error": "circular_inheritance",
                                    "cycle": path[pos[nxt]:] + [nxt]})
            pos[nxt] = len(path)
            path.append(nxt)
            cur = nxt

    resolved = {}

    def resolve(name):
        if name in resolved:
            return resolved[name]
        prof = profiles[name]
        out = []
        parent = prof.get("extends")
        if parent is not None:
            out.extend(resolve(parent))
        for m in prof["modules"]:
            if m not in out:
                out.append(m)
        resolved[name] = out
        return out

    for name in sorted(profiles):
        resolve(name)
    for name in sorted(profiles):
        missing = sorted(set(m for m in resolved[name] if m not in known_modules))
        if missing:
            raise ProfileError({"error": "invalid_profile", "profile": name,
                                "missing_modules": missing})
    return resolved


def collect_dirs(configs):
    # dir -> {"module": cfg, "prefs": [cfg...], "dock": cfg}
    dirs = {}
    for cfg in configs:
        if not cfg.rel_dir:
            continue
        schema = cfg.schema
        if schema not in KNOWN_SCHEMAS or schema == "manifest":
            continue
        entry = dirs.setdefault(cfg.rel_dir, {"module": None, "prefs": [], "dock": None,
                                              "envs": [], "deps": set()})
        deps = cfg.data.get("depends_on")
        if isinstance(deps, list):
            entry["deps"].update(deps)
        if schema == "environments":
            entry["envs"].append(cfg)
        elif schema == "module":
            entry["module"] = cfg
        elif schema == "preferences":
            entry["prefs"].append(cfg)
        elif schema == "dock":
            entry["dock"] = cfg
    return dirs


def list_profiles(root):
    configs = discover(root)
    report = validate_all(configs)
    if not report["valid"]:
        raise PlanError("validation_failed", report)
    manifest = find_manifest(configs)
    if manifest is None:
        return {"profiles": []}
    resolved = resolve_profiles(manifest, collect_dirs(configs))
    return {"profiles": [{"name": n, "modules": sorted(resolved[n])}
                         for n in sorted(resolved)]}


def make_plan(root, os_filter=None, module_filter=None, os_version=None, profile=None):
    if os_version is not None and os_version not in OS_VERSIONS:
        raise PlanError("unknown_os_version", "unknown version '%s'" % os_version)
    configs = discover(root)
    report = validate_all(configs)
    if not report["valid"]:
        raise PlanError("validation_failed", report)
    if not configs:
        raise PlanError("no_configs", "no valid rig config files discovered in '%s'" % root)

    root_abs = os.path.abspath(root)
    dirs = collect_dirs(configs)

    profile_order = None
    if profile is not None:
        manifest = find_manifest(configs)
        if manifest is None:
            raise PlanError("no_manifest", "no manifest found but --profile was specified")
        if profile not in manifest.data["profiles"]:
            raise PlanError("unknown_profile", "unknown profile '%s'" % profile)
        resolved = resolve_profiles(manifest, dirs)
        selected = list(resolved[profile])
        if module_filter is not None:
            selected = [m for m in selected if m in module_filter]
        # auto-include dependencies (transitively)
        profile_order = list(selected)
        i = 0
        while i < len(profile_order):
            entry = dirs.get(profile_order[i])
            i += 1
            if entry is None:
                continue
            for dep in sorted(entry["deps"]):
                if dep not in profile_order and dep in dirs:
                    profile_order.append(dep)
        module_filter = set(profile_order)

    dock_allowed = os_filter is None or os_filter == "macos"
    result = []
    for name in sorted(dirs):
        entry = dirs[name]
        if module_filter is not None and name not in module_filter:
            continue
        mod_cfg = entry["module"]
        if mod_cfg is not None and os_filter is not None:
            os_block = mod_cfg.data.get("os")
            if isinstance(os_block, dict) and os_block.get("name") != os_filter:
                continue
        include_dock = entry["dock"] is not None and dock_allowed
        if (mod_cfg is None and not entry["prefs"] and not include_dock
                and not entry["envs"]):
            continue
        module_dir = os.path.join(root_abs, *name.split("/"))
        mod = build_module(name, module_dir, mod_cfg.data if mod_cfg else None)
        mod["actions"].extend(build_preference_actions(entry["prefs"], os_version))
        if include_dock:
            mod["actions"].append(
                {"type": "configure_dock", "items": list(entry["dock"].data["items"])})
        mod["actions"].extend(build_environment_actions(entry["envs"]))
        result.append(mod)

    by_name = {m["name"]: m for m in result}
    dep_map = {n: dirs[n]["deps"] for n in by_name}
    rank = None
    if profile_order is not None:
        rank = {n: i for i, n in enumerate(profile_order)}
    result = [by_name[n] for n in order_modules(by_name, dep_map, rank)]

    conflicts = detect_conflicts(result)
    if conflicts:
        raise ConflictError(conflicts)
    return {"modules": result}


# --------------------------------------------------------------------------- #
# Build
# --------------------------------------------------------------------------- #

INSTALLER_NAME = "install.sh"

INSTALLER_HEADER = r'''#!/usr/bin/env bash
# Generated by rig: standalone installer for profile '%(profile)s' (os: %(os)s).
set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
cd "$SCRIPT_DIR" || exit 1

DRY_RUN=0
for arg in "$@"; do
  case "$arg" in
    --dry-run|-n) DRY_RUN=1 ;;
    -h|--help) echo "usage: $0 [--dry-run]"; exit 0 ;;
    *) echo "unknown argument: $arg" >&2; exit 2 ;;
  esac
done

STATUS=0

if [ "$(id -u)" -eq 0 ]; then SUDO=""; else SUDO="sudo"; fi

_elev() {
  # _elev <elevated:0|1> cmd...
  local elevated="$1"; shift
  if [ "$elevated" = "1" ] && [ -n "$SUDO" ]; then
    "$SUDO" "$@"
  else
    "$@"
  fi
}

_fail() {
  echo "[rig] error: $*" >&2
  STATUS=1
}

rig_install_package() {
  local manager="$1" pkg="$2"
  case "$manager" in
    brew) brew install "$pkg" ;;
    apt)  _elev 1 apt-get install -y "$pkg" ;;
    yum)  _elev 1 yum install -y "$pkg" ;;
    *)    "$manager" install "$pkg" ;;
  esac || _fail "install_package $manager $pkg"
}

rig_install_application() {
  local manager="$1" app="$2"
  case "$manager" in
    brew) brew install --cask "$app" ;;
    apt)  _elev 1 apt-get install -y "$app" ;;
    yum)  _elev 1 yum install -y "$app" ;;
    *)    "$manager" install "$app" ;;
  esac || _fail "install_application $manager $app"
}

rig_link() {
  local src="$SCRIPT_DIR/$1" dest="$2" elevated="$3"
  _elev "$elevated" mkdir -p "$(dirname "$dest")" &&
    _elev "$elevated" ln -sfn "$src" "$dest" || _fail "link $1 $dest"
}

rig_copy() {
  local src="$SCRIPT_DIR/$1" dest="$2" elevated="$3"
  _elev "$elevated" mkdir -p "$(dirname "$dest")" || { _fail "copy $1 $dest"; return; }
  if [ -d "$src" ]; then
    _elev "$elevated" rm -rf "$dest" && _elev "$elevated" cp -R "$src" "$dest"
  else
    _elev "$elevated" cp -f "$src" "$dest"
  fi || _fail "copy $1 $dest"
}

rig_run() {
  local src="$SCRIPT_DIR/$1" elevated="$2"
  if [ -x "$src" ] && [ ! -d "$src" ]; then
    _elev "$elevated" "$src"
  else
    _elev "$elevated" bash "$src"
  fi || _fail "run $1"
}

rig_set_preference() {
  local name="$1" apply="$2" check="${3-}" expected="${4-}" has_check="${5-0}"
  if [ "$has_check" = "1" ]; then
    local current
    current="$(bash -c "$check" 2>/dev/null)"
    current="$(printf '%%s' "$current" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')"
    if [ "$current" = "$expected" ]; then
      return 0
    fi
  fi
  bash -c "$apply" || _fail "set_preference $name"
}

rig_configure_dock() {
  if command -v dockutil >/dev/null 2>&1; then
    dockutil --remove all --no-restart >/dev/null 2>&1
    local item
    for item in "$@"; do
      dockutil --add "$item" --no-restart >/dev/null 2>&1 || _fail "configure_dock $item"
    done
  else
    defaults write com.apple.dock persistent-apps -array
    local item
    for item in "$@"; do
      defaults write com.apple.dock persistent-apps -array-add \
        "<dict><key>tile-data</key><dict><key>file-data</key><dict><key>_CFURLString</key><string>$item</string><key>_CFURLStringType</key><integer>0</integer></dict></dict></dict>" \
        || _fail "configure_dock $item"
    done
  fi
  killall Dock >/dev/null 2>&1 || true
}

rig_install_runtime() {
  local manager="$1" language="$2" version="$3"
  case "$manager" in
    pyenv|rbenv|nodenv|goenv|jenv) "$manager" install -s "$version" ;;
    asdf)
      { asdf plugin list 2>/dev/null | grep -qx "$language" || asdf plugin add "$language"; } &&
        asdf install "$language" "$version" ;;
    mise|rtx) "$manager" install "$language@$version" ;;
    nvm) nvm install "$version" ;;
    rustup) rustup toolchain install "$version" ;;
    sdk) sdk install "$language" "$version" ;;
    *) "$manager" install "$version" ;;
  esac || _fail "install_runtime $manager $language $version"
}

_rig_env_root() {
  local manager="$1" var root
  var="$(printf '%%s' "$manager" | tr '[:lower:]' '[:upper:]')_ROOT"
  root="${!var:-}"
  if [ -z "$root" ]; then
    root="$("$manager" root 2>/dev/null)" || root=""
  fi
  [ -n "$root" ] || root="$HOME/.$manager"
  printf '%%s\n' "$root"
}

rig_install_plugin() {
  local manager="$1" plugin="$2"
  case "$manager" in
    pyenv|rbenv|nodenv|goenv)
      local root
      root="$(_rig_env_root "$manager")"
      if [ ! -d "$root/plugins/$plugin" ]; then
        local org="$manager"
        mkdir -p "$root/plugins" &&
          git clone "https://github.com/$org/$plugin.git" "$root/plugins/$plugin"
      fi ;;
    asdf)
      asdf plugin list 2>/dev/null | grep -qx "$plugin" || asdf plugin add "$plugin" ;;
    *) "$manager" plugin install "$plugin" ;;
  esac || _fail "install_plugin $manager $plugin"
}

rig_create_virtual_env() {
  local manager="$1" plugin="$2" name="$3" version="$4" language="$5"
  case "$manager" in
    pyenv)
      local root
      root="$(_rig_env_root pyenv)"
      if [ ! -d "$root/versions/$name" ]; then
        pyenv virtualenv "$version" "$name"
      fi ;;
    asdf)
      case "$plugin" in
        asdf-venv|venv) asdf venv create "$name" "$version" ;;
        *) asdf "${plugin#asdf-}" create "$name" "$version" ;;
      esac ;;
    *)
      case "$plugin" in
        *virtualenv*) "$manager" virtualenv "$version" "$name" ;;
        *) "$manager" "$plugin" create "$name" "$version" ;;
      esac ;;
  esac || _fail "create_virtual_env $manager $plugin $name"
}

'''


def _q(value):
    import shlex
    return shlex.quote("" if value is None else str(value))


def _state_str(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value)
    return str(value).strip()


def _dry_line(act, rel):
    t = act["type"]
    if t == "install_package":
        return "[rig] install_package %s %s" % (act["manager"], act["package"])
    if t == "install_application":
        return "[rig] install_application %s %s" % (act["manager"], act["application"])
    if t in ("link", "copy"):
        return "[rig] %s %s %s" % (t, rel, act["destination"])
    if t == "run":
        return "[rig] run %s" % rel
    if t == "set_preference":
        return "[rig] set_preference %s" % act["name"]
    if t == "configure_dock":
        return "[rig] configure_dock %d items" % len(act["items"])
    if t == "install_runtime":
        return "[rig] install_runtime %s %s %s" % (act["manager"], act["language"],
                                                  act["version"])
    if t == "install_plugin":
        return "[rig] install_plugin %s %s" % (act["manager"], act["plugin"])
    if t == "create_virtual_env":
        return "[rig] create_virtual_env %s %s %s" % (act["manager"], act["plugin"],
                                                     act["name"])
    return "[rig] %s" % t


def _exec_line(act, rel):
    t = act["type"]
    el = "1" if act.get("elevated") else "0"
    if t == "install_package":
        return "rig_install_package %s %s" % (_q(act["manager"]), _q(act["package"]))
    if t == "install_application":
        return "rig_install_application %s %s" % (_q(act["manager"]), _q(act["application"]))
    if t == "link":
        return "rig_link %s %s %s" % (_q(rel), _q(act["destination"]), el)
    if t == "copy":
        return "rig_copy %s %s %s" % (_q(rel), _q(act["destination"]), el)
    if t == "run":
        return "rig_run %s %s" % (_q(rel), el)
    if t == "set_preference":
        has_check = "check_command" in act and "expected_state" in act
        return "rig_set_preference %s %s %s %s %s" % (
            _q(act["name"]), _q(act["apply_command"]),
            _q(act.get("check_command", "")), _q(_state_str(act.get("expected_state"))),
            "1" if has_check else "0")
    if t == "configure_dock":
        return "rig_configure_dock " + " ".join(_q(i) for i in act["items"])
    if t == "install_runtime":
        return "rig_install_runtime %s %s %s" % (_q(act["manager"]), _q(act["language"]),
                                                 _q(act["version"]))
    if t == "install_plugin":
        return "rig_install_plugin %s %s" % (_q(act["manager"]), _q(act["plugin"]))
    if t == "create_virtual_env":
        return "rig_create_virtual_env %s %s %s %s %s" % (
            _q(act["manager"]), _q(act["plugin"]), _q(act["name"]),
            _q(act.get("version")), _q(act.get("language")))
    return ":"


def _package_rel(src, root_abs, module_name):
    rel = os.path.relpath(src, root_abs).replace(os.sep, "/")
    if rel.startswith("../") or rel == "..":
        rel = module_name + "/" + os.path.basename(src)
    return rel


def generate_installer(plan, root_abs, profile, os_name):
    """Return (script_text, {package_rel: abs_source})."""
    files = {}
    body = []
    for mod in plan["modules"]:
        body.append("# module: %s" % mod["name"])
        for act in mod["actions"]:
            rel = None
            if act["type"] in ("link", "copy", "run"):
                rel = _package_rel(act["source"], root_abs, mod["name"])
                files.setdefault(rel, act["source"])
            body.append('if [ "$DRY_RUN" = 1 ]; then printf \'%%s\\n\' %s; else %s; fi'
                        % (_q(_dry_line(act, rel)), _exec_line(act, rel)))
    header = INSTALLER_HEADER % {"profile": profile.replace("'", ""), "os": os_name}
    script = header + "\n".join(body) + "\n\nexit $STATUS\n"
    return script, files


def _safe_name(s):
    return "".join(c if (c.isalnum() or c in "-_.") else "_" for c in s)


def _remove_path(path):
    import shutil
    if os.path.islink(path) or os.path.isfile(path):
        os.remove(path)
    elif os.path.isdir(path):
        shutil.rmtree(path)


def build(root, os_name, os_version=None, profile=None, output=None, release=False):
    import shutil
    import tarfile

    if os_version is not None and os_version not in OS_VERSIONS:
        raise PlanError("unknown_os_version", "unknown version '%s'" % os_version)
    configs = discover(root)
    report = validate_all(configs)
    if not report["valid"]:
        raise PlanError("validation_failed", report)
    if not configs:
        raise PlanError("no_configs", "no valid rig config files discovered in '%s'" % root)

    manifest = find_manifest(configs)
    if profile is not None:
        if manifest is None:
            raise PlanError("no_manifest", "no manifest found but --profile was specified")
        if profile not in manifest.data["profiles"]:
            raise PlanError("unknown_profile", "unknown profile '%s'" % profile)
        targets = [profile]
    elif manifest is None:
        targets = [None]
    else:
        profiles = manifest.data["profiles"]
        extended = set(p.get("extends") for p in profiles.values())
        targets = sorted(n for n in profiles if n not in extended)
        dirs = collect_dirs(configs)
        resolved = resolve_profiles_checked(manifest, dirs, targets)
        del resolved

    root_abs = os.path.abspath(root)
    planned = []
    for name in targets:
        plan = make_plan(root, os_name, None, os_version, name)
        planned.append((name if name is not None else "default", plan))

    out_dir = output if output is not None else "build"
    os.makedirs(out_dir, exist_ok=True)

    packages = []
    for pname, plan in sorted(planned, key=lambda x: x[0]):
        script, files = generate_installer(plan, root_abs, pname, os_name)
        base = "%s-%s" % (_safe_name(pname), _safe_name(os_name))
        pkg_dir = os.path.normpath(os.path.join(out_dir, base))
        _remove_path(pkg_dir)
        os.makedirs(pkg_dir)
        for rel, src in files.items():
            dest = os.path.join(pkg_dir, *rel.split("/"))
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            if os.path.isdir(src):
                shutil.copytree(src, dest, symlinks=True)
            else:
                shutil.copy2(src, dest)
        inst = os.path.join(pkg_dir, INSTALLER_NAME)
        with open(inst, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(script)
        os.chmod(inst, 0o755)
        entry = {"profile": pname, "os": os_name, "directory": pkg_dir,
                 "modules": [m["name"] for m in plan["modules"]]}
        if release:
            archive = pkg_dir + ".tar.gz"
            _remove_path(archive)
            with tarfile.open(archive, "w:gz") as tar:
                for item in sorted(os.listdir(pkg_dir)):
                    tar.add(os.path.join(pkg_dir, item), arcname=item)
            entry["archive"] = archive
        packages.append(entry)
    return {"packages": packages}


def resolve_profiles_checked(manifest, known_modules, candidates):
    """Like resolve_profiles, but reports invalid profiles among candidates only."""
    resolve_profiles_cycles_only(manifest)
    profiles = manifest.data["profiles"]
    for name in sorted(candidates):
        chain = []
        cur = name
        seen = set()
        while cur is not None and cur not in seen:
            seen.add(cur)
            chain.append(cur)
            cur = profiles[cur].get("extends")
        mods = []
        for p in chain:
            mods.extend(profiles[p]["modules"])
        missing = sorted(set(m for m in mods if m not in known_modules))
        if missing:
            raise ProfileError({"error": "invalid_profile", "profile": name,
                                "missing_modules": missing})
    return resolve_profiles(manifest, known_modules)


def resolve_profiles_cycles_only(manifest):
    profiles = manifest.data["profiles"]
    for start in sorted(profiles):
        path = [start]
        pos = {start: 0}
        cur = start
        while True:
            nxt = profiles[cur].get("extends")
            if nxt is None:
                break
            if nxt in pos:
                raise ProfileError({"error": "circular_inheritance",
                                    "cycle": path[pos[nxt]:] + [nxt]})
            pos[nxt] = len(path)
            path.append(nxt)
            cur = nxt


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def emit(obj, stream=sys.stdout):
    stream.write(json.dumps(obj) + "\n")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig")
    sub = parser.add_subparsers(dest="command")
    sub.required = True

    p_val = sub.add_parser("validate")
    p_val.add_argument("dir")

    p_plan = sub.add_parser("plan")
    p_plan.add_argument("dir")
    p_plan.add_argument("--os", dest="os_name", default=None)
    p_plan.add_argument("--os-version", dest="os_version", default=None)
    p_plan.add_argument("--module", dest="modules", nargs="+", action="append", default=None)
    p_plan.add_argument("--profile", dest="profile", default=None)

    p_lp = sub.add_parser("list-profiles")
    p_lp.add_argument("dir")

    p_build = sub.add_parser("build")
    p_build.add_argument("dir")
    p_build.add_argument("--os", dest="os_name", default=None)
    p_build.add_argument("--os-version", dest="os_version", default=None)
    p_build.add_argument("--profile", dest="profile", default=None)
    p_build.add_argument("--output", dest="output", default=None)
    p_build.add_argument("--release", action="store_true", default=False)

    args = parser.parse_args(argv)

    if args.command == "build":
        if args.os_name is None:
            emit({"error": "missing_flag", "details": "--os is required for build"},
                 sys.stderr)
            return 1
        try:
            out = build(args.dir, args.os_name, args.os_version, args.profile,
                        args.output, args.release)
        except ProfileError as err:
            emit(err.payload, sys.stderr)
            return 1
        except ConflictError as err:
            emit({"error": "conflict", "conflicts": err.conflicts}, sys.stderr)
            return 1
        except DependencyError as err:
            emit(err.payload, sys.stderr)
            return 1
        except PlanError as err:
            emit({"error": err.kind, "details": err.details}, sys.stderr)
            return 1
        except OSError as err:
            emit({"error": "io_error", "details": str(err)}, sys.stderr)
            return 1
        emit(out)
        return 0

    if args.command == "list-profiles":
        try:
            out = list_profiles(args.dir)
        except ProfileError as err:
            emit(err.payload, sys.stderr)
            return 1
        except PlanError as err:
            emit({"error": err.kind, "details": err.details}, sys.stderr)
            return 1
        emit(out)
        return 0

    if args.command == "validate":
        report = validate_all(discover(args.dir))
        emit(report)
        return 0 if report["valid"] else 1

    module_filter = None
    if args.modules is not None:
        module_filter = set(m for group in args.modules for m in group)
    try:
        plan = make_plan(args.dir, args.os_name, module_filter, args.os_version,
                         args.profile)
    except ProfileError as err:
        emit(err.payload, sys.stderr)
        return 1
    except ConflictError as err:
        emit({"error": "conflict", "conflicts": err.conflicts}, sys.stderr)
        return 1
    except DependencyError as err:
        emit(err.payload, sys.stderr)
        return 1
    except PlanError as err:
        emit({"error": err.kind, "details": err.details}, sys.stderr)
        return 1
    emit(plan)
    return 0


if __name__ == "__main__":
    sys.exit(main())
