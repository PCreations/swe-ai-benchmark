#!/usr/bin/env python3
"""rig: dry-run system provisioning planner.

Commands:
    python rig.py validate <dir>
    python rig.py plan <dir> [--os <name>] [--os-version <version>] [--module <name> ...] [--profile <name>]
    python rig.py list-profiles <dir>
    python rig.py build <dir> --os <name> [--os-version <v>] [--profile <name>] [--output <dir>] [--release]
"""
import argparse
import json
import os
import sys

try:  # pragma: no cover - depends on environment
    import yaml as _pyyaml
except Exception:  # pragma: no cover
    _pyyaml = None

import builder
import minyaml

CONFIG_EXTS = (".yaml", ".yml", ".json")
ACTION_TYPES = ("link", "copy", "run")
OS_NAMES = ("macos", "linux")
PACKAGE_MANAGERS = ("brew", "apt", "yum")
SUPPORTED_SCHEMAS = ("module", "preferences", "dock", "environments", "manifest")
OS_VERSIONS = ("yosemite", "el_capitan", "sierra", "high_sierra", "mojave",
               "catalina", "big_sur", "monterey", "ventura", "sonoma")
VALUE_TYPES = ("bool", "int", "string", "float")
PREF_REQUIRED = ("name", "domain", "key", "value", "value_type", "apply_command")
PREF_STRINGS = ("name", "domain", "key", "apply_command", "check_command",
                "expected_state")
MULTI_DOCK_ERROR = "multiple 'dock' schemas found \u2014 only one is allowed"
MULTI_MANIFEST_ERROR = "multiple 'manifest' schemas found \u2014 only one is allowed"


class ParseError(Exception):
    pass


# --------------------------------------------------------------------------
# Parsing / discovery
# --------------------------------------------------------------------------

def parse_text(text, ext):
    if ext == ".json":
        try:
            return json.loads(text)
        except ValueError as exc:
            raise ParseError(str(exc))
    if _pyyaml is not None:
        try:
            return _pyyaml.safe_load(text)
        except Exception as exc:
            raise ParseError(" ".join(str(exc).split()))
    try:
        return minyaml.loads(text)
    except minyaml.YAMLError as exc:
        raise ParseError(str(exc))


def walk_candidates(root):
    """Yield (relpath, abspath) for candidate config files under root."""
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != ".git"]
        for name in filenames:
            if os.path.splitext(name)[1].lower() not in CONFIG_EXTS:
                continue
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            out.append((rel, full))
    out.sort()
    return out


class ConfigFile:
    def __init__(self, rel, full):
        self.rel = rel
        self.full = full
        self.data = None
        self.errors = []
        self.parse_failed = False

    @property
    def directory(self):
        d = os.path.dirname(self.rel)
        return d  # '' for root

    def entry(self):
        e = {"path": self.rel, "valid": not self.errors}
        if self.errors:
            e["errors"] = list(self.errors)
        return e


def discover(root):
    """Return list of ConfigFile objects (rig configs + unparsable files)."""
    configs = []
    for rel, full in walk_candidates(root):
        cf = ConfigFile(rel, full)
        try:
            with open(full, "r", encoding="utf-8") as fh:
                text = fh.read()
            data = parse_text(text, os.path.splitext(full)[1].lower())
        except ParseError as exc:
            cf.parse_failed = True
            cf.errors.append("parse error: %s" % exc)
            configs.append(cf)
            continue
        except (OSError, UnicodeDecodeError) as exc:
            cf.parse_failed = True
            cf.errors.append("parse error: %s" % exc)
            configs.append(cf)
            continue
        if not isinstance(data, dict) or "version" not in data:
            continue  # not a rig config
        cf.data = data
        configs.append(cf)
    return configs


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def _fmt(value):
    return str(value)


def _is_str(v):
    return isinstance(v, str)


def _is_bool(v):
    return isinstance(v, bool)


def validate_config(data):
    errors = []
    err = errors.append

    # 2. version
    version = data.get("version")
    if not _is_str(version):
        err("version: must be a string")
    elif version != "1":
        err("unsupported version '%s'" % version)

    # 3. schema
    if "schema" not in data:
        err("schema: required")
    elif not _is_str(data["schema"]):
        err("schema: must be a string")
    elif data["schema"] not in SUPPORTED_SCHEMAS:
        err("schema: unrecognized schema '%s'" % data["schema"])

    if "depends_on" in data:
        deps = data["depends_on"]
        if not isinstance(deps, list):
            err("depends_on: must be a list of non-empty strings")
        else:
            for i, dep in enumerate(deps):
                if not _is_str(dep) or not dep:
                    err("depends_on[%d]: must be a non-empty string" % i)

    schema = data.get("schema")
    if schema == "environments":
        errors.extend(validate_environments(data))
        return errors
    if schema == "preferences":
        errors.extend(validate_preferences(data))
        return errors
    if schema == "dock":
        errors.extend(validate_dock(data))
        return errors
    if schema == "manifest":
        errors.extend(validate_manifest(data))
        return errors

    # 4-8. os
    if "os" in data:
        osv = data["os"]
        if not isinstance(osv, dict):
            err("os: must be an object")
        else:
            if "name" not in osv:
                err("os.name: required")
            elif not _is_str(osv["name"]):
                err("os.name: must be a string")
            elif osv["name"] not in OS_NAMES:
                err("os.name: must be 'macos' or 'linux', got '%s'" % osv["name"])

            needs_pm = "packages" in osv or "applications" in osv
            if "package_manager" in osv:
                pm = osv["package_manager"]
                if not _is_str(pm):
                    err("os.package_manager: must be a string")
                elif pm not in PACKAGE_MANAGERS:
                    err("os.package_manager: must be 'brew', 'apt', or 'yum', got '%s'" % pm)
            elif needs_pm:
                err("os.package_manager: required when packages or applications are present")

            for key in ("packages", "applications"):
                if key not in osv:
                    continue
                items = osv[key]
                if not isinstance(items, list):
                    err("os.%s: must be a list" % key)
                    continue
                for i, item in enumerate(items):
                    if not _is_str(item) or not item:
                        err("os.%s[%d]: must be a non-empty string" % (key, i))

    # 9-13. actions
    if "actions" in data:
        actions = data["actions"]
        if not isinstance(actions, list):
            err("actions: must be a list")
        else:
            for i, action in enumerate(actions):
                p = "actions[%d]" % i
                if not isinstance(action, dict):
                    err("%s: must be an object" % p)
                    continue
                errors.extend(validate_action(p, action))
    return errors


def validate_preferences(data):
    errors = []
    err = errors.append
    if "preferences" not in data:
        err("preferences: required")
        return errors
    prefs = data["preferences"]
    if not isinstance(prefs, list):
        err("preferences: must be a list")
        return errors
    for i, pref in enumerate(prefs):
        p = "preferences[%d]" % i
        if not isinstance(pref, dict):
            err("%s: must be an object" % p)
            continue
        for key in PREF_REQUIRED:
            if key not in pref:
                err("%s.%s: required" % (p, key))
        for key in PREF_STRINGS:
            if key in pref and key != "value_type" and not _is_str(pref[key]):
                err("%s.%s: must be a string" % (p, key))
        if "value_type" in pref and pref["value_type"] not in VALUE_TYPES:
            err("%s.value_type: must be 'bool', 'int', 'string', or 'float', got '%s'"
                % (p, _fmt(pref["value_type"])))
        bounds = {}
        for key in ("min_version", "max_version"):
            if key in pref:
                v = pref[key]
                if _is_str(v) and v in OS_VERSIONS:
                    bounds[key] = v
                else:
                    err("%s.%s: unknown version '%s'" % (p, key, _fmt(v)))
        if len(bounds) == 2 and (OS_VERSIONS.index(bounds["min_version"])
                                 > OS_VERSIONS.index(bounds["max_version"])):
            err("%s: min_version '%s' is later than max_version '%s'"
                % (p, bounds["min_version"], bounds["max_version"]))
        if "enabled" in pref and not _is_bool(pref["enabled"]):
            err("%s.enabled: must be a boolean" % p)
    return errors


def _nonempty_str(v):
    return _is_str(v) and bool(v)


def validate_environments(data):
    errors = []
    err = errors.append
    if "environments" not in data:
        err("environments: required")
        return errors
    envs = data["environments"]
    if not isinstance(envs, list) or not envs:
        err("environments: must be a non-empty list")
        return errors
    for i, env in enumerate(envs):
        p = "environments[%d]" % i
        if not isinstance(env, dict):
            err("%s: must be an object" % p)
            continue
        if "language" not in env:
            err("%s.language: required" % p)
        elif not _nonempty_str(env["language"]):
            err("%s.language: must be a non-empty string" % p)
        versions = []
        if "versions" not in env:
            err("%s.versions: required" % p)
        elif not isinstance(env["versions"], list) or not env["versions"]:
            err("%s.versions: must be a non-empty list of non-empty strings" % p)
        else:
            for j, v in enumerate(env["versions"]):
                if not _nonempty_str(v):
                    err("%s.versions[%d]: must be a non-empty string" % (p, j))
                else:
                    versions.append(v)
        if "manager" not in env:
            err("%s.manager: required" % p)
            continue
        mgr = env["manager"]
        mp = p + ".manager"
        if not isinstance(mgr, dict):
            err("%s: must be an object" % mp)
            continue
        if "name" not in mgr:
            err("%s.name: required" % mp)
        elif not _nonempty_str(mgr["name"]):
            err("%s.name: must be a non-empty string" % mp)
        if "plugins" not in mgr:
            continue
        plugins = mgr["plugins"]
        if not isinstance(plugins, list):
            err("%s.plugins: must be a list" % mp)
            continue
        for k, plugin in enumerate(plugins):
            pp = "%s.plugins[%d]" % (mp, k)
            if not isinstance(plugin, dict):
                err("%s: must be an object" % pp)
                continue
            if "name" not in plugin:
                err("%s.name: required" % pp)
            elif not _nonempty_str(plugin["name"]):
                err("%s.name: must be a non-empty string" % pp)
            if "virtual_environments" not in plugin:
                continue
            venvs = plugin["virtual_environments"]
            if not isinstance(venvs, list):
                err("%s.virtual_environments: must be a list" % pp)
                continue
            for n, venv in enumerate(venvs):
                vp = "%s.virtual_environments[%d]" % (pp, n)
                if not isinstance(venv, dict):
                    err("%s: must be an object" % vp)
                    continue
                if "version" not in venv:
                    err("%s.version: required" % vp)
                elif not _nonempty_str(venv["version"]):
                    err("%s.version: must be a non-empty string" % vp)
                elif venv["version"] not in versions:
                    err("%s.version: '%s' is not in the environment's versions list"
                        % (vp, venv["version"]))
                if "name" not in venv:
                    err("%s.name: required" % vp)
                elif not _nonempty_str(venv["name"]):
                    err("%s.name: must be a non-empty string" % vp)
    return errors


def validate_manifest(data):
    errors = []
    err = errors.append
    profiles = data.get("profiles")
    if "profiles" not in data:
        err("profiles: required")
        return errors
    if not isinstance(profiles, dict) or not profiles:
        err("profiles: must be a non-empty object")
        return errors
    for name, prof in profiles.items():
        p = "profiles.%s" % name
        if not isinstance(prof, dict):
            err("%s: must be an object" % p)
            continue
        mods = prof.get("modules")
        if "modules" not in prof:
            err("%s.modules: required" % p)
        elif not isinstance(mods, list) or not mods:
            err("%s.modules: must be a non-empty list of strings" % p)
        else:
            for i, m in enumerate(mods):
                if not _nonempty_str(m):
                    err("%s.modules[%d]: must be a non-empty string" % (p, i))
        if "extends" in prof:
            ext = prof["extends"]
            if not _is_str(ext) or not ext:
                err("%s.extends: must be a non-empty string" % p)
            elif ext not in profiles:
                err("%s.extends: unknown profile '%s'" % (p, ext))
    return errors


def validate_dock(data):
    errors = []
    if data.get("os") != "macos":
        errors.append("dock: 'os' is required and must be 'macos'")
    if "items" not in data:
        errors.append("dock.items: required")
    else:
        items = data["items"]
        if not isinstance(items, list) or not items:
            errors.append("dock.items: must be a non-empty list of strings")
        else:
            for i, item in enumerate(items):
                if not _is_str(item):
                    errors.append("dock.items[%d]: must be a string" % i)
    return errors


def validate_action(p, action):
    errors = []
    err = errors.append

    atype = action.get("type")
    if "type" not in action:
        err("%s.type: required" % p)
    elif not _is_str(atype):
        err("%s.type: must be a string" % p)
    elif atype not in ACTION_TYPES:
        err("%s.type: unsupported type '%s'" % (p, atype))

    source = action.get("source")
    if "source" not in action:
        err("%s.source: required" % p)
    elif not _is_str(source):
        err("%s.source: must be a string" % p)
    elif not source:
        err("%s.source: must be a non-empty string" % p)
    elif source != "*" and source.startswith("/"):
        err("%s.source: must be module-relative" % p)

    wildcard = source == "*"
    if "destination" not in action:
        if atype in ("link", "copy"):
            err("%s.destination: required" % p)
    else:
        dest = action["destination"]
        if not _is_str(dest):
            err("%s.destination: must be a string" % p)
        elif not (dest.startswith("/") or dest.startswith("~")):
            err("%s.destination: must start with '/' or '~'" % p)
        elif wildcard and not dest.endswith("/"):
            err("%s.destination: must end with '/' for wildcard source" % p)

    for key in ("hidden", "elevated"):
        if key in action and not _is_bool(action[key]):
            err("%s.%s: must be a boolean" % (p, key))
    return errors


def run_validation(root):
    configs = discover(root)
    for cf in configs:
        if cf.data is not None:
            cf.errors.extend(validate_config(cf.data))

    # 14. duplicate module schema check (per directory, non-root)
    by_dir = {}
    for cf in configs:
        if cf.data is not None and cf.data.get("schema") == "module" and cf.directory:
            by_dir.setdefault(cf.directory, []).append(cf)
    for name, files in by_dir.items():
        if len(files) > 1:
            for cf in files[1:]:
                cf.errors.append("duplicate 'module' schema in '%s'" % name)

    docks = [cf for cf in configs
             if cf.data is not None and cf.data.get("schema") == "dock"]
    if len(docks) > 1:
        for cf in docks:
            cf.errors.append(MULTI_DOCK_ERROR)

    manifests = [cf for cf in configs
                 if cf.data is not None and cf.data.get("schema") == "manifest"]
    root_manifests = []
    for cf in manifests:
        if cf.directory:
            cf.errors.append("manifest schema must be in the root directory, "
                             "found in '%s'" % cf.directory)
        else:
            root_manifests.append(cf)
    if len(root_manifests) > 1:
        for cf in root_manifests:
            cf.errors.append(MULTI_MANIFEST_ERROR)

    files = sorted((cf.entry() for cf in configs), key=lambda e: e["path"])
    payload = {"valid": all(e["valid"] for e in files), "files": files}
    return configs, payload


# --------------------------------------------------------------------------
# Planning
# --------------------------------------------------------------------------

class PlanError(Exception):
    def __init__(self, kind, details):
        Exception.__init__(self, kind)
        self.kind = kind
        self.details = details


def expand_home(dest):
    if dest.startswith("~"):
        home = os.environ.get("HOME") or os.path.expanduser("~")
        rest = dest[1:]
        if rest and not rest.startswith("/"):
            rest = "/" + rest
        dest = home.rstrip("/") + rest if home != "/" else (rest or "/")
    return dest


def apply_hidden(path):
    head, tail = os.path.split(path)
    if tail and not tail.startswith("."):
        tail = "." + tail
    return os.path.join(head, tail)


def wildcard_files(module_dir):
    names = []
    try:
        entries = os.listdir(module_dir)
    except OSError:
        return names
    for name in entries:
        if name.startswith("."):
            continue
        if name.lower().endswith(CONFIG_EXTS):
            continue
        if not os.path.isfile(os.path.join(module_dir, name)):
            continue
        names.append(name)
    names.sort()
    return names


def file_action(atype, source, destination, elevated):
    if atype == "run":
        return {"type": "run", "source": source, "elevated": elevated}
    return {"type": atype, "source": source, "destination": destination,
            "elevated": elevated}


def plan_module(name, module_dir, data):
    actions = []
    if data is None:
        return actions
    osv = data.get("os")
    if isinstance(osv, dict):
        pm = osv.get("package_manager")
        for pkg in sorted(osv.get("packages") or []):
            actions.append({"type": "install_package", "manager": pm, "package": pkg})
        for app in sorted(osv.get("applications") or []):
            actions.append({"type": "install_application", "manager": pm,
                            "application": app})

    for action in data.get("actions") or []:
        atype = action["type"]
        source = action["source"]
        hidden = action.get("hidden", False)
        elevated = action.get("elevated", False)
        dest = action.get("destination") if atype != "run" else None
        if dest is not None:
            dest = expand_home(dest)

        if source == "*":
            for fname in wildcard_files(module_dir):
                src = os.path.join(module_dir, fname)
                d = None
                if dest is not None:
                    d = dest + fname
                    if hidden:
                        d = apply_hidden(d)
                    d = os.path.normpath(d)
                actions.append(file_action(atype, src, d, elevated))
            continue

        src = os.path.normpath(os.path.join(module_dir, source))
        if not os.path.exists(src):
            raise PlanError(
                "file_not_found",
                "module '%s': missing source file '%s'" % (name, source))
        if dest is not None:
            if hidden:
                dest = apply_hidden(dest)
            dest = os.path.normpath(dest)
        actions.append(file_action(atype, src, dest, elevated))
    return actions


def preference_in_range(pref, os_version):
    if os_version is None:
        return True
    idx = OS_VERSIONS.index(os_version)
    lo = OS_VERSIONS.index(pref["min_version"]) if "min_version" in pref else 0
    hi = (OS_VERSIONS.index(pref["max_version"]) if "max_version" in pref
          else len(OS_VERSIONS) - 1)
    return lo <= idx <= hi


def plan_preferences(pref_files, os_version):
    actions = []
    for data in pref_files:
        for pref in data.get("preferences") or []:
            if pref.get("enabled", True) is False:
                continue
            if not preference_in_range(pref, os_version):
                continue
            act = {"type": "set_preference"}
            for key in ("name", "domain", "key", "value", "value_type",
                        "apply_command"):
                act[key] = pref[key]
            if "check_command" in pref:
                act["check_command"] = pref["check_command"]
                if "expected_state" in pref:
                    act["expected_state"] = pref["expected_state"]
            actions.append(act)
    return actions


def plan_environments(env_files):
    actions = []
    for data in env_files:
        for env in data.get("environments") or []:
            lang = env["language"]
            mgr = env["manager"]["name"]
            plugins = env["manager"].get("plugins") or []
            for v in env["versions"]:
                actions.append({"type": "install_runtime", "language": lang,
                                "version": v, "manager": mgr})
            for plugin in plugins:
                actions.append({"type": "install_plugin", "manager": mgr,
                                "plugin": plugin["name"]})
            for plugin in plugins:
                for venv in plugin.get("virtual_environments") or []:
                    actions.append({"type": "create_virtual_env", "language": lang,
                                    "manager": mgr, "plugin": plugin["name"],
                                    "version": venv["version"],
                                    "name": venv["name"]})
    return actions


def order_modules(modules, deps, priority=None):
    """Validate dependencies of included modules and return them topologically
    sorted (alphabetical tie-break, or by `priority` index when given)."""
    import heapq
    included = {m["name"]: m for m in modules}
    for name in sorted(included):
        for dep in sorted(deps.get(name, ())):
            if dep not in included:
                raise DependencyError({"error": "missing_dependency",
                                       "module": name, "missing": dep})
    pending = {n: set(deps.get(n, ())) for n in included}
    dependents = {n: [] for n in included}
    for n, ds in pending.items():
        for d in ds:
            dependents[d].append(n)
    def key(n):
        return (priority[n], n) if priority is not None else (0, n)
    ready = [key(n) for n, ds in pending.items() if not ds]
    heapq.heapify(ready)
    order = []
    while ready:
        n = heapq.heappop(ready)[1]
        order.append(n)
        for m in dependents[n]:
            pending[m].discard(n)
            if not pending[m]:
                heapq.heappush(ready, key(m))
    if len(order) < len(included):
        remaining = sorted(n for n in included if n not in set(order))
        node = remaining[0]
        path, seen = [], {}
        while node not in seen:
            seen[node] = len(path)
            path.append(node)
            node = sorted(pending[node])[0]
        cycle = path[seen[node]:] + [node]
        raise DependencyError({"error": "circular_dependency", "cycle": cycle})
    return [included[n] for n in order]


class DependencyError(Exception):
    def __init__(self, payload):
        Exception.__init__(self, payload["error"])
        self.payload = payload


def find_conflicts(modules):
    by_dest = {}
    for m in modules:
        for act in m["actions"]:
            if act["type"] in ("link", "copy"):
                by_dest.setdefault(act["destination"], []).append(
                    {"module": m["name"], "type": act["type"],
                     "source": act["source"]})
    conflicts = []
    for dest in sorted(by_dest):
        sources = by_dest[dest]
        if len(sources) > 1:
            sources.sort(key=lambda s: (s["module"], s["source"], s["type"]))
            conflicts.append({"destination": dest, "sources": sources})
    return conflicts


class ConflictError(Exception):
    def __init__(self, conflicts):
        Exception.__init__(self, "conflict")
        self.conflicts = conflicts


# --------------------------------------------------------------------------
# Profiles
# --------------------------------------------------------------------------

class ProfileError(Exception):
    def __init__(self, payload):
        Exception.__init__(self, payload["error"])
        self.payload = payload


def find_manifest(configs):
    for cf in configs:
        if (cf.data is not None and not cf.directory
                and cf.data.get("schema") == "manifest"):
            return cf.data
    return None


def module_names(configs):
    return {cf.directory for cf in configs
            if cf.data is not None and cf.directory
            and cf.data.get("schema") != "manifest"}


def _check_cycle(profiles, name):
    path, seen = [], {}
    node = name
    while node is not None and node in profiles:
        if node in seen:
            cycle = path[seen[node]:] + [node]
            raise ProfileError({"error": "circular_inheritance", "cycle": cycle})
        seen[node] = len(path)
        path.append(node)
        node = profiles[node].get("extends")


def resolve_profile(profiles, name):
    """Return the ordered, de-duplicated module list of a profile."""
    _check_cycle(profiles, name)
    chain = []
    node = name
    while node is not None:
        chain.append(node)
        node = profiles[node].get("extends")
    out = []
    for prof in reversed(chain):
        for m in profiles[prof]["modules"]:
            if m not in out:
                out.append(m)
    return out


def check_profile(profiles, name, available):
    mods = resolve_profile(profiles, name)
    missing = sorted(m for m in mods if m not in available)
    if missing:
        raise ProfileError({"error": "invalid_profile", "profile": name,
                            "missing_modules": missing})
    return mods


def list_profiles(root):
    configs, payload = run_validation(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    manifest = find_manifest(configs)
    if manifest is None:
        return {"profiles": []}
    profiles = manifest["profiles"]
    names = sorted(profiles)
    for n in names:
        _check_cycle(profiles, n)
    available = module_names(configs)
    out = []
    for n in names:
        out.append({"name": n,
                    "modules": sorted(check_profile(profiles, n, available))})
    return {"profiles": out}


def build_plan(root, os_filter=None, module_filter=None, os_version=None,
               profile=None):
    if os_version is not None and os_version not in OS_VERSIONS:
        raise PlanError("unknown_os_version", "unknown version '%s'" % os_version)
    configs, payload = run_validation(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    if not configs:
        raise PlanError("no_configs", "no rig config files discovered in '%s'" % root)

    root_abs = os.path.abspath(root)
    groups = {}
    for cf in configs:
        if not cf.directory:
            continue
        schema = cf.data.get("schema")
        g = groups.setdefault(cf.directory,
                              {"module": None, "prefs": [], "dock": None,
                               "envs": [], "deps": set()})
        for dep in cf.data.get("depends_on") or []:
            g["deps"].add(dep)
        if schema == "module":
            g["module"] = cf.data
        elif schema == "preferences":
            g["prefs"].append(cf.data)
        elif schema == "dock":
            g["dock"] = cf.data
        elif schema == "environments":
            g["envs"].append(cf.data)

    wanted = set(module_filter) if module_filter else None
    if profile is None:
        selected = [n for n in sorted(groups)
                    if wanted is None or n in wanted]
        priority = None
    else:
        manifest = find_manifest(configs)
        if manifest is None:
            raise PlanError("no_manifest",
                            "no manifest found but --profile was specified")
        profiles = manifest["profiles"]
        if profile not in profiles:
            raise PlanError("unknown_profile", "unknown profile '%s'" % profile)
        available = set(groups)
        # Validate the whole manifest like list-profiles does, so the
        # alphabetically first invalid profile is reported.
        for n in sorted(profiles):
            _check_cycle(profiles, n)
        for n in sorted(profiles):
            check_profile(profiles, n, available)
        selected = resolve_profile(profiles, profile)
        if wanted is not None:
            selected = [n for n in selected if n in wanted]
        # auto-include dependencies (transitively)
        i = 0
        while i < len(selected):
            for dep in sorted(groups[selected[i]]["deps"]):
                if dep in groups and dep not in selected:
                    selected.append(dep)
            i += 1
        priority = {n: idx for idx, n in enumerate(selected)}

    out = []
    for name in selected:
        g = groups[name]
        data = g["module"]
        dock = g["dock"]
        if os_filter is not None:
            if data is not None:
                osv = data.get("os")
                if isinstance(osv, dict) and osv.get("name") != os_filter:
                    continue
            if dock is not None and os_filter != "macos":
                dock = None
                if data is None and not g["prefs"] and not g["envs"]:
                    continue
        module_dir = os.path.join(root_abs, *name.split("/"))
        actions = plan_module(name, module_dir, data)
        actions.extend(plan_preferences(g["prefs"], os_version))
        if dock is not None:
            actions.append({"type": "configure_dock", "items": list(dock["items"])})
        actions.extend(plan_environments(g["envs"]))
        out.append({"name": name, "actions": actions})

    out = order_modules(out, {n: g["deps"] for n, g in groups.items()}, priority)

    conflicts = find_conflicts(out)
    if conflicts:
        raise ConflictError(conflicts)
    return {"modules": out}


# --------------------------------------------------------------------------
# Build
# --------------------------------------------------------------------------

def leaf_profiles(profiles):
    extended = {p.get("extends") for p in profiles.values()}
    return sorted(n for n in profiles if n not in extended)


def build_packages(args):
    if not args.os_name:
        raise PlanError("missing_flag", "--os is required for build")
    if args.os_version is not None and args.os_version not in OS_VERSIONS:
        raise PlanError("unknown_os_version",
                        "unknown version '%s'" % args.os_version)
    if args.profile is not None:
        targets = [args.profile]
    else:
        configs, payload = run_validation(args.dir)
        if not payload["valid"]:
            raise PlanError("validation_failed", payload)
        manifest = find_manifest(configs)
        if manifest is None:
            targets = [None]
        else:
            profiles = manifest["profiles"]
            targets = leaf_profiles(profiles)
            available = module_names(configs)
            # validate candidates in alphabetical order before planning
            for n in targets:
                _check_cycle(profiles, n)
                check_profile(profiles, n, available)

    # Compute every plan before emitting anything so errors leave
    # existing artifacts untouched.
    plans = []
    for prof in targets:
        plan = build_plan(args.dir, args.os_name, None, args.os_version, prof)
        plans.append((prof or "default", plan))

    entries = [builder.emit_package(args.dir, args.output, name, args.os_name,
                                    plan, args.release)
               for name, plan in plans]
    entries.sort(key=lambda e: e["profile"])
    return {"packages": entries}


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig", description="Dry-run provisioning planner")
    sub = parser.add_subparsers(dest="command")
    sub.required = True
    pv = sub.add_parser("validate", help="validate rig configs")
    pv.add_argument("dir")
    pp = sub.add_parser("plan", help="generate a dry-run plan")
    pp.add_argument("dir")
    pp.add_argument("--os", dest="os_name", default=None)
    pp.add_argument("--os-version", dest="os_version", default=None)
    pp.add_argument("--module", dest="modules", nargs="+", action="extend", default=None)
    pp.add_argument("--profile", dest="profile", default=None)
    pl = sub.add_parser("list-profiles", help="list resolved profiles")
    pl.add_argument("dir")
    pb = sub.add_parser("build", help="generate standalone installer packages")
    pb.add_argument("dir")
    pb.add_argument("--os", dest="os_name", default=None)
    pb.add_argument("--os-version", dest="os_version", default=None)
    pb.add_argument("--profile", dest="profile", default=None)
    pb.add_argument("--output", dest="output", default=None)
    pb.add_argument("--release", action="store_true", default=False)
    args = parser.parse_args(argv)

    if args.command == "validate":
        _, payload = run_validation(args.dir)
        sys.stdout.write(json.dumps(payload) + "\n")
        return 0 if payload["valid"] else 1

    try:
        if args.command == "list-profiles":
            plan = list_profiles(args.dir)
        elif args.command == "build":
            plan = build_packages(args)
        else:
            plan = build_plan(args.dir, args.os_name, args.modules,
                              args.os_version, args.profile)
    except ProfileError as exc:
        sys.stderr.write(json.dumps(exc.payload) + "\n")
        return 1
    except PlanError as exc:
        sys.stderr.write(json.dumps({"error": exc.kind, "details": exc.details}) + "\n")
        return 1
    except DependencyError as exc:
        sys.stderr.write(json.dumps(exc.payload) + "\n")
        return 1
    except ConflictError as exc:
        sys.stderr.write(json.dumps({"error": "conflict",
                                     "conflicts": exc.conflicts}) + "\n")
        return 1
    sys.stdout.write(json.dumps(plan) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
