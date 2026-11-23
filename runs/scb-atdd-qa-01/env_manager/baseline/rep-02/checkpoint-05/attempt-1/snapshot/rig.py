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

class Discovered(object):
    def __init__(self, rel, abspath, data=None, parse_error=None):
        self.rel = rel
        self.abspath = abspath
        self.data = data
        self.parse_error = parse_error
        self.errors = []

    @property
    def module_dir(self):
        d = os.path.dirname(self.rel)
        return d  # "" for root


def _load(path):
    with open(path, "rb") as fh:
        raw = fh.read()
    text = raw.decode("utf-8")
    if path.lower().endswith(".json"):
        return json.loads(text)
    return yaml.safe_load(text)


def discover(root):
    found = []
    if not os.path.isdir(root):
        return found
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(filenames):
            if not name.lower().endswith(CONFIG_EXTS):
                continue
            full = os.path.join(dirpath, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            try:
                data = _load(full)
            except Exception as exc:  # noqa: BLE001
                msg = str(exc).strip().replace("\n", " ") or exc.__class__.__name__
                found.append(Discovered(rel, full, parse_error="parse error: " + msg))
                continue
            if isinstance(data, dict) and "version" in data:
                found.append(Discovered(rel, full, data=data))
    found.sort(key=lambda d: d.rel)
    return found


# ---------------------------------------------------------------- validation

def _fmt(value):
    if isinstance(value, str):
        return value
    return json.dumps(value)


def _is_nonempty_str(v):
    return isinstance(v, str) and v != ""


def validate_config(data):
    errs = []

    # version
    version = data.get("version")
    if not isinstance(version, str):
        errs.append("version: must be a string")
    elif version != "1":
        errs.append("unsupported version '%s'" % version)

    # schema
    if "schema" not in data:
        errs.append("schema: required")
    elif not isinstance(data["schema"], str):
        errs.append("schema: must be a string")
    elif data["schema"] not in SCHEMAS:
        errs.append("unsupported schema '%s'" % data["schema"])

    if "depends_on" in data:
        deps = data["depends_on"]
        if not isinstance(deps, list):
            errs.append("depends_on: must be a list of non-empty strings")
        else:
            for i, dep in enumerate(deps):
                if not _is_nonempty_str(dep):
                    errs.append("depends_on[%d]: must be a non-empty string" % i)

    schema = data.get("schema")
    if schema == "preferences":
        errs.extend(_validate_preferences(data))
        return errs
    if schema == "dock":
        errs.extend(_validate_dock(data))
        return errs
    if schema == "environments":
        errs.extend(_validate_environments(data))
        return errs
    if schema == "manifest":
        errs.extend(_validate_manifest(data))
        return errs

    # os
    if "os" in data:
        osv = data["os"]
        if not isinstance(osv, dict):
            errs.append("os: must be an object")
        else:
            if "name" not in osv:
                errs.append("os.name: required")
            elif not isinstance(osv["name"], str):
                errs.append("os.name: must be a string")
            elif osv["name"] not in OS_NAMES:
                errs.append("os.name: unsupported value '%s' (must be one of: %s)"
                            % (osv["name"], ", ".join(OS_NAMES)))

            needs_pm = "packages" in osv or "applications" in osv
            if "package_manager" in osv:
                pm = osv["package_manager"]
                if not isinstance(pm, str):
                    errs.append("os.package_manager: must be a string")
                elif pm not in PACKAGE_MANAGERS:
                    errs.append("os.package_manager: unsupported value '%s' (must be one of: %s)"
                                % (pm, ", ".join(PACKAGE_MANAGERS)))
            elif needs_pm:
                errs.append("os.package_manager: required when packages or applications are present")

            for key in ("packages", "applications"):
                if key not in osv:
                    continue
                items = osv[key]
                if not isinstance(items, list):
                    errs.append("os.%s: must be a list" % key)
                    continue
                for i, item in enumerate(items):
                    if not isinstance(item, str):
                        errs.append("os.%s[%d]: must be a string" % (key, i))
                    elif item == "":
                        errs.append("os.%s[%d]: must be a non-empty string (must not be empty)" % (key, i))

    # actions
    if "actions" in data:
        actions = data["actions"]
        if not isinstance(actions, list):
            errs.append("actions: must be a list")
        else:
            for i, act in enumerate(actions):
                p = "actions[%d]" % i
                if not isinstance(act, dict):
                    errs.append("%s: must be an object" % p)
                    continue
                errs.extend(_validate_action(p, act))
    return errs


def _validate_preferences(data):
    errs = []
    if "preferences" not in data:
        errs.append("preferences: required")
        return errs
    prefs = data["preferences"]
    if not isinstance(prefs, list):
        errs.append("preferences: must be a list")
        return errs
    for i, pref in enumerate(prefs):
        p = "preferences[%d]" % i
        if not isinstance(pref, dict):
            errs.append("%s: must be an object" % p)
            continue
        for key in ("name", "domain", "key"):
            if key not in pref:
                errs.append("%s.%s: required" % (p, key))
            elif not _is_nonempty_str(pref[key]):
                errs.append("%s.%s: must be a non-empty string" % (p, key))
        if "value" not in pref:
            errs.append("%s.value: required" % p)
        if "value_type" not in pref:
            errs.append("%s.value_type: required" % p)
        elif not isinstance(pref["value_type"], str) or pref["value_type"] not in VALUE_TYPES:
            errs.append("%s.value_type: must be 'bool', 'int', 'string', or 'float', got '%s'"
                        % (p, _fmt(pref["value_type"])))
        if "apply_command" not in pref:
            errs.append("%s.apply_command: required" % p)
        elif not _is_nonempty_str(pref["apply_command"]):
            errs.append("%s.apply_command: must be a non-empty string" % p)
        for key in ("check_command", "expected_state"):
            if key in pref and not isinstance(pref[key], str):
                errs.append("%s.%s: must be a string" % (p, key))
        ok_versions = True
        for key in ("min_version", "max_version"):
            if key in pref:
                v = pref[key]
                if not isinstance(v, str) or v not in OS_VERSIONS:
                    errs.append("%s.%s: unknown version '%s'" % (p, key, _fmt(v)))
                    ok_versions = False
        if ok_versions and "min_version" in pref and "max_version" in pref:
            if OS_VERSIONS.index(pref["min_version"]) > OS_VERSIONS.index(pref["max_version"]):
                errs.append("%s: min_version '%s' is later than max_version '%s'"
                            % (p, pref["min_version"], pref["max_version"]))
        if "enabled" in pref and not isinstance(pref["enabled"], bool):
            errs.append("%s.enabled: must be a boolean" % p)
    return errs


def _validate_dock(data):
    errs = []
    if data.get("os") != "macos":
        errs.append("dock: 'os' is required and must be 'macos'")
    if "items" not in data:
        errs.append("dock.items: required")
    else:
        items = data["items"]
        if not isinstance(items, list) or not items:
            errs.append("dock.items: must be a non-empty list of strings")
        else:
            for i, item in enumerate(items):
                if not _is_nonempty_str(item):
                    errs.append("dock.items[%d]: must be a non-empty string" % i)
    return errs


def _validate_environments(data):
    errs = []
    if "environments" not in data:
        errs.append("environments: required")
        return errs
    envs = data["environments"]
    if not isinstance(envs, list) or not envs:
        errs.append("environments: must be a non-empty list")
        return errs
    for i, env in enumerate(envs):
        p = "environments[%d]" % i
        if not isinstance(env, dict):
            errs.append("%s: must be an object" % p)
            continue
        if "language" not in env:
            errs.append("%s.language: required" % p)
        elif not _is_nonempty_str(env["language"]):
            errs.append("%s.language: must be a non-empty string" % p)
        versions = None
        if "versions" not in env:
            errs.append("%s.versions: required" % p)
        elif not isinstance(env["versions"], list) or not env["versions"]:
            errs.append("%s.versions: must be a non-empty list of non-empty strings" % p)
        else:
            ok = True
            for j, v in enumerate(env["versions"]):
                if not _is_nonempty_str(v):
                    errs.append("%s.versions[%d]: must be a non-empty string" % (p, j))
                    ok = False
            if ok:
                versions = env["versions"]
        if "manager" not in env:
            errs.append("%s.manager: required" % p)
            continue
        mgr = env["manager"]
        mp = p + ".manager"
        if not isinstance(mgr, dict):
            errs.append("%s: must be an object" % mp)
            continue
        if "name" not in mgr:
            errs.append("%s.name: required" % mp)
        elif not _is_nonempty_str(mgr["name"]):
            errs.append("%s.name: must be a non-empty string" % mp)
        if "plugins" not in mgr:
            continue
        plugins = mgr["plugins"]
        if not isinstance(plugins, list):
            errs.append("%s.plugins: must be a list" % mp)
            continue
        for k, plug in enumerate(plugins):
            pp = "%s.plugins[%d]" % (mp, k)
            if not isinstance(plug, dict):
                errs.append("%s: must be an object" % pp)
                continue
            if "name" not in plug:
                errs.append("%s.name: required" % pp)
            elif not _is_nonempty_str(plug["name"]):
                errs.append("%s.name: must be a non-empty string" % pp)
            if "virtual_environments" not in plug:
                continue
            venvs = plug["virtual_environments"]
            if not isinstance(venvs, list):
                errs.append("%s.virtual_environments: must be a list" % pp)
                continue
            for m, venv in enumerate(venvs):
                vp = "%s.virtual_environments[%d]" % (pp, m)
                if not isinstance(venv, dict):
                    errs.append("%s: must be an object" % vp)
                    continue
                if "version" not in venv:
                    errs.append("%s.version: required" % vp)
                elif not _is_nonempty_str(venv["version"]):
                    errs.append("%s.version: must be a non-empty string" % vp)
                elif versions is not None and venv["version"] not in versions:
                    errs.append("%s.version: '%s' is not in the environment's versions list"
                                % (vp, venv["version"]))
                if "name" not in venv:
                    errs.append("%s.name: required" % vp)
                elif not _is_nonempty_str(venv["name"]):
                    errs.append("%s.name: must be a non-empty string" % vp)
    return errs


def _validate_manifest(data):
    errs = []
    if "profiles" not in data:
        errs.append("profiles: required")
        return errs
    profiles = data["profiles"]
    if not isinstance(profiles, dict) or not profiles:
        errs.append("profiles: must be a non-empty object")
        return errs
    for name in profiles:
        prof = profiles[name]
        p = "profiles.%s" % name
        if not isinstance(prof, dict):
            errs.append("%s: must be an object" % p)
            continue
        if "modules" not in prof:
            errs.append("%s.modules: required" % p)
        else:
            mods = prof["modules"]
            if not isinstance(mods, list) or not mods:
                errs.append("%s.modules: must be a non-empty list of module names" % p)
            else:
                for i, m in enumerate(mods):
                    if not _is_nonempty_str(m):
                        errs.append("%s.modules[%d]: must be a non-empty string" % (p, i))
        if "extends" in prof:
            ext = prof["extends"]
            if not isinstance(ext, str) or ext not in profiles:
                errs.append("%s.extends: unknown profile '%s'" % (p, _fmt(ext)))
    return errs


def _env_actions(envs):
    actions = []
    for env in envs:
        lang = env["language"]
        mgr = env["manager"]
        mname = mgr["name"]
        plugins = mgr.get("plugins") or []
        for v in env["versions"]:
            actions.append({"type": "install_runtime", "language": lang, "version": v,
                            "manager": mname})
        for plug in plugins:
            actions.append({"type": "install_plugin", "manager": mname, "plugin": plug["name"]})
        for plug in plugins:
            for venv in plug.get("virtual_environments") or []:
                actions.append({"type": "create_virtual_env", "language": lang,
                                "manager": mname, "plugin": plug["name"],
                                "version": venv["version"], "name": venv["name"]})
    return actions


def _validate_action(p, act):
    errs = []
    atype = None
    if "type" not in act:
        errs.append("%s.type: required" % p)
    elif not isinstance(act["type"], str):
        errs.append("%s.type: must be a string" % p)
    elif act["type"] not in ACTION_TYPES:
        errs.append("%s.type: unsupported action type '%s'" % (p, act["type"]))
    else:
        atype = act["type"]

    source = act.get("source")
    wildcard = False
    if "source" not in act:
        errs.append("%s.source: required" % p)
    elif not isinstance(source, str):
        errs.append("%s.source: must be a string" % p)
    elif source == "":
        errs.append("%s.source: must be a non-empty string (must not be empty)" % p)
    elif source == "*":
        wildcard = True
    elif source.startswith("/"):
        errs.append("%s.source: must be module-relative and must not start with '/' (absolute path not allowed), got '%s'" % (p, source))

    if "destination" not in act:
        if atype in ("link", "copy"):
            errs.append("%s.destination: required for '%s' actions" % (p, atype))
    else:
        dest = act["destination"]
        if not isinstance(dest, str):
            errs.append("%s.destination: must be a string" % p)
        elif not (dest.startswith("/") or dest.startswith("~")):
            errs.append("%s.destination: must be absolute or start with '~', got '%s'" % (p, dest))
        elif wildcard and not dest.endswith("/"):
            errs.append("%s.destination: must end with '/' for wildcard source" % p)

    for key in ("hidden", "elevated"):
        if key in act and not isinstance(act[key], bool):
            errs.append("%s.%s: must be a boolean" % (p, key))
    return errs


def run_validation(root):
    configs = discover(root)
    for c in configs:
        if c.parse_error is not None:
            c.errors.append(c.parse_error)
        else:
            c.errors.extend(validate_config(c.data))

    # duplicate module schema check
    by_dir = {}
    for c in configs:
        if c.parse_error is not None or c.module_dir == "":
            continue
        if c.data.get("schema") == "module":
            by_dir.setdefault(c.module_dir, []).append(c)
    for mod, members in by_dir.items():
        if len(members) > 1:
            for c in members:
                c.errors.append("duplicate 'module' schema in '%s'" % mod)

    docks = [c for c in configs
             if c.parse_error is None and c.data.get("schema") == "dock"]
    if len(docks) > 1:
        for c in docks:
            c.errors.append("multiple 'dock' schemas found — only one is allowed")

    manifests = [c for c in configs
                 if c.parse_error is None and c.data.get("schema") == "manifest"]
    for c in manifests:
        if c.module_dir != "":
            c.errors.append("manifest schema must be in the root directory, found in '%s'"
                            % c.module_dir)
    root_manifests = [c for c in manifests if c.module_dir == ""]
    if len(root_manifests) > 1:
        for c in root_manifests:
            c.errors.append("multiple 'manifest' schemas found — only one is allowed")

    files = []
    all_valid = True
    for c in configs:
        entry = {"path": c.rel, "valid": not c.errors}
        if c.errors:
            entry["errors"] = list(c.errors)
            all_valid = False
        files.append(entry)
    return configs, {"valid": all_valid, "files": files}


# ---------------------------------------------------------------- planning

class PlanError(Exception):
    def __init__(self, kind, details):
        Exception.__init__(self, kind)
        self.kind = kind
        self.details = details


def _resolve_dest(dest):
    if dest.startswith("~"):
        home = os.environ.get("HOME") or os.path.expanduser("~")
        dest = home.rstrip("/") + dest[1:] if dest != "~" else home
        if dest == "":
            dest = "/"
    return dest


def _hide(path):
    head, tail = os.path.split(path)
    if tail and not tail.startswith("."):
        return os.path.join(head, "." + tail)
    return path


def _dest_join(dest_dir, filename):
    return dest_dir + filename


def plan_module(name, mod_dir, data):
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
        dest = act.get("destination") if atype != "run" else None

        if source == "*":
            try:
                names = sorted(os.listdir(mod_dir))
            except OSError:
                names = []
            matches = [
                n for n in names
                if os.path.isfile(os.path.join(mod_dir, n))
                and not n.startswith(".")
                and not n.lower().endswith(CONFIG_EXTS)
            ]
            pairs = []
            for n in matches:
                src = os.path.join(mod_dir, n)
                d = None
                if dest is not None:
                    fname = n
                    if hidden and not fname.startswith("."):
                        fname = "." + fname
                    d = _dest_join(_resolve_dest(dest), fname)
                pairs.append((src, d))
        else:
            src = os.path.normpath(os.path.join(mod_dir, source))
            if not os.path.exists(src):
                raise PlanError(
                    "file_not_found",
                    "module '%s': missing source file '%s'" % (name, source),
                )
            d = None
            if dest is not None:
                d = _resolve_dest(dest)
                if len(d) > 1:
                    d = d.rstrip("/") or "/"
                if hidden:
                    d = _hide(d)
            pairs = [(src, d)]

        for src, d in pairs:
            if atype == "run":
                actions.append({"type": "run", "source": src, "elevated": elevated})
            else:
                actions.append({"type": atype, "source": src, "destination": d,
                                "elevated": elevated})
    return {"name": name, "actions": actions}


class ProfileError(Exception):
    def __init__(self, payload):
        Exception.__init__(self, payload["error"])
        self.payload = payload


def _find_manifest(configs):
    for c in configs:
        if c.module_dir == "" and c.data.get("schema") == "manifest":
            return c.data
    return None


def resolve_profiles(manifest, known_modules, check=None):
    """Resolve all profiles; raise ProfileError on cycles / missing modules."""
    profiles = manifest.get("profiles") or {}
    names = sorted(profiles)

    # cycle detection
    for start in names:
        path = [start]
        seen = {start: 0}
        cur = start
        while True:
            nxt = profiles[cur].get("extends")
            if nxt is None or nxt not in profiles:
                break
            if nxt in seen:
                cycle = path[seen[nxt]:] + [nxt]
                raise ProfileError({"error": "circular_inheritance", "cycle": cycle})
            seen[nxt] = len(path)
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
        for m in prof.get("modules") or []:
            if m not in out:
                out.append(m)
        resolved[name] = out
        return out

    for name in names:
        resolve(name)

    for name in (names if check is None else sorted(check)):
        missing = sorted(set(m for m in resolved[name] if m not in known_modules))
        if missing:
            raise ProfileError({"error": "invalid_profile", "profile": name,
                                "missing_modules": missing})
    return resolved


def collect_modules(configs):
    modules = {}
    for c in configs:
        schema = c.data.get("schema")
        if c.module_dir == "" or schema not in SCHEMAS or schema == "manifest":
            continue
        modules.setdefault(c.module_dir, None)
    return set(modules)


def list_profiles(root):
    configs, payload = run_validation(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    manifest = _find_manifest(configs)
    if manifest is None:
        return {"profiles": []}
    resolved = resolve_profiles(manifest, collect_modules(configs))
    return {"profiles": [{"name": n, "modules": sorted(resolved[n])}
                         for n in sorted(resolved)]}


def build_plan(root, os_filter, module_filter, os_version=None, profile=None,
               check_all_profiles=True):
    if os_version is not None and os_version not in OS_VERSIONS:
        raise PlanError("unknown_os_version", "unknown version '%s'" % os_version)
    configs, payload = run_validation(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    if not configs and profile is None:
        raise PlanError("no_configs", "no valid rig config files discovered in '%s'" % root)

    root_abs = os.path.abspath(root)
    modules = {}
    for c in configs:
        schema = c.data.get("schema")
        if c.module_dir == "" or schema not in SCHEMAS or schema == "manifest":
            continue
        entry = modules.setdefault(c.module_dir, {"module": None, "prefs": [], "dock": None,
                                                  "has_prefs": False, "envs": [],
                                                  "deps": set()})
        for dep in c.data.get("depends_on") or []:
            entry["deps"].add(dep)
        if schema == "environments":
            entry["envs"].extend(c.data.get("environments") or [])
        if schema == "module":
            entry["module"] = c.data
        elif schema == "preferences":
            entry["has_prefs"] = True
            entry["prefs"].extend(c.data.get("preferences") or [])
        elif schema == "dock":
            entry["dock"] = c.data

    wanted = set(module_filter) if module_filter is not None else None
    priority = None
    if profile is not None:
        manifest = _find_manifest(configs)
        if manifest is None:
            raise PlanError("no_manifest", "no manifest found but --profile was specified")
        if profile not in (manifest.get("profiles") or {}):
            raise PlanError("unknown_profile", "unknown profile '%s'" % profile)
        resolved = resolve_profiles(manifest, set(modules),
                                    None if check_all_profiles else [profile])
        selected = [m for m in resolved[profile] if wanted is None or m in wanted]
        # auto-include dependencies (transitively)
        i = 0
        while i < len(selected):
            for dep in sorted(modules[selected[i]]["deps"]) if selected[i] in modules else []:
                if dep in modules and dep not in selected:
                    selected.append(dep)
            i += 1
        wanted = set(selected)
        priority = {m: idx for idx, m in enumerate(selected)}

    result = []
    included_deps = {}
    for name in sorted(modules):
        entry = modules[name]
        if wanted is not None and name not in wanted:
            continue
        data = entry["module"]
        dock = entry["dock"]
        has_prefs = entry["has_prefs"]
        if os_filter is not None:
            if data is not None:
                osv = data.get("os")
                if osv is not None and osv.get("name") != os_filter:
                    continue
            if dock is not None and os_filter != "macos":
                dock = None
                if data is None and not has_prefs and not entry["envs"]:
                    # dock-only module excluded by --os
                    continue
        mod_dir = os.path.join(root_abs, *name.split("/"))
        planned = plan_module(name, mod_dir, data or {})
        actions = planned["actions"]
        for pref in entry["prefs"]:
            if not _pref_selected(pref, os_version):
                continue
            actions.append(_pref_action(pref))
        if dock is not None:
            actions.append({"type": "configure_dock", "items": list(dock["items"])})
        actions.extend(_env_actions(entry["envs"]))
        result.append(planned)
        included_deps[name] = entry["deps"]

    result = _order_modules(result, included_deps, priority)

    conflicts = _find_conflicts(result)
    if conflicts:
        raise ConflictError(conflicts)
    return {"modules": result}


class DependencyError(Exception):
    def __init__(self, payload):
        Exception.__init__(self, payload["error"])
        self.payload = payload


def _order_modules(result, deps, priority=None):
    import heapq
    if priority is None:
        key = lambda n: n  # noqa: E731
    else:
        key = lambda n: (priority.get(n, len(priority)), n)  # noqa: E731
    names = sorted(deps)
    for name in names:
        for dep in sorted(deps[name]):
            if dep not in deps:
                raise DependencyError({"error": "missing_dependency", "module": name,
                                       "missing": dep})
    remaining = {n: set(deps[n]) for n in names}
    dependents = {n: [] for n in names}
    for n in names:
        for d in remaining[n]:
            dependents[d].append(n)
    heap = [(key(n), n) for n in names if not remaining[n]]
    heapq.heapify(heap)
    order = []
    while heap:
        _, n = heapq.heappop(heap)
        order.append(n)
        for m in dependents[n]:
            remaining[m].discard(n)
            if not remaining[m]:
                heapq.heappush(heap, (key(m), m))
    if len(order) < len(names):
        done = set(order)
        left = sorted(n for n in names if n not in done)
        path = [left[0]]
        seen = {left[0]: 0}
        cur = left[0]
        while True:
            nxt = sorted(d for d in deps[cur] if d not in done)[0]
            if nxt in seen:
                cycle = path[seen[nxt]:] + [nxt]
                break
            seen[nxt] = len(path)
            path.append(nxt)
            cur = nxt
        raise DependencyError({"error": "circular_dependency", "cycle": cycle})
    by_name = {m["name"]: m for m in result}
    return [by_name[n] for n in order]


class ConflictError(Exception):
    def __init__(self, conflicts):
        Exception.__init__(self, "conflict")
        self.conflicts = conflicts


def _pref_selected(pref, os_version):
    if pref.get("enabled", True) is False:
        return False
    if os_version is None:
        return True
    idx = OS_VERSIONS.index(os_version)
    lo = OS_VERSIONS.index(pref["min_version"]) if "min_version" in pref else 0
    hi = OS_VERSIONS.index(pref["max_version"]) if "max_version" in pref else len(OS_VERSIONS) - 1
    return lo <= idx <= hi


def _pref_action(pref):
    act = {"type": "set_preference"}
    for key in ("name", "domain", "key", "value", "value_type", "apply_command"):
        act[key] = pref[key]
    if "check_command" in pref:
        act["check_command"] = pref["check_command"]
        if "expected_state" in pref:
            act["expected_state"] = pref["expected_state"]
    return act


def _find_conflicts(modules):
    by_dest = {}
    for mod in modules:
        for act in mod["actions"]:
            if act["type"] not in ("link", "copy"):
                continue
            by_dest.setdefault(act["destination"], []).append(
                {"module": mod["name"], "type": act["type"], "source": act["source"]})
    conflicts = []
    for dest in sorted(by_dest):
        sources = by_dest[dest]
        if len(sources) > 1:
            sources.sort(key=lambda s: (s["module"], s["source"], s["type"]))
            conflicts.append({"destination": dest, "sources": sources})
    return conflicts


# ---------------------------------------------------------------- CLI

def _emit(obj, stream=None):
    stream = stream or sys.stdout
    stream.write(json.dumps(obj, indent=2) + "\n")
    stream.flush()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig")
    sub = parser.add_subparsers(dest="command")
    sub.required = True

    p_val = sub.add_parser("validate")
    p_val.add_argument("dir")

    p_plan = sub.add_parser("plan")
    p_plan.add_argument("dir")
    p_plan.add_argument("--os", dest="os_name", default=None)
    p_plan.add_argument("--module", dest="modules", nargs="+", action="extend", default=None)
    p_plan.add_argument("--os-version", dest="os_version", default=None)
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

    if args.command == "validate":
        _, payload = run_validation(args.dir)
        _emit(payload)
        return 0 if payload["valid"] else 1

    try:
        if args.command == "list-profiles":
            plan = list_profiles(args.dir)
        elif args.command == "build":
            import rig_build
            try:
                plan = rig_build.run_build(sys.modules[__name__], args.dir, args.os_name,
                                           args.os_version, args.profile, args.output,
                                           args.release)
            except rig_build.BuildError as exc:
                raise PlanError(exc.kind, exc.details)
        else:
            plan = build_plan(args.dir, args.os_name, args.modules, args.os_version,
                              args.profile)
    except ProfileError as exc:
        _emit(exc.payload, sys.stderr)
        return 1
    except PlanError as exc:
        _emit({"error": exc.kind, "details": exc.details}, sys.stderr)
        return 1
    except DependencyError as exc:
        _emit(exc.payload, sys.stderr)
        return 1
    except ConflictError as exc:
        _emit({"error": "conflict", "conflicts": exc.conflicts}, sys.stderr)
        return 1
    _emit(plan)
    return 0


if __name__ == "__main__":
    sys.exit(main())
