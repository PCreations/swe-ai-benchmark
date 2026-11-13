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
VALUE_TYPES = ("bool", "int", "string", "float")
OS_VERSIONS = ("yosemite", "el_capitan", "sierra", "high_sierra", "mojave",
               "catalina", "big_sur", "monterey", "ventura", "sonoma")
_MISSING = object()


# ---------------------------------------------------------------- discovery

def _parse(path):
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    if path.endswith(".json"):
        return json.loads(text)
    return yaml.safe_load(text)


def discover(root):
    """Return list of dicts: {path, abspath, module, data, parse_error}."""
    found = []
    if not os.path.isdir(root):
        return found
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(filenames):
            if not name.endswith(CONFIG_EXTS):
                continue
            full = os.path.join(dirpath, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            reldir = os.path.relpath(dirpath, root).replace(os.sep, "/")
            module = None if reldir == "." else reldir
            entry = {"path": rel, "abspath": full, "module": module,
                     "moddir": dirpath, "data": None, "parse_error": None}
            try:
                data = _parse(full)
            except Exception as exc:  # noqa: BLE001
                msg = " ".join(str(exc).split()) or exc.__class__.__name__
                entry["parse_error"] = "parse error: %s" % msg
                found.append(entry)
                continue
            if not isinstance(data, dict) or "version" not in data:
                continue
            entry["data"] = data
            found.append(entry)
    found.sort(key=lambda e: e["path"])
    return found


# --------------------------------------------------------------- validation

def _is_str(v):
    return isinstance(v, str)


def _fmt(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return "null"
    return str(v)


def _validate_depends_on(data):
    deps = data.get("depends_on", _MISSING)
    if deps is _MISSING:
        return []
    if not isinstance(deps, list) or not all(
            _is_str(d) and d.strip() for d in deps):
        return ["depends_on: must be a list of non-empty strings"]
    return []


def validate_config(data):
    errors = _validate_config(data)
    errors.extend(_validate_depends_on(data))
    return errors


def _nonempty_str(v):
    return _is_str(v) and bool(v.strip())


def _validate_environments(data):
    errors = []
    envs = data.get("environments", _MISSING)
    if envs is _MISSING:
        return ["environments: required"]
    if not isinstance(envs, list) or not envs:
        return ["environments: must be a non-empty list"]
    for i, env in enumerate(envs):
        p = "environments[%d]" % i
        if not isinstance(env, dict):
            errors.append("%s: must be an object" % p)
            continue
        lang = env.get("language", _MISSING)
        if lang is _MISSING:
            errors.append("%s.language: required" % p)
        elif not _nonempty_str(lang):
            errors.append("%s.language: must be a non-empty string" % p)
        versions = env.get("versions", _MISSING)
        valid_versions = None
        if versions is _MISSING:
            errors.append("%s.versions: required" % p)
        elif not isinstance(versions, list) or not versions:
            errors.append("%s.versions: must be a non-empty list" % p)
        else:
            valid_versions = []
            for j, v in enumerate(versions):
                if not _nonempty_str(v):
                    errors.append("%s.versions[%d]: must be a non-empty "
                                  "string" % (p, j))
                else:
                    valid_versions.append(v)
        mgr = env.get("manager", _MISSING)
        if mgr is _MISSING:
            errors.append("%s.manager: required" % p)
            continue
        if not isinstance(mgr, dict):
            errors.append("%s.manager: must be an object" % p)
            continue
        mname = mgr.get("name", _MISSING)
        if mname is _MISSING:
            errors.append("%s.manager.name: required" % p)
        elif not _nonempty_str(mname):
            errors.append("%s.manager.name: must be a non-empty string" % p)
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
            pname = plug.get("name", _MISSING)
            if pname is _MISSING:
                errors.append("%s.name: required" % pp)
            elif not _nonempty_str(pname):
                errors.append("%s.name: must be a non-empty string" % pp)
            venvs = plug.get("virtual_environments", _MISSING)
            if venvs is _MISSING:
                continue
            if not isinstance(venvs, list):
                errors.append("%s.virtual_environments: must be a list" % pp)
                continue
            for k, venv in enumerate(venvs):
                vp = "%s.virtual_environments[%d]" % (pp, k)
                if not isinstance(venv, dict):
                    errors.append("%s: must be an object" % vp)
                    continue
                ver = venv.get("version", _MISSING)
                if ver is _MISSING:
                    errors.append("%s.version: required" % vp)
                elif not _is_str(ver):
                    errors.append("%s.version: must be a string" % vp)
                elif valid_versions is not None and \
                        ver not in valid_versions:
                    errors.append("%s.version: '%s' is not in the "
                                  "environment's versions list" % (vp, ver))
                vname = venv.get("name", _MISSING)
                if vname is _MISSING:
                    errors.append("%s.name: required" % vp)
                elif not _nonempty_str(vname):
                    errors.append("%s.name: must be a non-empty string" % vp)
    return errors


def _validate_manifest(data):
    errors = []
    profiles = data.get("profiles", _MISSING)
    if profiles is _MISSING:
        return ["profiles: required"]
    if not isinstance(profiles, dict) or not profiles:
        return ["profiles: must be a non-empty object"]
    for name in profiles:
        prof = profiles[name]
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
                if not _nonempty_str(m):
                    errors.append("%s.modules[%d]: must be a non-empty string"
                                  % (p, i))
        ext = prof.get("extends", _MISSING)
        if ext is _MISSING or ext is None:
            continue
        if not _is_str(ext):
            errors.append("%s.extends: must be a string" % p)
        elif ext not in profiles:
            errors.append("%s.extends: unknown profile '%s'" % (p, ext))
    return errors


def _validate_config(data):
    errors = []
    # version
    version = data.get("version")
    if not _is_str(version):
        errors.append("version: must be a string")
    elif version != "1":
        errors.append("unsupported version '%s'" % version)

    # schema
    schema = data.get("schema", _MISSING)
    if schema is _MISSING:
        errors.append("schema: required")
    elif not _is_str(schema):
        errors.append("schema: must be a string")
    elif schema not in SCHEMAS:
        errors.append("unknown schema '%s'" % schema)
    elif schema == "preferences":
        errors.extend(_validate_preferences(data))
        return errors
    elif schema == "dock":
        errors.extend(_validate_dock(data))
        return errors
    elif schema == "environments":
        errors.extend(_validate_environments(data))
        return errors
    elif schema == "manifest":
        errors.extend(_validate_manifest(data))
        return errors

    # os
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
                errors.append("os.name: unsupported value '%s'" % name)

            pm = osv.get("package_manager", _MISSING)
            needs_pm = "packages" in osv or "applications" in osv
            if pm is _MISSING:
                if needs_pm:
                    errors.append("os.package_manager: required when "
                                  "packages or applications are present")
            elif not _is_str(pm):
                errors.append("os.package_manager: must be a string")
            elif pm not in PACKAGE_MANAGERS:
                errors.append("os.package_manager: unsupported value '%s'"
                              % pm)

            for key in ("packages", "applications"):
                lst = osv.get(key, _MISSING)
                if lst is _MISSING:
                    continue
                if not isinstance(lst, list):
                    errors.append("os.%s: must be a list" % key)
                    continue
                for i, item in enumerate(lst):
                    if not _is_str(item):
                        errors.append("os.%s[%d]: must be a string" % (key, i))
                    elif not item.strip():
                        errors.append("os.%s[%d]: must not be empty"
                                      % (key, i))

    # actions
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
                errors.extend(_validate_action(p, act))
    return errors


def _validate_preferences(data):
    errors = []
    prefs = data.get("preferences", _MISSING)
    if prefs is _MISSING:
        return ["preferences: required"]
    if not isinstance(prefs, list):
        return ["preferences: must be a list"]
    for i, pref in enumerate(prefs):
        p = "preferences[%d]" % i
        if not isinstance(pref, dict):
            errors.append("%s: must be an object" % p)
            continue
        for key in ("name", "domain", "key", "apply_command"):
            v = pref.get(key, _MISSING)
            if v is _MISSING:
                errors.append("%s.%s: required" % (p, key))
            elif not _is_str(v):
                errors.append("%s.%s: must be a string" % (p, key))
        if "value" not in pref:
            errors.append("%s.value: required" % p)
        vt = pref.get("value_type", _MISSING)
        if vt is _MISSING:
            errors.append("%s.value_type: required" % p)
        elif vt not in VALUE_TYPES:
            errors.append("%s.value_type: must be 'bool', 'int', 'string', "
                          "or 'float', got '%s'" % (p, _fmt(vt)))
        for key in ("check_command", "expected_state"):
            v = pref.get(key, _MISSING)
            if v is not _MISSING and not _is_str(v):
                errors.append("%s.%s: must be a string" % (p, key))
        ok = {}
        for key in ("min_version", "max_version"):
            v = pref.get(key, _MISSING)
            if v is _MISSING:
                continue
            if not _is_str(v) or v not in OS_VERSIONS:
                errors.append("%s.%s: unknown version '%s'"
                              % (p, key, _fmt(v)))
            else:
                ok[key] = v
        if len(ok) == 2 and OS_VERSIONS.index(ok["min_version"]) > \
                OS_VERSIONS.index(ok["max_version"]):
            errors.append("%s: min_version '%s' is later than max_version "
                          "'%s'" % (p, ok["min_version"], ok["max_version"]))
        en = pref.get("enabled", _MISSING)
        if en is not _MISSING and not isinstance(en, bool):
            errors.append("%s.enabled: must be a boolean" % p)
    return errors


def _validate_dock(data):
    errors = []
    if data.get("os") != "macos":
        errors.append("dock: 'os' is required and must be 'macos'")
    items = data.get("items", _MISSING)
    if not isinstance(items, list) or not items \
            or not all(_is_str(x) for x in items):
        errors.append("dock.items: must be a non-empty list of strings")
    return errors


def _validate_action(p, act):
    errors = []
    atype = act.get("type", _MISSING)
    if atype is _MISSING:
        errors.append("%s.type: required" % p)
    elif not _is_str(atype):
        errors.append("%s.type: must be a string" % p)
    elif atype not in ACTION_TYPES:
        errors.append("%s.type: unknown type '%s'" % (p, atype))

    src = act.get("source", _MISSING)
    wildcard = src == "*"
    if src is _MISSING:
        errors.append("%s.source: required" % p)
    elif not _is_str(src):
        errors.append("%s.source: must be a string" % p)
    elif not src.strip():
        errors.append("%s.source: must not be empty" % p)
    elif not wildcard and src.startswith("/"):
        errors.append("%s.source: must be relative to the module directory"
                      % p)

    dest = act.get("destination", _MISSING)
    if dest is _MISSING:
        if atype in ("link", "copy"):
            errors.append("%s.destination: required" % p)
    elif not _is_str(dest):
        errors.append("%s.destination: must be a string" % p)
    elif not (dest.startswith("/") or dest.startswith("~")):
        errors.append("%s.destination: must start with '/' or '~'" % p)
    elif wildcard and atype != "run" and not dest.endswith("/"):
        errors.append("%s.destination: must end with '/' for wildcard "
                      "source" % p)

    for key in ("hidden", "elevated"):
        v = act.get(key, _MISSING)
        if v is not _MISSING and not isinstance(v, bool):
            errors.append("%s.%s: must be a boolean" % (p, key))
    return errors


def validate_tree(root):
    entries = discover(root)
    module_counts = {}
    files = []
    dock_count = sum(1 for e in entries if e["parse_error"] is None
                     and e["data"].get("schema") == "dock")
    manifest_count = sum(1 for e in entries if e["parse_error"] is None
                         and e["module"] is None
                         and e["data"].get("schema") == "manifest")
    for e in entries:
        if e["parse_error"] is not None:
            errs = [e["parse_error"]]
        else:
            errs = validate_config(e["data"])
            if e["data"].get("schema") == "module" and e["module"] is not None:
                n = module_counts.get(e["module"], 0) + 1
                module_counts[e["module"]] = n
                if n > 1:
                    errs.append("duplicate 'module' schema in '%s'"
                                % e["module"])
            if e["data"].get("schema") == "manifest":
                if e["module"] is not None:
                    errs.append("manifest schema must be in the root "
                                "directory, found in '%s'" % e["module"])
                elif manifest_count > 1:
                    errs.append("multiple 'manifest' schemas found — only "
                                "one is allowed")
            if e["data"].get("schema") == "dock" and dock_count > 1:
                errs.append("multiple 'dock' schemas found — only one "
                            "is allowed")
        e["errors"] = errs
        item = {"path": e["path"], "valid": not errs}
        if errs:
            item["errors"] = errs
        files.append(item)
    payload = {"valid": all(f["valid"] for f in files), "files": files}
    return payload, entries


# ----------------------------------------------------------------- planning

class PlanError(Exception):
    def __init__(self, kind, details, payload=None):
        super().__init__(kind)
        self.kind = kind
        self.details = details
        self.payload = payload or {"error": kind, "details": details}


def _expand_home(path):
    if path.startswith("~"):
        home = os.environ.get("HOME") or os.path.expanduser("~")
        rest = path[1:]
        if rest and not rest.startswith("/"):
            rest = "/" + rest
        path = home.rstrip("/") + rest if rest else home
    return path


def _hide(name):
    return name if name.startswith(".") else "." + name


def _hidden_dest(dest):
    head, tail = os.path.split(dest)
    if not tail:
        return dest
    return os.path.join(head, _hide(tail))


def _file_action(atype, source, dest, elevated):
    out = {"type": atype, "source": source}
    if atype != "run":
        out["destination"] = dest
    out["elevated"] = elevated
    return out


def plan_module(name, moddir, data):
    moddir = os.path.abspath(moddir)
    out = []
    osv = data.get("os") or {}
    pm = osv.get("package_manager")
    for pkg in sorted(osv.get("packages") or []):
        out.append({"type": "install_package", "manager": pm, "package": pkg})
    for app in sorted(osv.get("applications") or []):
        out.append({"type": "install_application", "manager": pm,
                    "application": app})
    for act in data.get("actions") or []:
        atype = act["type"]
        src = act["source"]
        hidden = act.get("hidden", False)
        elevated = act.get("elevated", False)
        dest = act.get("destination")
        if dest is not None:
            dest = _expand_home(dest)
        if src == "*":
            names = []
            for fn in os.listdir(moddir):
                full = os.path.join(moddir, fn)
                if os.path.isdir(full) or fn.startswith(".") \
                        or fn.endswith(CONFIG_EXTS):
                    continue
                names.append(fn)
            for fn in sorted(names):
                d = None
                if atype != "run":
                    d = dest + (_hide(fn) if hidden else fn)
                out.append(_file_action(atype, os.path.join(moddir, fn), d,
                                        elevated))
            continue
        source = os.path.normpath(os.path.join(moddir, src))
        if not os.path.exists(source):
            raise PlanError("file_not_found",
                            "module '%s': missing source file '%s'"
                            % (name, src))
        if atype != "run":
            if hidden:
                dest = _hidden_dest(dest)
        out.append(_file_action(atype, source, dest, elevated))
    return out


def _find_manifest(entries):
    for e in entries:
        if e["module"] is None and e["data"].get("schema") == "manifest":
            return e["data"]
    return None


def _module_names(entries):
    return set(e["module"] for e in entries if e["module"] is not None)


def _profile_cycle(profiles):
    """Return a cycle list if inheritance is circular, else None."""
    for start in sorted(profiles):
        path = [start]
        pos = {start: 0}
        cur = start
        while True:
            nxt = (profiles[cur] or {}).get("extends")
            if not nxt or nxt not in profiles:
                break
            if nxt in pos:
                return path[pos[nxt]:] + [nxt]
            pos[nxt] = len(path)
            path.append(nxt)
            cur = nxt
    return None


def _resolve_profile(profiles, name):
    chain = []
    cur = name
    while cur:
        chain.append(cur)
        cur = profiles[cur].get("extends")
    out = []
    seen = set()
    for pname in reversed(chain):
        for m in profiles[pname].get("modules") or []:
            if m not in seen:
                seen.add(m)
                out.append(m)
    return out


def resolve_profiles(manifest, available):
    """Resolve all profiles; raise PlanError on cycles / missing modules."""
    profiles = manifest.get("profiles") or {}
    cycle = _profile_cycle(profiles)
    if cycle is not None:
        raise PlanError("circular_inheritance", None,
                        {"error": "circular_inheritance", "cycle": cycle})
    resolved = {n: _resolve_profile(profiles, n) for n in profiles}
    for n in sorted(resolved):
        missing = sorted(m for m in resolved[n] if m not in available)
        if missing:
            raise PlanError("invalid_profile", None,
                            {"error": "invalid_profile", "profile": n,
                             "missing_modules": missing})
    return resolved


def _load_tree(root):
    payload, entries = validate_tree(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    return entries


def list_profiles(root):
    entries = _load_tree(root)
    manifest = _find_manifest(entries)
    if manifest is None:
        return {"profiles": []}
    resolved = resolve_profiles(manifest, _module_names(entries))
    return {"profiles": [{"name": n, "modules": sorted(resolved[n])}
                         for n in sorted(resolved)]}


def build_plan(root, os_name=None, modules=None, os_version=None,
               profile=None):
    entries = _load_tree(root)
    if not entries:
        raise PlanError("no_configs", "no valid rig config files discovered "
                        "in '%s'" % root)
    profile_order = None
    if profile is not None:
        manifest = _find_manifest(entries)
        if manifest is None:
            raise PlanError("no_manifest",
                            "no manifest found but --profile was specified")
        if profile not in (manifest.get("profiles") or {}):
            raise PlanError("unknown_profile",
                            "unknown profile '%s'" % profile)
        resolved = resolve_profiles(manifest, _module_names(entries))
        profile_order = list(resolved[profile])
        if modules is not None:
            profile_order = [m for m in profile_order if m in modules]
    groups = {}
    for e in entries:
        if e["module"] is None:
            continue
        schema = e["data"].get("schema")
        g = groups.setdefault(e["module"], {"moddir": e["moddir"],
                                            "module": None, "prefs": [],
                                            "dock": None, "envs": [],
                                            "deps": set()})
        for d in e["data"].get("depends_on") or []:
            g["deps"].add(d)
        if schema == "module":
            g["module"] = e["data"]
        elif schema == "preferences":
            g["prefs"].append(e["data"])
        elif schema == "dock":
            g["dock"] = e["data"]
        elif schema == "environments":
            g["envs"].append(e["data"])

    if profile_order is not None:
        # auto-include dependencies (transitively) after profile resolution
        seen = set(profile_order)
        i = 0
        while i < len(profile_order):
            g = groups.get(profile_order[i])
            i += 1
            if g is None:
                continue
            for d in sorted(g["deps"]):
                if d not in seen and d in groups:
                    seen.add(d)
                    profile_order.append(d)
        modules = seen

    vidx = OS_VERSIONS.index(os_version) if os_version is not None else None
    result = []
    for name in sorted(groups):
        g = groups[name]
        if modules is not None and name not in modules:
            continue
        mod = g["module"]
        dock = g["dock"]
        if os_name is not None:
            if mod is not None:
                osv = mod.get("os")
                if osv is not None and osv.get("name") != os_name:
                    continue
            if dock is not None and os_name != "macos":
                dock = None
            if mod is None and not g["prefs"] and dock is None \
                    and not g["envs"]:
                continue
        actions = []
        if mod is not None:
            actions.extend(plan_module(name, g["moddir"], mod))
        for pdata in g["prefs"]:
            for pref in pdata.get("preferences") or []:
                if not pref.get("enabled", True):
                    continue
                if vidx is not None:
                    lo = OS_VERSIONS.index(pref.get("min_version")
                                           or OS_VERSIONS[0])
                    hi = OS_VERSIONS.index(pref.get("max_version")
                                           or OS_VERSIONS[-1])
                    if not lo <= vidx <= hi:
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
        if dock is not None:
            actions.append({"type": "configure_dock",
                            "items": list(dock["items"])})
        for edata in g["envs"]:
            actions.extend(plan_environments(edata))
        result.append({"name": name, "actions": actions})

    priority = None
    if profile_order is not None:
        priority = {n: i for i, n in enumerate(profile_order)}
    result = _order_modules(result, groups, priority)
    _check_conflicts(result)
    return {"modules": result}


def plan_environments(data):
    out = []
    for env in data.get("environments") or []:
        lang = env["language"]
        mgr = env["manager"]
        mname = mgr["name"]
        for ver in env["versions"]:
            out.append({"type": "install_runtime", "language": lang,
                        "version": ver, "manager": mname})
        plugins = mgr.get("plugins") or []
        for plug in plugins:
            out.append({"type": "install_plugin", "manager": mname,
                        "plugin": plug["name"]})
        for plug in plugins:
            for venv in plug.get("virtual_environments") or []:
                out.append({"type": "create_virtual_env", "language": lang,
                            "manager": mname, "plugin": plug["name"],
                            "version": venv["version"],
                            "name": venv["name"]})
    return out


def _order_modules(modules, groups, priority=None):
    by_name = {m["name"]: m for m in modules}

    def key(n):
        if priority is None:
            return (0, n)
        return (priority.get(n, len(priority)), n)
    deps = {n: sorted(groups[n]["deps"]) for n in by_name}
    for n in sorted(by_name):
        for d in deps[n]:
            if d not in by_name:
                raise PlanError("missing_dependency", None,
                                {"error": "missing_dependency",
                                 "module": n, "missing": d})
    indeg = {n: len(deps[n]) for n in by_name}
    rdeps = {n: [] for n in by_name}
    for n in by_name:
        for d in deps[n]:
            rdeps[d].append(n)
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
        raise PlanError("circular_dependency", None,
                        {"error": "circular_dependency",
                         "cycle": _find_cycle(remaining, deps)})
    return [by_name[n] for n in order]


def _find_cycle(nodes, deps):
    # Every remaining node has an unresolved dependency inside `nodes`, so
    # following dependencies must eventually revisit a node.
    cur = min(nodes)
    path = [cur]
    pos = {cur: 0}
    while True:
        nxt = next(d for d in deps[cur] if d in nodes)
        if nxt in pos:
            return path[pos[nxt]:] + [nxt]
        pos[nxt] = len(path)
        path.append(nxt)
        cur = nxt


def _check_conflicts(modules):
    by_dest = {}
    for m in modules:
        for a in m["actions"]:
            if a["type"] in ("link", "copy"):
                by_dest.setdefault(a["destination"], []).append(
                    {"module": m["name"], "type": a["type"],
                     "source": a["source"]})
    conflicts = []
    for dest in sorted(by_dest):
        srcs = by_dest[dest]
        if len(srcs) > 1:
            srcs.sort(key=lambda s: (s["module"], s["source"], s["type"]))
            conflicts.append({"destination": dest, "sources": srcs})
    if conflicts:
        raise PlanError("conflict", None, {"error": "conflict",
                                           "conflicts": conflicts})


# -------------------------------------------------------------------- build

INSTALLER_NAME = "install.sh"

_SCRIPT_HEADER = r"""#!/usr/bin/env bash
# Generated by rig build. Standalone installer (profile: @PROFILE@, os: @OS@).
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

DRY_RUN=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    -h|--help)
      echo "usage: $0 [--dry-run]"
      exit 0
      ;;
    *)
      echo "unknown argument: $arg" >&2
      exit 2
      ;;
  esac
done

as_root() {
  if [ "$(id -u)" -eq 0 ]; then
    "$@"
  elif command -v sudo >/dev/null 2>&1; then
    sudo "$@"
  else
    "$@"
  fi
}

maybe_root() {
  local elev="$1"; shift
  if [ "$elev" = "1" ]; then as_root "$@"; else "$@"; fi
}

rig_pkg() {
  local mgr="$1" kind="$2" name="$3"
  case "$mgr" in
    brew)
      if [ "$kind" = "application" ]; then brew install --cask "$name"
      else brew install "$name"; fi ;;
    apt) as_root apt-get install -y "$name" ;;
    yum) as_root yum install -y "$name" ;;
    *) "$mgr" install "$name" ;;
  esac
}

rig_link() {
  local src="$SCRIPT_DIR/$1" dest="$2" elev="$3"
  maybe_root "$elev" mkdir -p "$(dirname "$dest")"
  maybe_root "$elev" ln -sfn "$src" "$dest"
}

rig_copy() {
  local src="$SCRIPT_DIR/$1" dest="$2" elev="$3"
  maybe_root "$elev" mkdir -p "$(dirname "$dest")"
  if [ -d "$src" ]; then
    maybe_root "$elev" mkdir -p "$dest"
    maybe_root "$elev" cp -Rf "$src/." "$dest/"
  else
    if [ -L "$dest" ]; then maybe_root "$elev" rm -f "$dest"; fi
    maybe_root "$elev" cp -f "$src" "$dest"
  fi
}

rig_run() {
  local src="$SCRIPT_DIR/$1" elev="$2"
  if [ -x "$src" ]; then
    maybe_root "$elev" "$src"
  else
    maybe_root "$elev" bash "$src"
  fi
}

rig_pref() {
  bash -c "$1"
}

rig_pref_checked() {
  local check="$1" expected="$2" apply="$3" current
  current="$(bash -c "$check" 2>/dev/null)" || current=""
  if [ "$current" != "$expected" ]; then
    bash -c "$apply"
  fi
}

rig_dock() {
  local item
  if command -v dockutil >/dev/null 2>&1; then
    dockutil --remove all --no-restart || true
    for item in "$@"; do
      dockutil --add "$item" --no-restart
    done
  else
    defaults write com.apple.dock persistent-apps -array
    for item in "$@"; do
      defaults write com.apple.dock persistent-apps -array-add "<dict><key>tile-data</key><dict><key>file-data</key><dict><key>_CFURLString</key><string>$item</string><key>_CFURLStringType</key><integer>0</integer></dict></dict></dict>"
    done
  fi
  killall Dock >/dev/null 2>&1 || true
}

rig_tool_root() {
  local mgr="$1" var root=""
  var="$(echo "$mgr" | tr '[:lower:]' '[:upper:]')_ROOT"
  if [ -n "${!var:-}" ]; then echo "${!var}"; return; fi
  if command -v "$mgr" >/dev/null 2>&1; then
    root="$("$mgr" root 2>/dev/null)" || root=""
  fi
  if [ -z "$root" ]; then root="$HOME/.$mgr"; fi
  echo "$root"
}

rig_runtime() {
  local mgr="$1" lang="$2" ver="$3"
  case "$mgr" in
    pyenv|rbenv|nodenv|goenv|jenv|plenv|phpenv) "$mgr" install -s "$ver" ;;
    asdf)
      asdf plugin add "$lang" >/dev/null 2>&1 || true
      asdf install "$lang" "$ver" ;;
    mise|rtx) "$mgr" install "$lang@$ver" ;;
    nvm)
      if [ -s "${NVM_DIR:-$HOME/.nvm}/nvm.sh" ]; then
        . "${NVM_DIR:-$HOME/.nvm}/nvm.sh"
      fi
      nvm install "$ver" ;;
    *) "$mgr" install "$lang" "$ver" ;;
  esac
}

rig_plugin() {
  local mgr="$1" plugin="$2" dir org
  case "$mgr" in
    pyenv|rbenv|nodenv|goenv)
      dir="$(rig_tool_root "$mgr")/plugins/$plugin"
      if [ ! -d "$dir" ]; then
        org="$mgr"
        if [ "$mgr" = "goenv" ]; then org="go-nv"; fi
        mkdir -p "$(dirname "$dir")"
        git clone "https://github.com/$org/$plugin.git" "$dir"
      fi ;;
    asdf) asdf plugin add "$plugin" || true ;;
    *) "$mgr" plugin install "$plugin" ;;
  esac
}

rig_venv() {
  local mgr="$1" plugin="$2" lang="$3" ver="$4" name="$5"
  case "$mgr" in
    pyenv)
      if ! pyenv versions --bare 2>/dev/null | grep -qx "$name"; then
        pyenv virtualenv "$ver" "$name"
      fi ;;
    asdf)
      case "$plugin" in
        asdf-venv|venv) asdf venv create "$ver" "$name" ;;
        *) asdf "${plugin#asdf-}" create "$ver" "$name" ;;
      esac ;;
    *) "$mgr" virtualenv "$ver" "$name" ;;
  esac
}

"""


def _q(s):
    import shlex
    return shlex.quote(str(s))


def _dock_path(item):
    if item.startswith("/") or item.startswith("~"):
        return _expand_home(item)
    if item.endswith(".app"):
        return "/Applications/" + item
    return "/Applications/%s.app" % item


def _action_lines(act, relsrc):
    """Return (dry_run_line, exec_command) for one plan action."""
    t = act["type"]
    if t in ("install_package", "install_application"):
        kind = "package" if t == "install_package" else "application"
        name = act[kind]
        return ("%s %s %s" % (t, act["manager"], name),
                "rig_pkg %s %s %s" % (_q(act["manager"]), kind, _q(name)))
    elev = "1" if act.get("elevated") else "0"
    if t in ("link", "copy"):
        return ("%s %s %s" % (t, relsrc, act["destination"]),
                "rig_%s %s %s %s" % (t, _q(relsrc), _q(act["destination"]),
                                     elev))
    if t == "run":
        return ("run %s" % relsrc, "rig_run %s %s" % (_q(relsrc), elev))
    if t == "set_preference":
        line = "set_preference %s" % act["name"]
        if "check_command" in act and "expected_state" in act:
            return (line, "rig_pref_checked %s %s %s" % (
                _q(act["check_command"]), _q(act["expected_state"]),
                _q(act["apply_command"])))
        return (line, "rig_pref %s" % _q(act["apply_command"]))
    if t == "configure_dock":
        items = act["items"]
        return ("configure_dock %d items" % len(items),
                "rig_dock " + " ".join(_q(_dock_path(i)) for i in items))
    if t == "install_runtime":
        return ("install_runtime %s %s %s" % (act["manager"], act["language"],
                                              act["version"]),
                "rig_runtime %s %s %s" % (_q(act["manager"]),
                                          _q(act["language"]),
                                          _q(act["version"])))
    if t == "install_plugin":
        return ("install_plugin %s %s" % (act["manager"], act["plugin"]),
                "rig_plugin %s %s" % (_q(act["manager"]), _q(act["plugin"])))
    if t == "create_virtual_env":
        return ("create_virtual_env %s %s %s" % (act["manager"],
                                                 act["plugin"], act["name"]),
                "rig_venv %s %s %s %s %s" % (
                    _q(act["manager"]), _q(act["plugin"]),
                    _q(act["language"]), _q(act["version"]),
                    _q(act["name"])))
    raise ValueError(t)


def _package_rel(root_abs, module, source):
    rel = os.path.relpath(source, root_abs).replace(os.sep, "/")
    if rel == ".." or rel.startswith("../"):
        rel = "%s/_external/%s" % (module, os.path.basename(source))
    return rel


def _leaf_profiles(manifest, available):
    profiles = manifest.get("profiles") or {}
    cycle = _profile_cycle(profiles)
    if cycle is not None:
        raise PlanError("circular_inheritance", None,
                        {"error": "circular_inheritance", "cycle": cycle})
    extended = set(p.get("extends") for p in profiles.values()
                   if isinstance(p, dict) and p.get("extends"))
    leaves = sorted(n for n in profiles if n not in extended)
    for n in leaves:
        missing = sorted(m for m in _resolve_profile(profiles, n)
                         if m not in available)
        if missing:
            raise PlanError("invalid_profile", None,
                            {"error": "invalid_profile", "profile": n,
                             "missing_modules": missing})
    return leaves


def _remove_path(path):
    import shutil
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    elif os.path.lexists(path):
        os.remove(path)


def _write_package(pkg_dir, root_abs, plan, profile, os_name):
    import shutil
    _remove_path(pkg_dir)
    os.makedirs(pkg_dir)
    dry, run = [], []
    copied = set()
    for mod in plan["modules"]:
        for act in mod["actions"]:
            relsrc = None
            if act["type"] in ACTION_TYPES:
                relsrc = _package_rel(root_abs, mod["name"], act["source"])
                if relsrc not in copied:
                    copied.add(relsrc)
                    target = os.path.join(pkg_dir, *relsrc.split("/"))
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    if os.path.isdir(act["source"]):
                        shutil.copytree(act["source"], target)
                    else:
                        shutil.copy2(act["source"], target)
            line, cmd = _action_lines(act, relsrc)
            dry.append("printf '%%s\\n' %s" % _q("[rig] " + line))
            run.append(cmd)
    script = _SCRIPT_HEADER.replace("@PROFILE@", profile) \
        .replace("@OS@", os_name)
    script += 'if [ "$DRY_RUN" -eq 1 ]; then\n'
    script += "".join("  %s\n" % d for d in dry) or "  :\n"
    script += "  exit 0\nfi\n\n"
    script += "".join("%s\n" % r for r in run)
    script += "exit 0\n"
    path = os.path.join(pkg_dir, INSTALLER_NAME)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(script)
    os.chmod(path, 0o755)


def _write_archive(pkg_dir, archive):
    import tarfile
    _remove_path(archive)
    with tarfile.open(archive, "w:gz") as tf:
        for name in sorted(os.listdir(pkg_dir)):
            tf.add(os.path.join(pkg_dir, name), arcname=name)


def build_packages(root, os_name, os_version=None, profile=None,
                   output=None, release=False):
    entries = _load_tree(root)
    if not entries:
        raise PlanError("no_configs", "no valid rig config files discovered "
                        "in '%s'" % root)
    if profile is not None:
        targets = [profile]
    else:
        manifest = _find_manifest(entries)
        if manifest is None:
            targets = [None]
        else:
            targets = _leaf_profiles(manifest, _module_names(entries))
    # Plan everything first so that no artifact is touched on error.
    plans = [(t or "default", build_plan(root, os_name, None, os_version, t))
             for t in targets]
    if output is None:
        output = "build"
    root_abs = os.path.abspath(root)
    os.makedirs(output, exist_ok=True)
    packages = []
    for pname, plan in sorted(plans, key=lambda p: p[0]):
        pkg_dir = os.path.join(output, "%s-%s-package" % (pname, os_name))
        _write_package(pkg_dir, root_abs, plan, pname, os_name)
        entry = {"profile": pname, "os": os_name, "directory": pkg_dir,
                 "modules": [m["name"] for m in plan["modules"]]}
        if release:
            archive = pkg_dir + ".tar.gz"
            _write_archive(pkg_dir, archive)
            entry["archive"] = archive
        packages.append(entry)
    return {"packages": packages}


# ---------------------------------------------------------------------- CLI

def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig")
    sub = parser.add_subparsers(dest="command")
    sub.required = True
    pv = sub.add_parser("validate")
    pv.add_argument("dir")
    pp = sub.add_parser("plan")
    pp.add_argument("dir")
    pp.add_argument("--os", dest="os_name")
    pp.add_argument("--os-version", dest="os_version")
    pp.add_argument("--module", dest="modules", nargs="+", action="append")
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
        payload, _ = validate_tree(args.dir)
        sys.stdout.write(json.dumps(payload) + "\n")
        return 0 if payload["valid"] else 1

    if args.command == "list-profiles":
        try:
            out = list_profiles(args.dir)
        except PlanError as exc:
            sys.stderr.write(json.dumps(exc.payload) + "\n")
            return 1
        sys.stdout.write(json.dumps(out) + "\n")
        return 0

    if args.command == "build":
        try:
            if not args.os_name:
                raise PlanError("missing_flag", "--os is required for build")
            if args.os_version is not None and \
                    args.os_version not in OS_VERSIONS:
                raise PlanError("unknown_os_version",
                                "unknown version '%s'" % args.os_version)
            out = build_packages(args.dir, args.os_name, args.os_version,
                                 args.profile, args.output, args.release)
        except PlanError as exc:
            sys.stderr.write(json.dumps(exc.payload) + "\n")
            return 1
        except OSError as exc:
            sys.stderr.write(json.dumps({"error": "io_error",
                                         "details": str(exc)}) + "\n")
            return 1
        sys.stdout.write(json.dumps(out) + "\n")
        return 0

    modules = None
    if args.modules is not None:
        modules = set(m for group in args.modules for m in group)
    try:
        if args.os_version is not None and \
                args.os_version not in OS_VERSIONS:
            raise PlanError("unknown_os_version",
                            "unknown version '%s'" % args.os_version)
        plan = build_plan(args.dir, args.os_name, modules, args.os_version,
                          args.profile)
    except PlanError as exc:
        sys.stderr.write(json.dumps(exc.payload) + "\n")
        return 1
    sys.stdout.write(json.dumps(plan) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
