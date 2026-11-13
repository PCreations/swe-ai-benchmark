#!/usr/bin/env python3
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
MODULE_SCHEMAS = ("module", "preferences", "dock", "environments")
VALUE_TYPES = ("bool", "int", "string", "float")
OS_VERSIONS = (
    "yosemite",
    "el_capitan",
    "sierra",
    "high_sierra",
    "mojave",
    "catalina",
    "big_sur",
    "monterey",
    "ventura",
    "sonoma",
)
PREF_REQUIRED = ("name", "domain", "key", "value", "value_type", "apply_command")
PREF_STR_FIELDS = ("name", "domain", "key", "apply_command", "check_command", "expected_state")
MULTI_DOCK_MSG = "multiple 'dock' schemas found — only one is allowed"
MULTI_MANIFEST_MSG = "multiple 'manifest' schemas found — only one is allowed"


class ConfigFile:
    def __init__(self, rel, abspath):
        self.rel = rel  # relative path using '/'
        self.abspath = abspath
        self.data = None
        self.errors = []

    @property
    def module_name(self):
        if "/" not in self.rel:
            return None
        return self.rel.rsplit("/", 1)[0]


# ------------------------------------------------------------ discovery


def _parse(path):
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    if path.endswith(".json"):
        return json.loads(text)
    return yaml.safe_load(text)


def discover(base):
    """Return list of ConfigFile (versioned or parse-failed), sorted by rel path."""
    found = []
    for root, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if d != ".git")
        for name in sorted(files):
            if not name.lower().endswith(CONFIG_EXTS):
                continue
            abspath = os.path.join(root, name)
            if not os.path.isfile(abspath):
                continue
            rel = os.path.relpath(abspath, base).replace(os.sep, "/")
            cf = ConfigFile(rel, abspath)
            try:
                data = _parse(abspath)
            except Exception as exc:  # parse errors are reported
                msg = str(exc).strip().replace("\n", " ") or exc.__class__.__name__
                cf.errors.append("parse error: %s" % msg)
                found.append(cf)
                continue
            if isinstance(data, dict) and "version" in data:
                cf.data = data
                found.append(cf)
    found.sort(key=lambda c: c.rel)
    return found


# ------------------------------------------------------------ validation


def _is_nonempty_str(v):
    return isinstance(v, str) and v != ""


def _fmt(v):
    return v if isinstance(v, str) else json.dumps(v)


def validate_data(data):
    errs = []
    version = data.get("version")
    if not isinstance(version, str):
        errs.append("version: must be a string")
    elif version != "1":
        errs.append("unsupported version '%s'" % version)

    if "schema" not in data:
        errs.append("schema: required")
    elif not isinstance(data["schema"], str):
        errs.append("schema: must be a string")
    elif data["schema"] not in SCHEMAS:
        errs.append("schema: unrecognized schema '%s'" % data["schema"])
    else:
        _validate_depends_on(data, errs)
    if data.get("schema") == "manifest":
        _validate_manifest(data, errs)
        return errs
    if data.get("schema") == "environments":
        _validate_environments(data, errs)
        return errs
    elif data.get("schema") == "preferences":
        _validate_preferences(data, errs)
        return errs
    elif data.get("schema") == "dock":
        _validate_dock(data, errs)
        return errs

    if "os" in data:
        osv = data["os"]
        if not isinstance(osv, dict):
            errs.append("os: must be an object")
        else:
            _validate_os(osv, errs)

    if "actions" in data:
        acts = data["actions"]
        if not isinstance(acts, list):
            errs.append("actions: must be a list")
        else:
            for i, act in enumerate(acts):
                if not isinstance(act, dict):
                    errs.append("actions[%d]: must be an object" % i)
                    continue
                _validate_action(i, act, errs)
    return errs


def _validate_depends_on(data, errs):
    if "depends_on" not in data:
        return
    deps = data["depends_on"]
    if not isinstance(deps, list):
        errs.append("depends_on: must be a list")
        return
    for i, d in enumerate(deps):
        if not isinstance(d, str):
            errs.append("depends_on[%d]: must be a string" % i)
        elif d == "":
            errs.append("depends_on[%d]: must not be empty" % i)


def _check_str(obj, key, pfx, errs):
    """Validate a required non-empty string field; return True if valid."""
    if key not in obj:
        errs.append("%s.%s: required" % (pfx, key))
    elif not isinstance(obj[key], str):
        errs.append("%s.%s: must be a string" % (pfx, key))
    elif obj[key] == "":
        errs.append("%s.%s: must not be empty" % (pfx, key))
    else:
        return True
    return False


def _validate_environments(data, errs):
    if "environments" not in data:
        errs.append("environments: required")
        return
    envs = data["environments"]
    if not isinstance(envs, list):
        errs.append("environments: must be a list")
        return
    if not envs:
        errs.append("environments: must not be empty")
        return
    for i, env in enumerate(envs):
        pfx = "environments[%d]" % i
        if not isinstance(env, dict):
            errs.append("%s: must be an object" % pfx)
            continue
        _check_str(env, "language", pfx, errs)
        versions = None
        if "versions" not in env:
            errs.append("%s.versions: required" % pfx)
        elif not isinstance(env["versions"], list):
            errs.append("%s.versions: must be a list" % pfx)
        elif not env["versions"]:
            errs.append("%s.versions: must not be empty" % pfx)
        else:
            versions = []
            for j, v in enumerate(env["versions"]):
                if not isinstance(v, str):
                    errs.append("%s.versions[%d]: must be a string" % (pfx, j))
                elif v == "":
                    errs.append("%s.versions[%d]: must not be empty" % (pfx, j))
                else:
                    versions.append(v)
        mpfx = pfx + ".manager"
        if "manager" not in env:
            errs.append("%s: required" % mpfx)
            continue
        mgr = env["manager"]
        if not isinstance(mgr, dict):
            errs.append("%s: must be an object" % mpfx)
            continue
        _check_str(mgr, "name", mpfx, errs)
        if "plugins" not in mgr:
            continue
        plugins = mgr["plugins"]
        if not isinstance(plugins, list):
            errs.append("%s.plugins: must be a list" % mpfx)
            continue
        for m, pl in enumerate(plugins):
            ppfx = "%s.plugins[%d]" % (mpfx, m)
            if not isinstance(pl, dict):
                errs.append("%s: must be an object" % ppfx)
                continue
            _check_str(pl, "name", ppfx, errs)
            if "virtual_environments" not in pl:
                continue
            venvs = pl["virtual_environments"]
            if not isinstance(venvs, list):
                errs.append("%s.virtual_environments: must be a list" % ppfx)
                continue
            for k, ve in enumerate(venvs):
                vpfx = "%s.virtual_environments[%d]" % (ppfx, k)
                if not isinstance(ve, dict):
                    errs.append("%s: must be an object" % vpfx)
                    continue
                if _check_str(ve, "version", vpfx, errs) and versions is not None:
                    if ve["version"] not in versions:
                        errs.append(
                            "%s.version: '%s' is not in the environment's versions list"
                            % (vpfx, ve["version"])
                        )
                _check_str(ve, "name", vpfx, errs)


def _validate_preferences(data, errs):
    if "preferences" not in data:
        errs.append("preferences: required")
        return
    prefs = data["preferences"]
    if not isinstance(prefs, list):
        errs.append("preferences: must be a list")
        return
    for i, p in enumerate(prefs):
        pfx = "preferences[%d]" % i
        if not isinstance(p, dict):
            errs.append("%s: must be an object" % pfx)
            continue
        for key in PREF_REQUIRED:
            if key not in p:
                errs.append("%s.%s: required" % (pfx, key))
        for key in PREF_STR_FIELDS:
            if key in p and not isinstance(p[key], str):
                errs.append("%s.%s: must be a string" % (pfx, key))
            elif key in PREF_REQUIRED and key in p and p[key] == "":
                errs.append("%s.%s: must not be empty" % (pfx, key))
        if "value_type" in p and p["value_type"] not in VALUE_TYPES:
            errs.append(
                "%s.value_type: must be 'bool', 'int', 'string', or 'float', got '%s'"
                % (pfx, _fmt(p["value_type"]))
            )
        valid_versions = {}
        for key in ("min_version", "max_version"):
            if key not in p:
                continue
            v = p[key]
            if not isinstance(v, str) or v not in OS_VERSIONS:
                errs.append("%s.%s: unknown version '%s'" % (pfx, key, _fmt(v)))
            else:
                valid_versions[key] = v
        if len(valid_versions) == 2:
            lo, hi = valid_versions["min_version"], valid_versions["max_version"]
            if OS_VERSIONS.index(lo) > OS_VERSIONS.index(hi):
                errs.append("%s: min_version '%s' is later than max_version '%s'" % (pfx, lo, hi))
        if "enabled" in p and not isinstance(p["enabled"], bool):
            errs.append("%s.enabled: must be a boolean" % pfx)


def _validate_manifest(data, errs):
    if "profiles" not in data:
        errs.append("profiles: required")
        return
    profiles = data["profiles"]
    if not isinstance(profiles, dict):
        errs.append("profiles: must be an object")
        return
    if not profiles:
        errs.append("profiles: must not be empty")
        return
    for name, prof in profiles.items():
        pfx = "profiles.%s" % name
        if not isinstance(prof, dict):
            errs.append("%s: must be an object" % pfx)
            continue
        if "modules" not in prof:
            errs.append("%s.modules: required" % pfx)
        elif not isinstance(prof["modules"], list):
            errs.append("%s.modules: must be a list" % pfx)
        elif not prof["modules"]:
            errs.append("%s.modules: must not be empty" % pfx)
        else:
            for j, m in enumerate(prof["modules"]):
                if not isinstance(m, str):
                    errs.append("%s.modules[%d]: must be a string" % (pfx, j))
                elif m == "":
                    errs.append("%s.modules[%d]: must not be empty" % (pfx, j))
        if "extends" in prof:
            ext = prof["extends"]
            if not isinstance(ext, str):
                errs.append("%s.extends: must be a string" % pfx)
            elif ext not in profiles:
                errs.append("%s.extends: unknown profile '%s'" % (pfx, ext))


def _validate_dock(data, errs):
    if data.get("os") != "macos":
        errs.append("dock: 'os' is required and must be 'macos'")
    if "items" not in data:
        errs.append("items: required")
        return
    items = data["items"]
    if not isinstance(items, list):
        errs.append("items: must be a list")
        return
    if not items:
        errs.append("items: must not be empty")
    for j, item in enumerate(items):
        if not isinstance(item, str):
            errs.append("items[%d]: must be a string" % j)
        elif item == "":
            errs.append("items[%d]: must not be empty" % j)


def _validate_os(osv, errs):
    if "name" not in osv:
        errs.append("os.name: required")
    elif not isinstance(osv["name"], str):
        errs.append("os.name: must be a string")
    elif osv["name"] not in OS_NAMES:
        errs.append("os.name: unsupported value '%s'" % osv["name"])

    needs_pm = "packages" in osv or "applications" in osv
    if "package_manager" in osv:
        pm = osv["package_manager"]
        if not isinstance(pm, str):
            errs.append("os.package_manager: must be a string")
        elif pm not in PACKAGE_MANAGERS:
            errs.append("os.package_manager: unsupported value '%s'" % pm)
    elif needs_pm:
        errs.append("os.package_manager: required when packages or applications are present")

    for key in ("packages", "applications"):
        if key not in osv:
            continue
        items = osv[key]
        if not isinstance(items, list):
            errs.append("os.%s: must be a list" % key)
            continue
        for j, item in enumerate(items):
            if not isinstance(item, str):
                errs.append("os.%s[%d]: must be a string" % (key, j))
            elif item == "":
                errs.append("os.%s[%d]: must not be empty" % (key, j))


def _validate_action(i, act, errs):
    p = "actions[%d]" % i
    atype = None
    if "type" not in act:
        errs.append("%s.type: required" % p)
    elif not isinstance(act["type"], str):
        errs.append("%s.type: must be a string" % p)
    elif act["type"] not in ACTION_TYPES:
        errs.append("%s.type: unknown type '%s'" % (p, act["type"]))
    else:
        atype = act["type"]

    source = None
    if "source" not in act:
        errs.append("%s.source: required" % p)
    elif not isinstance(act["source"], str):
        errs.append("%s.source: must be a string" % p)
    elif act["source"] == "":
        errs.append("%s.source: must not be empty" % p)
    elif act["source"] != "*" and act["source"].startswith("/"):
        errs.append("%s.source: must be relative to the module directory" % p)
    else:
        source = act["source"]

    if "destination" not in act:
        if atype in ("link", "copy"):
            errs.append("%s.destination: required" % p)
    else:
        dest = act["destination"]
        if not isinstance(dest, str):
            errs.append("%s.destination: must be a string" % p)
        elif not (dest.startswith("/") or dest.startswith("~")):
            errs.append("%s.destination: must start with '/' or '~'" % p)
        elif source == "*" and not dest.endswith("/"):
            errs.append("%s.destination: must end with '/' for wildcard source" % p)

    for key in ("hidden", "elevated"):
        if key in act and not isinstance(act[key], bool):
            errs.append("%s.%s: must be a boolean" % (p, key))


def validate_tree(base):
    configs = discover(base)
    for cf in configs:
        if cf.data is not None:
            cf.errors.extend(validate_data(cf.data))
    # duplicate module schema check
    seen = {}
    for cf in configs:
        if cf.data is None or cf.data.get("schema") != "module":
            continue
        mod = cf.module_name
        if mod is None:
            continue
        if mod in seen:
            cf.errors.append("duplicate 'module' schema in '%s'" % mod)
        else:
            seen[mod] = cf
    docks = [cf for cf in configs if cf.data is not None and cf.data.get("schema") == "dock"]
    if len(docks) > 1:
        for cf in docks:
            cf.errors.append(MULTI_DOCK_MSG)
    root_manifests = []
    for cf in configs:
        if cf.data is None or cf.data.get("schema") != "manifest":
            continue
        if cf.module_name is not None:
            cf.errors.append(
                "manifest schema must be in the root directory, found in '%s'" % cf.module_name
            )
        else:
            root_manifests.append(cf)
    if len(root_manifests) > 1:
        for cf in root_manifests:
            cf.errors.append(MULTI_MANIFEST_MSG)
    files = []
    for cf in configs:
        entry = {"path": cf.rel, "valid": not cf.errors}
        if cf.errors:
            entry["errors"] = list(cf.errors)
        files.append(entry)
    payload = {"valid": all(f["valid"] for f in files), "files": files}
    return payload, configs


# ------------------------------------------------------------ planning


class PlanError(Exception):
    def __init__(self, kind, details):
        super().__init__(kind)
        self.kind = kind
        self.details = details


def _resolve_dest(dest, home):
    if dest.startswith("~"):
        dest = home + dest[1:]
    return dest


def _apply_hidden(dest):
    head, sep, name = dest.rpartition("/")
    if name and not name.startswith("."):
        name = "." + name
    return head + sep + name


def _file_action(atype, source, dest, elevated):
    out = {"type": atype, "source": source}
    if atype != "run":
        out["destination"] = dest
    out["elevated"] = elevated
    return out


def plan_module(name, mod_dir, data, home):
    """Return (install_actions, file_actions) for a module config."""
    installs = []
    osv = data.get("os") or {}
    pm = osv.get("package_manager")
    for pkg in sorted(osv.get("packages") or []):
        installs.append({"type": "install_package", "manager": pm, "package": pkg})
    for app in sorted(osv.get("applications") or []):
        installs.append({"type": "install_application", "manager": pm, "application": app})

    files = []
    for act in data.get("actions") or []:
        atype = act["type"]
        source = act["source"]
        hidden = act.get("hidden", False)
        elevated = act.get("elevated", False)
        dest = act.get("destination") if atype != "run" else None
        if dest is not None:
            dest = _resolve_dest(dest, home)
        if source == "*":
            matches = []
            for fn in sorted(os.listdir(mod_dir)):
                full = os.path.join(mod_dir, fn)
                if os.path.isdir(full) or fn.startswith("."):
                    continue
                if fn.lower().endswith(CONFIG_EXTS):
                    continue
                matches.append(fn)
            for fn in matches:
                d = None
                if dest is not None:
                    d = dest + fn
                    if hidden:
                        d = _apply_hidden(d)
                files.append(_file_action(atype, os.path.join(mod_dir, fn), d, elevated))
        else:
            src = os.path.normpath(os.path.join(mod_dir, source))
            if not os.path.exists(src):
                raise PlanError(
                    "file_not_found",
                    "module '%s': missing source file '%s'" % (name, source),
                )
            if dest is not None and hidden:
                dest = _apply_hidden(dest)
            files.append(_file_action(atype, src, dest, elevated))
    return installs, files


def plan_preferences(data, os_version):
    out = []
    vidx = OS_VERSIONS.index(os_version) if os_version is not None else None
    for p in data.get("preferences") or []:
        if p.get("enabled", True) is False:
            continue
        if vidx is not None:
            lo = OS_VERSIONS.index(p["min_version"]) if "min_version" in p else 0
            hi = OS_VERSIONS.index(p["max_version"]) if "max_version" in p else len(OS_VERSIONS) - 1
            if not lo <= vidx <= hi:
                continue
        act = {"type": "set_preference"}
        for key in ("name", "domain", "key", "value", "value_type", "apply_command"):
            act[key] = p[key]
        if "check_command" in p:
            act["check_command"] = p["check_command"]
            if "expected_state" in p:
                act["expected_state"] = p["expected_state"]
        out.append(act)
    return out


def plan_environments(data):
    out = []
    for env in data.get("environments") or []:
        lang = env["language"]
        mgr = env["manager"]["name"]
        plugins = env["manager"].get("plugins") or []
        for v in env["versions"]:
            out.append({"type": "install_runtime", "language": lang, "version": v, "manager": mgr})
        for pl in plugins:
            out.append({"type": "install_plugin", "manager": mgr, "plugin": pl["name"]})
        for pl in plugins:
            for ve in pl.get("virtual_environments") or []:
                out.append(
                    {
                        "type": "create_virtual_env",
                        "language": lang,
                        "manager": mgr,
                        "plugin": pl["name"],
                        "version": ve["version"],
                        "name": ve["name"],
                    }
                )
    return out


class DependencyError(Exception):
    def __init__(self, payload):
        super().__init__(payload["error"])
        self.payload = payload


def find_manifest(configs):
    for cf in configs:
        if cf.data is not None and cf.data.get("schema") == "manifest" and cf.module_name is None:
            return cf
    return None


def discovered_modules(configs):
    return {
        cf.module_name
        for cf in configs
        if cf.module_name is not None
        and cf.data is not None
        and cf.data.get("schema") in MODULE_SCHEMAS
    }


def _inheritance_cycle(profiles, start):
    path, seen = [], {}
    node = start
    while node is not None and node in profiles:
        if node in seen:
            return path[seen[node]:] + [node]
        seen[node] = len(path)
        path.append(node)
        node = profiles[node].get("extends")
    return None


def resolve_profile(profiles, name):
    """Return ordered, deduplicated module list. Raises DependencyError on cycle."""
    cycle = _inheritance_cycle(profiles, name)
    if cycle:
        raise DependencyError({"error": "circular_inheritance", "cycle": cycle})
    chain = []
    node = name
    while node is not None:
        chain.append(node)
        node = profiles[node].get("extends")
    out, seen = [], set()
    for prof in reversed(chain):
        for m in profiles[prof]["modules"]:
            if m not in seen:
                seen.add(m)
                out.append(m)
    return out


def _check_profile(name, resolved, known):
    missing = sorted(set(m for m in resolved if m not in known))
    if missing:
        raise DependencyError(
            {"error": "invalid_profile", "profile": name, "missing_modules": missing}
        )


def list_profiles(base):
    payload, configs = validate_tree(base)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    mf = find_manifest(configs)
    if mf is None:
        return {"profiles": []}
    profiles = mf.data["profiles"]
    for name in sorted(profiles):
        cycle = _inheritance_cycle(profiles, name)
        if cycle:
            raise DependencyError({"error": "circular_inheritance", "cycle": cycle})
    known = discovered_modules(configs)
    resolved = {n: resolve_profile(profiles, n) for n in profiles}
    for name in sorted(profiles):
        _check_profile(name, resolved[name], known)
    return {
        "profiles": [{"name": n, "modules": sorted(resolved[n])} for n in sorted(profiles)]
    }


def order_modules(deps, priority=None):
    """Topologically order modules (deps first; ties alphabetical or by `priority`).

    `deps` maps module name -> set of dependency names. Raises DependencyError.
    """
    if priority is None:
        key = lambda n: n  # noqa: E731
    else:
        key = lambda n: (priority.get(n, len(priority)), n)  # noqa: E731
    for name in sorted(deps):
        for d in sorted(deps[name]):
            if d not in deps:
                raise DependencyError({"error": "missing_dependency", "module": name, "missing": d})
    remaining = {n: set(ds) for n, ds in deps.items()}
    dependents = {n: set() for n in deps}
    for n, ds in deps.items():
        for d in ds:
            dependents[d].add(n)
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
    if len(order) < len(deps):
        done = set(order)
        left = {n for n in deps if n not in done}
        # every node left has at least one dependency also left: walk until repeat
        node = min(left)
        path, seen = [], {}
        while node not in seen:
            seen[node] = len(path)
            path.append(node)
            node = min(d for d in deps[node] if d in left)
        cycle = path[seen[node]:] + [node]
        raise DependencyError({"error": "circular_dependency", "cycle": cycle})
    return order


class ConflictError(Exception):
    def __init__(self, conflicts):
        super().__init__("conflict")
        self.conflicts = conflicts


def _find_conflicts(modules):
    by_dest = {}
    for mod in modules:
        for act in mod["actions"]:
            if act["type"] not in ("link", "copy"):
                continue
            key = os.path.normpath(act["destination"])
            by_dest.setdefault(key, []).append(
                {"module": mod["name"], "type": act["type"], "source": act["source"]}
            )
    conflicts = []
    for dest in sorted(by_dest):
        srcs = by_dest[dest]
        if len(srcs) < 2:
            continue
        srcs.sort(key=lambda s: (s["module"], s["source"], s["type"]))
        conflicts.append({"destination": dest, "sources": srcs})
    return conflicts


def build_plan(base, os_filter=None, module_filter=None, os_version=None, profile=None):
    if os_version is not None and os_version not in OS_VERSIONS:
        raise PlanError("unknown_os_version", "unknown version '%s'" % os_version)
    payload, configs = validate_tree(base)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    if not configs:
        raise PlanError("no_configs", "no valid rig config files discovered in '%s'" % base)
    home = os.environ.get("HOME") or os.path.expanduser("~")

    priority = None
    if profile is not None:
        mf = find_manifest(configs)
        if mf is None:
            raise PlanError("no_manifest", "no manifest found but --profile was specified")
        profiles = mf.data["profiles"]
        if profile not in profiles:
            raise PlanError("unknown_profile", "unknown profile '%s'" % profile)
        known = discovered_modules(configs)
        selected = resolve_profile(profiles, profile)
        _check_profile(profile, selected, known)
        if module_filter is not None:
            selected = [m for m in selected if m in module_filter]
        mod_deps = {}
        for cf in configs:
            if cf.module_name in known and cf.data.get("schema") in MODULE_SCHEMAS:
                mod_deps.setdefault(cf.module_name, []).extend(cf.data.get("depends_on") or [])
        seen = set(selected)
        i = 0
        while i < len(selected):
            for d in mod_deps.get(selected[i], []):
                if d in known and d not in seen:
                    seen.add(d)
                    selected.append(d)
            i += 1
        module_filter = seen
        priority = {m: idx for idx, m in enumerate(selected)}

    # group contributing configs per module directory
    groups = {}
    for cf in configs:
        name = cf.module_name
        if name is None:
            continue
        schema = cf.data.get("schema")
        if module_filter is not None and name not in module_filter:
            continue
        if schema == "module":
            osv = cf.data.get("os")
            if os_filter is not None and osv is not None and osv.get("name") != os_filter:
                continue
        elif schema == "dock":
            if os_filter is not None and os_filter != "macos":
                continue
        elif schema not in ("preferences", "environments"):
            continue
        groups.setdefault(name, []).append(cf)

    planned = {}
    deps = {}
    for name in sorted(groups):
        installs, files, prefs, dock, envs = [], [], [], [], []
        deps[name] = set()
        for cf in groups[name]:
            schema = cf.data["schema"]
            mod_dir = os.path.dirname(cf.abspath)
            deps[name].update(cf.data.get("depends_on") or [])
            if schema == "module":
                i, f = plan_module(name, mod_dir, cf.data, home)
                installs.extend(i)
                files.extend(f)
            elif schema == "preferences":
                prefs.extend(plan_preferences(cf.data, os_version))
            elif schema == "dock":
                dock.append({"type": "configure_dock", "items": list(cf.data["items"])})
            elif schema == "environments":
                envs.extend(plan_environments(cf.data))
        planned[name] = installs + files + prefs + dock + envs

    result = [{"name": n, "actions": planned[n]} for n in order_modules(deps, priority)]

    conflicts = _find_conflicts(result)
    if conflicts:
        raise ConflictError(conflicts)
    return {"modules": result}


# ------------------------------------------------------------ CLI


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
    args = parser.parse_args(argv)

    base = os.path.abspath(args.dir)
    if args.command == "validate":
        payload, _ = validate_tree(base)
        print(json.dumps(payload))
        return 0 if payload["valid"] else 1

    try:
        if args.command == "list-profiles":
            plan = list_profiles(base)
        else:
            plan = build_plan(
                base,
                os_filter=args.os_name,
                module_filter=set(args.modules) if args.modules is not None else None,
                os_version=args.os_version,
                profile=args.profile,
            )
    except ConflictError as exc:
        sys.stderr.write(json.dumps({"error": "conflict", "conflicts": exc.conflicts}) + "\n")
        return 1
    except DependencyError as exc:
        sys.stderr.write(json.dumps(exc.payload) + "\n")
        return 1
    except PlanError as exc:
        sys.stderr.write(json.dumps({"error": exc.kind, "details": exc.details}) + "\n")
        return 1
    print(json.dumps(plan))
    return 0


if __name__ == "__main__":
    sys.exit(main())
