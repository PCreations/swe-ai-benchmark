#!/usr/bin/env python3
"""rig: dry-run system provisioning planner."""
import argparse
import json
import os
import sys

import yaml

CONFIG_EXTS = (".yaml", ".yml", ".json")
OS_NAMES = ("macos", "linux")
MANAGERS = ("brew", "apt", "yum")
ACTION_TYPES = ("link", "copy", "run")
SCHEMAS = ("module", "preferences", "dock", "environments", "manifest")
VALUE_TYPES = ("bool", "int", "string", "float")
OS_VERSIONS = ("yosemite", "el_capitan", "sierra", "high_sierra", "mojave",
               "catalina", "big_sur", "monterey", "ventura", "sonoma")
_MISSING = object()


# ---------------------------------------------------------------- discovery

def discover(root):
    """Return list of dicts: {path, abspath, data, parse_error} for rig configs."""
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(filenames):
            if not name.lower().endswith(CONFIG_EXTS):
                continue
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            try:
                with open(full, "r", encoding="utf-8") as fh:
                    text = fh.read()
                if name.lower().endswith(".json"):
                    data = json.loads(text)
                else:
                    data = yaml.safe_load(text)
            except Exception as exc:  # parse error
                msg = str(exc).strip().splitlines()
                msg = " ".join(m.strip() for m in msg) if msg else type(exc).__name__
                found.append({"path": rel, "abspath": full, "data": None,
                              "parse_error": "parse error: %s" % msg})
                continue
            if not isinstance(data, dict) or "version" not in data:
                continue
            found.append({"path": rel, "abspath": full, "data": data,
                          "parse_error": None})
    found.sort(key=lambda f: f["path"])
    return found


def module_name_of(rel_path):
    d = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
    return d


# ---------------------------------------------------------------- validation

def _is_str(v):
    return isinstance(v, str)


def _check_str_list(errors, field, value):
    if not isinstance(value, list):
        errors.append("%s: must be a list" % field)
        return
    for i, item in enumerate(value):
        if not isinstance(item, str):
            errors.append("%s[%d]: must be a string" % (field, i))
        elif item.strip() == "":
            errors.append("%s[%d]: must be a non-empty string" % (field, i))


def _validate_preferences(errors, data):
    prefs = data.get("preferences", _MISSING)
    if prefs is _MISSING:
        errors.append("preferences: required")
        return
    if not isinstance(prefs, list):
        errors.append("preferences: must be a list")
        return
    for i, pref in enumerate(prefs):
        p = "preferences[%d]" % i
        if not isinstance(pref, dict):
            errors.append("%s: must be an object" % p)
            continue
        for field in ("name", "domain", "key", "apply_command"):
            v = pref.get(field, _MISSING)
            if v is _MISSING:
                errors.append("%s.%s: required" % (p, field))
            elif not _is_str(v):
                errors.append("%s.%s: must be a string" % (p, field))
            elif v.strip() == "":
                errors.append("%s.%s: must be a non-empty string" % (p, field))
        if "value" not in pref:
            errors.append("%s.value: required" % p)
        vt = pref.get("value_type", _MISSING)
        if vt is _MISSING:
            errors.append("%s.value_type: required" % p)
        elif not _is_str(vt) or vt not in VALUE_TYPES:
            errors.append("%s.value_type: must be 'bool', 'int', 'string', or "
                          "'float', got '%s'" % (p, vt))
        for field in ("check_command", "expected_state"):
            if field in pref and not _is_str(pref[field]):
                errors.append("%s.%s: must be a string" % (p, field))
        good = {}
        for field in ("min_version", "max_version"):
            if field in pref:
                v = pref[field]
                if not _is_str(v) or v not in OS_VERSIONS:
                    errors.append("%s.%s: unknown version '%s'" % (p, field, v))
                else:
                    good[field] = v
        if len(good) == 2 and (OS_VERSIONS.index(good["min_version"]) >
                               OS_VERSIONS.index(good["max_version"])):
            errors.append("%s: min_version '%s' is later than max_version '%s'"
                          % (p, good["min_version"], good["max_version"]))
        if "enabled" in pref and not isinstance(pref["enabled"], bool):
            errors.append("%s.enabled: must be a boolean" % p)


def _validate_dock(errors, data):
    if data.get("os") != "macos":
        errors.append("dock: 'os' is required and must be 'macos'")
    items = data.get("items", _MISSING)
    if items is _MISSING:
        errors.append("dock.items: required")
    elif not isinstance(items, list) or not items:
        errors.append("dock.items: must be a non-empty list of strings")
    else:
        for i, item in enumerate(items):
            if not _is_str(item):
                errors.append("dock.items[%d]: must be a string" % i)


def _nonempty_str(errors, field, v):
    if v is _MISSING:
        errors.append("%s: required" % field)
    elif not _is_str(v) or v.strip() == "":
        errors.append("%s: must be a non-empty string" % field)
        return False
    else:
        return True
    return False


def _validate_environments(errors, data):
    envs = data.get("environments", _MISSING)
    if envs is _MISSING:
        errors.append("environments: required")
        return
    if not isinstance(envs, list) or not envs:
        errors.append("environments: must be a non-empty list")
        return
    for i, env in enumerate(envs):
        p = "environments[%d]" % i
        if not isinstance(env, dict):
            errors.append("%s: must be an object" % p)
            continue
        _nonempty_str(errors, p + ".language", env.get("language", _MISSING))
        versions = env.get("versions", _MISSING)
        good_versions = []
        if versions is _MISSING:
            errors.append("%s.versions: required" % p)
        elif not isinstance(versions, list) or not versions:
            errors.append("%s.versions: must be a non-empty list of strings" % p)
        else:
            for j, v in enumerate(versions):
                if _nonempty_str(errors, "%s.versions[%d]" % (p, j), v):
                    good_versions.append(v)
        mgr = env.get("manager", _MISSING)
        if mgr is _MISSING:
            errors.append("%s.manager: required" % p)
            continue
        if not isinstance(mgr, dict):
            errors.append("%s.manager: must be an object" % p)
            continue
        _nonempty_str(errors, p + ".manager.name", mgr.get("name", _MISSING))
        plugins = mgr.get("plugins", _MISSING)
        if plugins is _MISSING:
            continue
        if not isinstance(plugins, list):
            errors.append("%s.manager.plugins: must be a list" % p)
            continue
        for m, plug in enumerate(plugins):
            pp = "%s.manager.plugins[%d]" % (p, m)
            if not isinstance(plug, dict):
                errors.append("%s: must be an object" % pp)
                continue
            _nonempty_str(errors, pp + ".name", plug.get("name", _MISSING))
            venvs = plug.get("virtual_environments", _MISSING)
            if venvs is _MISSING:
                continue
            if not isinstance(venvs, list):
                errors.append("%s.virtual_environments: must be a list" % pp)
                continue
            for k, ve in enumerate(venvs):
                vp = "%s.virtual_environments[%d]" % (pp, k)
                if not isinstance(ve, dict):
                    errors.append("%s: must be an object" % vp)
                    continue
                ver = ve.get("version", _MISSING)
                if ver is _MISSING:
                    errors.append("%s.version: required" % vp)
                elif not _is_str(ver) or ver not in good_versions:
                    errors.append("%s.version: '%s' is not in the environment's "
                                  "versions list" % (vp, ver))
                _nonempty_str(errors, vp + ".name", ve.get("name", _MISSING))


def _validate_manifest(errors, data):
    profiles = data.get("profiles", _MISSING)
    if profiles is _MISSING:
        errors.append("profiles: required")
        return
    if not isinstance(profiles, dict) or not profiles:
        errors.append("profiles: must be a non-empty object")
        return
    for name, prof in profiles.items():
        p = "profiles.%s" % name
        if not isinstance(prof, dict):
            errors.append("%s: must be an object" % p)
            continue
        mods = prof.get("modules", _MISSING)
        if mods is _MISSING:
            errors.append("%s.modules: required" % p)
        elif not isinstance(mods, list) or not mods:
            errors.append("%s.modules: must be a non-empty list" % p)
        else:
            for i, m in enumerate(mods):
                if not _is_str(m) or m.strip() == "":
                    errors.append("%s.modules[%d]: must be a non-empty string"
                                  % (p, i))
        if "extends" in prof:
            ext = prof["extends"]
            if not _is_str(ext) or ext.strip() == "":
                errors.append("%s.extends: must be a non-empty string" % p)
            elif ext not in profiles:
                errors.append("%s.extends: unknown profile '%s'" % (p, ext))


def _validate_depends_on(errors, data):
    deps = data.get("depends_on", _MISSING)
    if deps is _MISSING:
        return
    if not isinstance(deps, list):
        errors.append("depends_on: must be a list")
        return
    for i, d in enumerate(deps):
        if not _is_str(d) or d.strip() == "":
            errors.append("depends_on[%d]: must be a non-empty string" % i)


def validate_config(data):
    errors = _validate_config_body(data)
    _validate_depends_on(errors, data)
    return errors


def _validate_config_body(data):
    errors = []

    # 2. version
    version = data.get("version", _MISSING)
    if version is _MISSING:
        errors.append("version: required")
    elif not _is_str(version):
        errors.append("version: must be a string")
    elif version != "1":
        errors.append("unsupported version '%s'" % version)

    # 3. schema
    schema = data.get("schema", _MISSING)
    if schema is _MISSING:
        errors.append("schema: required")
    elif not _is_str(schema):
        errors.append("schema: must be a string")
    elif schema not in SCHEMAS:
        errors.append("schema: unrecognized schema '%s'" % schema)

    if schema == "preferences":
        _validate_preferences(errors, data)
        return errors
    if schema == "dock":
        _validate_dock(errors, data)
        return errors
    if schema == "environments":
        _validate_environments(errors, data)
        return errors
    if schema == "manifest":
        _validate_manifest(errors, data)
        return errors

    # 4-8. os
    osv = data.get("os", _MISSING)
    if osv is not _MISSING:
        if not isinstance(osv, dict):
            errors.append("os: must be an object")
        else:
            name = osv.get("name", _MISSING)
            if name is _MISSING:
                errors.append("os.name: required")
            elif not _is_str(name):
                errors.append("os.name: must be a string")
            elif name not in OS_NAMES:
                errors.append("os.name: must be one of 'macos', 'linux' (got '%s')" % name)

            pm = osv.get("package_manager", _MISSING)
            needs_pm = "packages" in osv or "applications" in osv
            if pm is _MISSING:
                if needs_pm:
                    errors.append("os.package_manager: required when packages "
                                  "or applications are present")
            elif not _is_str(pm):
                errors.append("os.package_manager: must be a string")
            elif pm not in MANAGERS:
                errors.append("os.package_manager: must be one of 'brew', 'apt', 'yum' (got '%s')" % pm)

            if "packages" in osv:
                _check_str_list(errors, "os.packages", osv["packages"])
            if "applications" in osv:
                _check_str_list(errors, "os.applications", osv["applications"])

    # 9-13. actions
    actions = data.get("actions", _MISSING)
    if actions is not _MISSING:
        if not isinstance(actions, list):
            errors.append("actions: must be a list")
        else:
            for i, act in enumerate(actions):
                p = "actions[%d]" % i
                if not isinstance(act, dict):
                    errors.append("%s: must be an object" % p)
                    continue
                atype = act.get("type", _MISSING)
                if atype is _MISSING:
                    errors.append("%s.type: required" % p)
                    atype = None
                elif not _is_str(atype):
                    errors.append("%s.type: must be a string" % p)
                    atype = None
                elif atype not in ACTION_TYPES:
                    errors.append("%s.type: unknown action type '%s'" % (p, atype))
                    atype = None

                src = act.get("source", _MISSING)
                wildcard = False
                if src is _MISSING:
                    errors.append("%s.source: required" % p)
                elif not _is_str(src):
                    errors.append("%s.source: must be a string" % p)
                elif src == "":
                    errors.append("%s.source: must be a non-empty string" % p)
                elif src == "*":
                    wildcard = True
                elif src.startswith("/"):
                    errors.append("%s.source: must be module-relative" % p)

                dest = act.get("destination", _MISSING)
                if dest is _MISSING:
                    if atype in ("link", "copy"):
                        errors.append("%s.destination: required" % p)
                elif not _is_str(dest):
                    errors.append("%s.destination: must be a string" % p)
                elif not (dest.startswith("/") or dest.startswith("~")):
                    errors.append("%s.destination: must start with '/' or '~'" % p)
                elif wildcard and not dest.endswith("/"):
                    errors.append("%s.destination: must end with '/' for "
                                  "wildcard source" % p)

                for flag in ("hidden", "elevated"):
                    if flag in act and not isinstance(act[flag], bool):
                        errors.append("%s.%s: must be a boolean" % (p, flag))
    return errors


def run_validation(root):
    configs = discover(root)
    results = {}
    for cfg in configs:
        if cfg["parse_error"]:
            results[cfg["path"]] = [cfg["parse_error"]]
        else:
            results[cfg["path"]] = validate_config(cfg["data"])

    # 14. duplicate module schema
    seen = {}
    for cfg in configs:
        data = cfg["data"]
        if not isinstance(data, dict) or data.get("schema") != "module":
            continue
        mod = module_name_of(cfg["path"])
        if mod == "":
            continue
        if mod in seen:
            results[cfg["path"]].append(
                "duplicate 'module' schema in '%s'" % mod)
        else:
            seen[mod] = cfg["path"]

    docks = [c for c in configs if isinstance(c["data"], dict)
             and c["data"].get("schema") == "dock"]
    if len(docks) > 1:
        for cfg in docks:
            results[cfg["path"]].append(
                "multiple 'dock' schemas found — only one is allowed")

    manifests = [c for c in configs if isinstance(c["data"], dict)
                 and c["data"].get("schema") == "manifest"]
    root_manifests = []
    for cfg in manifests:
        mod = module_name_of(cfg["path"])
        if mod != "":
            results[cfg["path"]].append(
                "manifest schema must be in the root directory, found in '%s'"
                % mod)
        else:
            root_manifests.append(cfg)
    if len(root_manifests) > 1:
        for cfg in root_manifests:
            results[cfg["path"]].append(
                "multiple 'manifest' schemas found — only one is allowed")

    files = []
    all_valid = True
    for cfg in configs:
        errs = results[cfg["path"]]
        entry = {"path": cfg["path"], "valid": not errs}
        if errs:
            entry["errors"] = errs
            all_valid = False
        files.append(entry)
    return {"valid": all_valid, "files": files}, configs


# ---------------------------------------------------------------- planning

class PlanError(Exception):
    def __init__(self, kind, details):
        super().__init__(details)
        self.kind = kind
        self.details = details


def expand_home(path):
    if path.startswith("~"):
        home = os.environ.get("HOME") or os.path.expanduser("~")
        rest = path[1:]
        if rest and not rest.startswith("/"):
            rest = "/" + rest
        return home.rstrip("/") + rest if rest else home
    return path


def apply_hidden(dest):
    head, tail = dest.rsplit("/", 1) if "/" in dest else ("", dest)
    if tail and not tail.startswith("."):
        tail = "." + tail
    return head + "/" + tail if "/" in dest else tail


def wildcard_files(moddir):
    out = []
    try:
        names = os.listdir(moddir)
    except OSError:
        return out
    for n in sorted(names):
        if n.startswith("."):
            continue
        if n.lower().endswith(CONFIG_EXTS):
            continue
        if os.path.isdir(os.path.join(moddir, n)):
            continue
        if not os.path.isfile(os.path.join(moddir, n)):
            continue
        out.append(n)
    return out


def file_action(atype, src, dest, hidden, elevated):
    entry = {"type": atype, "source": src}
    if atype != "run":
        d = expand_home(dest)
        if len(d) > 1:
            d = d.rstrip("/") or "/"
        if hidden:
            d = apply_hidden(d)
        entry["destination"] = d
    entry["elevated"] = elevated
    return entry


def build_module(name, moddir, data):
    actions = []
    osv = data.get("os") or {}
    pm = osv.get("package_manager")
    for pkg in sorted(osv.get("packages") or []):
        actions.append({"type": "install_package", "manager": pm, "package": pkg})
    for app in sorted(osv.get("applications") or []):
        actions.append({"type": "install_application", "manager": pm,
                        "application": app})
    for act in data.get("actions") or []:
        atype = act["type"]
        src = act["source"]
        dest = act.get("destination")
        hidden = act.get("hidden", False)
        elevated = act.get("elevated", False)
        if src == "*":
            for fn in wildcard_files(moddir):
                d = (dest + fn) if dest is not None else None
                actions.append(file_action(atype, os.path.join(moddir, fn), d,
                                           hidden, elevated))
        else:
            spath = os.path.normpath(os.path.join(moddir, src))
            if not os.path.exists(spath):
                raise PlanError("file_not_found",
                                "module '%s': missing source file '%s'" % (name, src))
            actions.append(file_action(atype, spath, dest, hidden, elevated))
    return {"name": name, "actions": actions}


def make_plan(root, os_filter, module_filter, os_version=None, profile=None):
    if os_version is not None and os_version not in OS_VERSIONS:
        raise PlanError("unknown_os_version",
                        "unknown version '%s'" % os_version)
    payload, configs = run_validation(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    if not configs:
        raise PlanError("no_configs", "no valid rig config files discovered in '%s'" % root)

    abs_root = os.path.abspath(root)
    modules = collect_modules(configs)

    rank = None
    if profile is not None:
        manifest = find_manifest(configs)
        if manifest is None:
            raise PlanError("no_manifest",
                            "no manifest found but --profile was specified")
        profiles = manifest.get("profiles") or {}
        if profile not in profiles:
            raise PlanError("unknown_profile", "unknown profile '%s'" % profile)
        resolved = resolve_profile(profiles, profile)
        check_all_profiles(profiles, modules)
        selected = [m for m in resolved
                    if module_filter is None or m in module_filter]
        seen = set(selected)
        i = 0
        while i < len(selected):
            for d in sorted(modules[selected[i]]["deps"]):
                if d in modules and d not in seen:
                    seen.add(d)
                    selected.append(d)
            i += 1
        module_filter = seen
        rank = {m: idx for idx, m in enumerate(selected)}

    out = []
    for name in sorted(modules):
        entry = modules[name]
        if module_filter is not None and name not in module_filter:
            continue
        data = entry["module"]
        if os_filter is not None and data is not None:
            osv = data.get("os")
            if osv is not None and osv.get("name") != os_filter:
                continue
        dock = entry["dock"]
        if dock is not None and os_filter is not None and os_filter != "macos":
            dock = None
        if (data is None and dock is None and not entry["has_prefs"]
                and not entry["has_envs"]):
            # dock-only module excluded by --os
            continue
        moddir = os.path.join(abs_root, *name.split("/"))
        mod = build_module(name, moddir, data or {})
        for pref in entry["prefs"]:
            if not pref_included(pref, os_version):
                continue
            mod["actions"].append(pref_action(pref))
        if dock is not None:
            mod["actions"].append({"type": "configure_dock",
                                   "items": list(dock["items"])})
        mod["actions"].extend(env_actions(entry["envs"]))
        out.append(mod)

    out = order_modules(out, {m["name"]: modules[m["name"]]["deps"] for m in out},
                        rank)
    check_conflicts(out)
    return {"modules": out}


def find_manifest(configs):
    for cfg in configs:
        data = cfg["data"]
        if (isinstance(data, dict) and data.get("schema") == "manifest"
                and module_name_of(cfg["path"]) == ""):
            return data
    return None


def resolve_profile(profiles, name):
    """Return ordered, deduplicated module list; raise on cycles."""
    chain, pos = [], {}
    cur = name
    while cur is not None:
        if cur in pos:
            cycle = chain[pos[cur]:]
            raise GraphError({"error": "circular_inheritance",
                              "cycle": cycle + [cycle[0]]})
        pos[cur] = len(chain)
        chain.append(cur)
        cur = (profiles.get(cur) or {}).get("extends")
    out, seen = [], set()
    for prof in reversed(chain):
        for m in (profiles[prof].get("modules") or []):
            if m not in seen:
                seen.add(m)
                out.append(m)
    return out


def check_all_profiles(profiles, modules):
    """Resolve every profile; raise for cycles or the alphabetically first
    profile referencing missing modules. Returns name -> resolved list."""
    resolved = {}
    for name in sorted(profiles):
        resolved[name] = resolve_profile(profiles, name)
    for name in sorted(profiles):
        missing = sorted(m for m in set(resolved[name]) if m not in modules)
        if missing:
            raise GraphError({"error": "invalid_profile", "profile": name,
                              "missing_modules": missing})
    return resolved


def list_profiles(root):
    payload, configs = run_validation(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    manifest = find_manifest(configs)
    if manifest is None:
        return {"profiles": []}
    profiles = manifest.get("profiles") or {}
    modules = collect_modules(configs)
    resolved = check_all_profiles(profiles, modules)
    return {"profiles": [{"name": n, "modules": sorted(resolved[n])}
                         for n in sorted(profiles)]}


def collect_modules(configs):
    modules = {}
    for cfg in configs:
        data = cfg["data"]
        schema = data.get("schema")
        name = module_name_of(cfg["path"])
        if name == "":
            continue
        entry = modules.setdefault(name, {"module": None, "prefs": [],
                                          "has_prefs": False,
                                          "dock": None, "envs": [],
                                          "has_envs": False, "deps": set()})
        deps = data.get("depends_on")
        if isinstance(deps, list):
            entry["deps"].update(deps)
        if schema == "module":
            entry["module"] = data
        elif schema == "preferences":
            entry["has_prefs"] = True
            entry["prefs"].extend(data.get("preferences") or [])
        elif schema == "dock":
            entry["dock"] = data
        elif schema == "environments":
            entry["has_envs"] = True
            entry["envs"].extend(data.get("environments") or [])

    return modules


def env_actions(envs):
    actions = []
    for env in envs:
        lang = env["language"]
        mgr = env["manager"]["name"]
        for ver in env["versions"]:
            actions.append({"type": "install_runtime", "language": lang,
                            "version": ver, "manager": mgr})
        plugins = env["manager"].get("plugins") or []
        for plug in plugins:
            actions.append({"type": "install_plugin", "manager": mgr,
                            "plugin": plug["name"]})
        for plug in plugins:
            for ve in plug.get("virtual_environments") or []:
                actions.append({"type": "create_virtual_env", "language": lang,
                                "manager": mgr, "plugin": plug["name"],
                                "version": ve["version"], "name": ve["name"]})
    return actions


class GraphError(Exception):
    def __init__(self, payload):
        super().__init__(payload["error"])
        self.payload = payload


def order_modules(mods, deps, rank=None):
    import heapq
    by_name = {m["name"]: m for m in mods}
    for name in sorted(by_name):
        for d in sorted(deps[name]):
            if d not in by_name:
                raise GraphError({"error": "missing_dependency",
                                  "module": name, "missing": d})
    indeg = {n: len(deps[n]) for n in by_name}
    rdeps = {n: [] for n in by_name}
    for n in by_name:
        for d in deps[n]:
            rdeps[d].append(n)
    def key(n):
        if rank is None:
            return (0, n)
        return (rank.get(n, len(rank)), n)
    heap = [(key(n), n) for n in by_name if indeg[n] == 0]
    heapq.heapify(heap)
    order = []
    while heap:
        _, n = heapq.heappop(heap)
        order.append(n)
        for r in rdeps[n]:
            indeg[r] -= 1
            if indeg[r] == 0:
                heapq.heappush(heap, (key(r), r))
    if len(order) < len(by_name):
        remaining = set(by_name) - set(order)
        raise GraphError({"error": "circular_dependency",
                          "cycle": find_cycle(remaining, deps)})
    return [by_name[n] for n in order]


def find_cycle(nodes, deps):
    # Every remaining node has an unresolved dep within `nodes`; walk until repeat.
    start = sorted(nodes)[0]
    path, pos = [], {}
    cur = start
    while cur not in pos:
        pos[cur] = len(path)
        path.append(cur)
        cur = sorted(d for d in deps[cur] if d in nodes)[0]
    cycle = path[pos[cur]:]
    return cycle + [cycle[0]]


def pref_included(pref, os_version):
    if pref.get("enabled", True) is False:
        return False
    if os_version is None:
        return True
    idx = OS_VERSIONS.index(os_version)
    lo = OS_VERSIONS.index(pref["min_version"]) if "min_version" in pref else 0
    hi = (OS_VERSIONS.index(pref["max_version"]) if "max_version" in pref
          else len(OS_VERSIONS) - 1)
    return lo <= idx <= hi


def pref_action(pref):
    act = {"type": "set_preference"}
    for field in ("name", "domain", "key", "value", "value_type",
                  "apply_command"):
        act[field] = pref[field]
    if "check_command" in pref:
        act["check_command"] = pref["check_command"]
        if "expected_state" in pref:
            act["expected_state"] = pref["expected_state"]
    return act


class ConflictError(Exception):
    def __init__(self, conflicts):
        super().__init__("conflict")
        self.conflicts = conflicts


def check_conflicts(modules):
    by_dest = {}
    for mod in modules:
        for act in mod["actions"]:
            if act["type"] not in ("link", "copy"):
                continue
            by_dest.setdefault(act["destination"], []).append(
                {"module": mod["name"], "type": act["type"],
                 "source": act["source"]})
    conflicts = []
    for dest in sorted(by_dest):
        srcs = by_dest[dest]
        if len(srcs) < 2:
            continue
        srcs.sort(key=lambda s: (s["module"], s["source"], s["type"]))
        conflicts.append({"destination": dest, "sources": srcs})
    if conflicts:
        raise ConflictError(conflicts)


# ---------------------------------------------------------------- build

INSTALLER_NAME = "install.sh"


def _q(s):
    import shlex
    return shlex.quote(str(s))


def select_build_plans(root, os_name, os_version, profile):
    """Validate everything and return list of (profile_name, plan) sorted by
    profile. Raises the usual plan errors; never touches the filesystem."""
    if os_version is not None and os_version not in OS_VERSIONS:
        raise PlanError("unknown_os_version", "unknown version '%s'" % os_version)
    payload, configs = run_validation(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    if not configs:
        raise PlanError("no_configs",
                        "no valid rig config files discovered in '%s'" % root)
    if profile is not None:
        return [(profile, make_plan(root, os_name, None, os_version, profile))]
    manifest = find_manifest(configs)
    if manifest is None:
        return [("default", make_plan(root, os_name, None, os_version, None))]
    profiles = manifest.get("profiles") or {}
    modules = collect_modules(configs)
    resolved = {n: resolve_profile(profiles, n) for n in sorted(profiles)}
    extended = set()
    for prof in profiles.values():
        if isinstance(prof, dict) and prof.get("extends") is not None:
            extended.add(prof["extends"])
    leaves = sorted(n for n in profiles if n not in extended)
    for name in leaves:
        missing = sorted(m for m in set(resolved[name]) if m not in modules)
        if missing:
            raise GraphError({"error": "invalid_profile", "profile": name,
                              "missing_modules": missing})
    return [(name, make_plan(root, os_name, None, os_version, name))
            for name in leaves]


def _package_rel(abs_root, module, source):
    rel = os.path.relpath(source, abs_root).replace(os.sep, "/")
    if rel.startswith("../") or rel == "..":
        rel = "%s/_external/%s" % (module, os.path.basename(source))
    return rel


def _action_lines(act, relsrc):
    t = act["type"]
    if t == "install_package":
        return "install_package %s %s" % (act["manager"], act["package"])
    if t == "install_application":
        return "install_application %s %s" % (act["manager"], act["application"])
    if t in ("link", "copy"):
        return "%s %s %s" % (t, relsrc, act["destination"])
    if t == "run":
        return "run %s" % relsrc
    if t == "set_preference":
        return "set_preference %s" % act["name"]
    if t == "configure_dock":
        return "configure_dock %d items" % len(act["items"])
    if t == "install_runtime":
        return "install_runtime %s %s %s" % (act["manager"], act["language"],
                                             act["version"])
    if t == "install_plugin":
        return "install_plugin %s %s" % (act["manager"], act["plugin"])
    if t == "create_virtual_env":
        return "create_virtual_env %s %s %s" % (act["manager"], act["plugin"],
                                                act["name"])
    return t


def _action_command(act, relsrc):
    t = act["type"]
    if t == "install_package":
        return "rig_install_package %s %s" % (_q(act["manager"]), _q(act["package"]))
    if t == "install_application":
        return "rig_install_application %s %s" % (_q(act["manager"]),
                                                  _q(act["application"]))
    if t in ("link", "copy"):
        return "rig_%s %s %s %s" % (t, _q(relsrc), _q(act["destination"]),
                                    "1" if act.get("elevated") else "0")
    if t == "run":
        return "rig_run %s %s" % (_q(relsrc), "1" if act.get("elevated") else "0")
    if t == "set_preference":
        has_check = "check_command" in act and "expected_state" in act
        return "rig_set_preference %s %s %s %s" % (
            _q(act["apply_command"]), "1" if has_check else "0",
            _q(act.get("check_command", "")), _q(act.get("expected_state", "")))
    if t == "configure_dock":
        return "rig_configure_dock" + "".join(" " + _q(i) for i in act["items"])
    if t == "install_runtime":
        return "rig_install_runtime %s %s %s" % (_q(act["manager"]),
                                                 _q(act["language"]),
                                                 _q(act["version"]))
    if t == "install_plugin":
        return "rig_install_plugin %s %s" % (_q(act["manager"]), _q(act["plugin"]))
    if t == "create_virtual_env":
        return "rig_create_virtual_env %s %s %s %s %s" % (
            _q(act["manager"]), _q(act["plugin"]), _q(act["language"]),
            _q(act["version"]), _q(act["name"]))
    return ":"


INSTALLER_HEADER = r'''#!/usr/bin/env bash
# Generated by rig. Standalone installer for profile %(profile)s (os: %(os)s).
set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
cd "$SCRIPT_DIR" || exit 1

RIG_TARGET_OS=%(os_q)s
DRY_RUN=0
for arg in "$@"; do
  case "$arg" in
    --dry-run|-n) DRY_RUN=1 ;;
    -h|--help) echo "usage: $0 [--dry-run]"; exit 0 ;;
  esac
done

RIG_FAILED=0

rig_log() { printf '[rig] %%s\n' "$*" >&2; }

rig_root() {
  if [ "$(id -u)" = "0" ]; then "$@"; else sudo "$@"; fi
}

rig_maybe_root() {
  local elevated="$1"; shift
  if [ "$elevated" = "1" ]; then rig_root "$@"; else "$@"; fi
}

rig_pkg() {
  local manager="$1" kind="$2" name="$3"
  case "$manager" in
    brew)
      if [ "$kind" = "application" ]; then brew install --cask "$name"
      else brew install "$name"; fi ;;
    apt) rig_root env DEBIAN_FRONTEND=noninteractive apt-get install -y "$name" ;;
    yum) rig_root yum install -y "$name" ;;
    *) "$manager" install "$name" ;;
  esac
}

rig_install_package() { rig_pkg "$1" package "$2"; }
rig_install_application() { rig_pkg "$1" application "$2"; }

rig_link() {
  local src="$SCRIPT_DIR/$1" dest="$2" elevated="$3"
  rig_maybe_root "$elevated" mkdir -p "$(dirname "$dest")" || return 1
  if [ -d "$dest" ] && [ ! -L "$dest" ]; then
    rig_maybe_root "$elevated" rm -rf "$dest" || return 1
  fi
  rig_maybe_root "$elevated" ln -sfn "$src" "$dest"
}

rig_copy() {
  local src="$SCRIPT_DIR/$1" dest="$2" elevated="$3"
  rig_maybe_root "$elevated" mkdir -p "$(dirname "$dest")" || return 1
  if [ -L "$dest" ] || { [ -d "$dest" ] && [ ! -d "$src" ]; }; then
    rig_maybe_root "$elevated" rm -rf "$dest" || return 1
  fi
  if [ -d "$src" ]; then
    rig_maybe_root "$elevated" rm -rf "$dest" || return 1
    rig_maybe_root "$elevated" cp -R "$src" "$dest"
  else
    rig_maybe_root "$elevated" cp -f "$src" "$dest"
  fi
}

rig_run() {
  local src="$SCRIPT_DIR/$1" elevated="$2"
  if [ -x "$src" ]; then
    rig_maybe_root "$elevated" "$src"
  else
    rig_maybe_root "$elevated" bash "$src"
  fi
}

rig_set_preference() {
  local apply="$1" has_check="$2" check="$3" expected="$4"
  if [ "$has_check" = "1" ]; then
    local current
    current="$(bash -c "$check" 2>/dev/null)"
    if [ "$current" = "$expected" ]; then
      return 0
    fi
  fi
  bash -c "$apply"
}

rig_configure_dock() {
  if [ "$RIG_TARGET_OS" != "macos" ]; then return 0; fi
  if command -v dockutil >/dev/null 2>&1; then
    dockutil --remove all --no-restart >/dev/null 2>&1 || true
    local item
    for item in "$@"; do
      dockutil --add "$item" --no-restart || return 1
    done
  else
    defaults write com.apple.dock persistent-apps -array || return 1
    local item
    for item in "$@"; do
      defaults write com.apple.dock persistent-apps -array-add \
        "<dict><key>tile-data</key><dict><key>file-data</key><dict><key>_CFURLString</key><string>${item}</string><key>_CFURLStringType</key><integer>0</integer></dict></dict></dict>" || return 1
    done
  fi
  killall Dock >/dev/null 2>&1 || true
}

rig_load_manager() {
  case "$1" in
    nvm)
      export NVM_DIR="${NVM_DIR:-$HOME/.nvm}"
      # shellcheck disable=SC1091
      [ -s "$NVM_DIR/nvm.sh" ] && . "$NVM_DIR/nvm.sh" ;;
    asdf)
      if ! command -v asdf >/dev/null 2>&1 && [ -s "$HOME/.asdf/asdf.sh" ]; then
        # shellcheck disable=SC1091
        . "$HOME/.asdf/asdf.sh"
      fi ;;
  esac
}

rig_manager_root() {
  local manager="$1" envroot="" out=""
  case "$manager" in
    pyenv) envroot="${PYENV_ROOT:-}" ;;
    rbenv) envroot="${RBENV_ROOT:-}" ;;
    nodenv) envroot="${NODENV_ROOT:-}" ;;
  esac
  if [ -n "$envroot" ]; then echo "$envroot"; return 0; fi
  if command -v "$manager" >/dev/null 2>&1; then
    out="$("$manager" root 2>/dev/null | head -n 1)" || out=""
    case "$out" in
      /?*) echo "$out"; return 0 ;;
    esac
  fi
  case "$manager" in
    pyenv) echo "${PYENV_ROOT:-$HOME/.pyenv}" ;;
    rbenv) echo "${RBENV_ROOT:-$HOME/.rbenv}" ;;
    nodenv) echo "${NODENV_ROOT:-$HOME/.nodenv}" ;;
    *) echo "$HOME/.$manager" ;;
  esac
}

rig_install_runtime() {
  local manager="$1" language="$2" version="$3"
  rig_load_manager "$manager"
  case "$manager" in
    pyenv|rbenv|nodenv) "$manager" install -s "$version" ;;
    asdf)
      asdf plugin add "$language" >/dev/null 2>&1 || true
      asdf install "$language" "$version" ;;
    nvm) nvm install "$version" ;;
    *) "$manager" install "$version" ;;
  esac
}

rig_install_plugin() {
  local manager="$1" plugin="$2"
  rig_load_manager "$manager"
  case "$manager" in
    pyenv|rbenv|nodenv)
      local org="$manager"
      [ "$manager" = "nodenv" ] && org="nodenv"
      local dir
      dir="$(rig_manager_root "$manager")/plugins/$plugin"
      if [ -d "$dir" ]; then return 0; fi
      mkdir -p "$(dirname "$dir")" || return 1
      git clone "https://github.com/$org/$plugin.git" "$dir" ;;
    asdf)
      asdf plugin add "$plugin" >/dev/null 2>&1 || true ;;
    *) "$manager" plugin add "$plugin" ;;
  esac
}

rig_create_virtual_env() {
  local manager="$1" plugin="$2" language="$3" version="$4" name="$5"
  rig_load_manager "$manager"
  case "$manager" in
    pyenv)
      if pyenv versions --bare 2>/dev/null | grep -qx "$name"; then return 0; fi
      pyenv virtualenv "$version" "$name" ;;
    asdf)
      if command -v "$plugin" >/dev/null 2>&1; then
        "$plugin" create "$name" "$version"
      else
        asdf "$plugin" create "$name" "$version"
      fi ;;
    *) "$manager" "$plugin" "$version" "$name" ;;
  esac
}

rig_do() {
  "$@"
  local rc=$?
  if [ $rc -ne 0 ]; then
    rig_log "action failed (exit $rc): $*"
    RIG_FAILED=1
  fi
}
'''


def generate_installer(profile, os_name, entries):
    """entries: list of (dry_line, command)."""
    out = [INSTALLER_HEADER % {"profile": profile, "os": os_name,
                               "os_q": _q(os_name)}]
    out.append('if [ "$DRY_RUN" = "1" ]; then\n')
    for line, _ in entries:
        out.append("  printf '%%s\\n' %s\n" % _q("[rig] " + line))
    out.append("  exit 0\nfi\n\n")
    for _, cmd in entries:
        out.append("rig_do %s\n" % cmd)
    out.append('\nif [ "$RIG_FAILED" != "0" ]; then exit 1; fi\nexit 0\n')
    return "".join(out)


def _rmpath(path):
    import shutil
    if os.path.islink(path) or os.path.isfile(path):
        os.remove(path)
    elif os.path.isdir(path):
        shutil.rmtree(path)


def _safe_name(text):
    """Filesystem-safe, injective encoding of a name component."""
    out = []
    for ch in str(text):
        if ch.isascii() and (ch.isalnum() or ch in "._-"):
            out.append(ch)
        else:
            out.append("%%%02X" % ord(ch) if ord(ch) < 256
                       else "%%u%04X" % ord(ch))
    res = "".join(out)
    if res in ("", ".", ".."):
        res = res.replace(".", "%2E") or "%00"
    return res


def emit_package(root, out_dir, profile, os_name, os_version, plan, release):
    import shutil
    import tarfile
    abs_root = os.path.abspath(root)
    name = "%s-%s" % (_safe_name(profile), _safe_name(os_name))
    if os_version:
        name += "-" + _safe_name(os_version)
    pkg_dir = os.path.join(out_dir, name)
    entries, files = [], []
    for mod in plan["modules"]:
        for act in mod["actions"]:
            rel = None
            if act["type"] in ("link", "copy", "run"):
                rel = _package_rel(abs_root, mod["name"], act["source"])
                files.append((act["source"], rel))
            entries.append((_action_lines(act, rel), _action_command(act, rel)))
    os.makedirs(out_dir, exist_ok=True)
    _rmpath(pkg_dir)
    os.makedirs(pkg_dir)
    for src, rel in files:
        dest = os.path.join(pkg_dir, *rel.split("/"))
        if os.path.lexists(dest):
            continue
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        if os.path.isdir(src):
            shutil.copytree(src, dest, symlinks=False)
        else:
            shutil.copy2(src, dest)
    inst = os.path.join(pkg_dir, INSTALLER_NAME)
    with open(inst, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(generate_installer(profile, os_name, entries))
    os.chmod(inst, 0o755)
    result = {"profile": profile, "os": os_name, "directory": pkg_dir,
              "modules": [m["name"] for m in plan["modules"]]}
    if release:
        archive = pkg_dir + ".tar.gz"
        _rmpath(archive)
        with tarfile.open(archive, "w:gz") as tf:
            for entry in sorted(os.listdir(pkg_dir)):
                tf.add(os.path.join(pkg_dir, entry), arcname=entry)
        result["archive"] = archive
    return result


def run_build(root, os_name, os_version, profile, output, release):
    if not os_name:
        raise PlanError("missing_flag", "--os is required for build")
    plans = select_build_plans(root, os_name, os_version, profile)
    out_dir = output if output is not None else "build"
    packages = [emit_package(root, out_dir, prof, os_name, os_version, plan,
                             release)
                for prof, plan in sorted(plans, key=lambda p: p[0])]
    return {"packages": packages}


# ---------------------------------------------------------------- CLI

def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig")
    sub = parser.add_subparsers(dest="command")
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

    if args.command == "validate":
        payload, _ = run_validation(args.dir)
        print(json.dumps(payload, indent=2))
        return 0 if payload["valid"] else 1
    if args.command == "plan":
        try:
            plan = make_plan(args.dir, args.os_name,
                             set(args.modules) if args.modules is not None else None,
                             args.os_version, args.profile)
        except GraphError as exc:
            sys.stderr.write(json.dumps(exc.payload, indent=2) + "\n")
            return 1
        except ConflictError as exc:
            sys.stderr.write(json.dumps({"error": "conflict",
                                         "conflicts": exc.conflicts},
                                        indent=2) + "\n")
            return 1
        except PlanError as exc:
            sys.stderr.write(json.dumps({"error": exc.kind, "details": exc.details},
                                        indent=2) + "\n")
            return 1
        print(json.dumps(plan, indent=2))
        return 0
    if args.command in ("list-profiles", "build"):
        try:
            if args.command == "build":
                result = run_build(args.dir, args.os_name, args.os_version,
                                   args.profile, args.output, args.release)
            else:
                result = list_profiles(args.dir)
        except ConflictError as exc:
            sys.stderr.write(json.dumps({"error": "conflict",
                                         "conflicts": exc.conflicts},
                                        indent=2) + "\n")
            return 1
        except GraphError as exc:
            sys.stderr.write(json.dumps(exc.payload, indent=2) + "\n")
            return 1
        except PlanError as exc:
            sys.stderr.write(json.dumps({"error": exc.kind, "details": exc.details},
                                        indent=2) + "\n")
            return 1
        print(json.dumps(result, indent=2))
        return 0
    parser.print_help(sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
