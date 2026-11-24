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


class _Missing(object):
    pass


MISSING = _Missing()


def _is_str(v):
    return isinstance(v, str)


def _fmt(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


# ---------------------------------------------------------------- discovery

def parse_file(path):
    """Return (data, error). data is MISSING on parse error."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        return MISSING, "parse error: %s" % exc
    try:
        if path.lower().endswith(".json"):
            return json.loads(text), None
        return yaml.safe_load(text), None
    except Exception as exc:  # noqa: BLE001
        msg = " ".join(str(exc).split())
        return MISSING, "parse error: %s" % msg


def discover(root):
    """Return list of dicts: {path, abspath, rel_dir, data, parse_error}."""
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(filenames):
            if not name.lower().endswith(CONFIG_EXTS):
                continue
            full = os.path.join(dirpath, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            data, err = parse_file(full)
            if err is None and not (isinstance(data, dict) and "version" in data):
                continue  # not a rig config
            rel_dir = os.path.dirname(rel)
            found.append({
                "path": rel,
                "abspath": full,
                "dir": os.path.dirname(full),
                "rel_dir": rel_dir,
                "data": data,
                "parse_error": err,
            })
    found.sort(key=lambda f: f["path"])
    return found


# --------------------------------------------------------------- validation

def validate_config(data):
    errors = []
    # 2. version
    version = data.get("version", MISSING)
    if not _is_str(version):
        errors.append("version: must be a string")
    elif version != "1":
        errors.append("unsupported version '%s'" % version)

    # 3. schema
    schema = data.get("schema", MISSING)
    if schema is MISSING:
        errors.append("schema: required")
        return errors
    if not _is_str(schema):
        errors.append("schema: must be a string")
        return errors
    if schema not in KNOWN_SCHEMAS:
        errors.append("schema: unrecognized schema '%s'" % schema)
        return errors

    if schema == "module":
        validate_module(data, errors)
    elif schema == "preferences":
        validate_preferences(data, errors)
    elif schema == "dock":
        validate_dock(data, errors)
    elif schema == "environments":
        validate_environments(data, errors)
    elif schema == "manifest":
        validate_manifest(data, errors)
    validate_depends_on(data, errors)
    return errors


def validate_depends_on(data, errors):
    deps = data.get("depends_on", MISSING)
    if deps is MISSING:
        return
    if not isinstance(deps, list):
        errors.append("depends_on: must be a list of non-empty strings")
        return
    for i, d in enumerate(deps):
        if not _is_str(d) or not d.strip():
            errors.append("depends_on[%d]: must be a non-empty string" % i)


def _check_nonempty_str(obj, key, prefix, errors):
    v = obj.get(key, MISSING)
    if v is MISSING:
        errors.append("%s.%s: required" % (prefix, key))
        return False
    if not _is_str(v):
        errors.append("%s.%s: must be a string" % (prefix, key))
        return False
    if not v.strip():
        errors.append("%s.%s: must be non-empty" % (prefix, key))
        return False
    return True


def validate_environments(data, errors):
    envs = data.get("environments", MISSING)
    if envs is MISSING:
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
        _check_nonempty_str(env, "language", p, errors)
        versions = env.get("versions", MISSING)
        valid_versions = None
        if versions is MISSING:
            errors.append("%s.versions: required" % p)
        elif not isinstance(versions, list) or not versions:
            errors.append("%s.versions: must be a non-empty list of strings" % p)
        else:
            valid_versions = []
            for j, v in enumerate(versions):
                if not _is_str(v) or not v.strip():
                    errors.append("%s.versions[%d]: must be a non-empty string" % (p, j))
                else:
                    valid_versions.append(v)
        mgr = env.get("manager", MISSING)
        if mgr is MISSING:
            errors.append("%s.manager: required" % p)
            continue
        if not isinstance(mgr, dict):
            errors.append("%s.manager: must be an object" % p)
            continue
        mp = p + ".manager"
        _check_nonempty_str(mgr, "name", mp, errors)
        plugins = mgr.get("plugins", MISSING)
        if plugins is MISSING:
            continue
        if not isinstance(plugins, list):
            errors.append("%s.plugins: must be a list" % mp)
            continue
        for m, plug in enumerate(plugins):
            pp = "%s.plugins[%d]" % (mp, m)
            if not isinstance(plug, dict):
                errors.append("%s: must be an object" % pp)
                continue
            _check_nonempty_str(plug, "name", pp, errors)
            venvs = plug.get("virtual_environments", MISSING)
            if venvs is MISSING:
                continue
            if not isinstance(venvs, list):
                errors.append("%s.virtual_environments: must be a list" % pp)
                continue
            for k, ve in enumerate(venvs):
                vp = "%s.virtual_environments[%d]" % (pp, k)
                if not isinstance(ve, dict):
                    errors.append("%s: must be an object" % vp)
                    continue
                if _check_nonempty_str(ve, "version", vp, errors) and \
                        valid_versions is not None and ve["version"] not in valid_versions:
                    errors.append("%s.version: '%s' is not in the environment's versions list"
                                  % (vp, ve["version"]))
                _check_nonempty_str(ve, "name", vp, errors)


def validate_manifest(data, errors):
    profiles = data.get("profiles", MISSING)
    if profiles is MISSING:
        errors.append("profiles: required")
        return
    if not isinstance(profiles, dict) or not profiles:
        errors.append("profiles: must be a non-empty object")
        return
    for name in profiles:
        prof = profiles[name]
        p = "profiles.%s" % name
        if not isinstance(prof, dict):
            errors.append("%s: must be an object" % p)
            continue
        mods = prof.get("modules", MISSING)
        if mods is MISSING:
            errors.append("%s.modules: required" % p)
        elif not isinstance(mods, list) or not mods:
            errors.append("%s.modules: must be a non-empty list of strings" % p)
        else:
            for i, m in enumerate(mods):
                if not _is_str(m) or not m.strip():
                    errors.append("%s.modules[%d]: must be a non-empty string" % (p, i))
        if "extends" in prof:
            ext = prof["extends"]
            if not _is_str(ext) or not ext.strip():
                errors.append("%s.extends: must be a non-empty string" % p)
            elif ext not in profiles:
                errors.append("%s.extends: unknown profile '%s'" % (p, ext))


def validate_preferences(data, errors):
    prefs = data.get("preferences", MISSING)
    if prefs is MISSING:
        errors.append("preferences: required")
        return
    if not isinstance(prefs, list):
        errors.append("preferences: must be a list")
        return
    for i, p in enumerate(prefs):
        if not isinstance(p, dict):
            errors.append("preferences[%d]: must be an object" % i)
            continue
        for key in ("name", "domain", "key", "apply_command"):
            v = p.get(key, MISSING)
            if v is MISSING:
                errors.append("preferences[%d].%s: required" % (i, key))
            elif not _is_str(v):
                errors.append("preferences[%d].%s: must be a string" % (i, key))
            elif not v.strip():
                errors.append("preferences[%d].%s: must be non-empty" % (i, key))
        if "value" not in p:
            errors.append("preferences[%d].value: required" % i)
        vt = p.get("value_type", MISSING)
        if vt is MISSING:
            errors.append("preferences[%d].value_type: required" % i)
        elif not _is_str(vt) or vt not in VALUE_TYPES:
            errors.append(
                "preferences[%d].value_type: must be 'bool', 'int', 'string', or 'float', got '%s'"
                % (i, _fmt(vt)))
        for key in ("check_command", "expected_state"):
            if key in p and not _is_str(p[key]):
                errors.append("preferences[%d].%s: must be a string" % (i, key))
        bounds = {}
        for key in ("min_version", "max_version"):
            if key not in p:
                continue
            v = p[key]
            if not _is_str(v) or v not in OS_VERSIONS:
                errors.append("preferences[%d].%s: unknown version '%s'" % (i, key, _fmt(v)))
            else:
                bounds[key] = v
        if len(bounds) == 2 and \
                OS_VERSIONS.index(bounds["min_version"]) > OS_VERSIONS.index(bounds["max_version"]):
            errors.append("preferences[%d]: min_version '%s' is later than max_version '%s'"
                          % (i, bounds["min_version"], bounds["max_version"]))
        if "enabled" in p and not isinstance(p["enabled"], bool):
            errors.append("preferences[%d].enabled: must be a boolean" % i)


def validate_dock(data, errors):
    if data.get("os", MISSING) != "macos":
        errors.append("dock: 'os' is required and must be 'macos'")
    items = data.get("items", MISSING)
    if items is MISSING:
        errors.append("dock.items: required")
    elif not isinstance(items, list) or not items:
        errors.append("dock.items: must be a non-empty list of strings")
    else:
        for i, item in enumerate(items):
            if not _is_str(item) or not item.strip():
                errors.append("dock.items[%d]: must be a non-empty string" % i)


def validate_module(data, errors):
    # 4-8. os
    osv = data.get("os", MISSING)
    if osv is not MISSING:
        if not isinstance(osv, dict):
            errors.append("os: must be an object")
        else:
            name = osv.get("name", MISSING)
            if name is MISSING:
                errors.append("os.name: required")
            elif not _is_str(name):
                errors.append("os.name: must be a string")
            elif name not in OS_NAMES:
                errors.append("os.name: unsupported os '%s' (invalid value; must be one of: macos, linux)" % name)

            pm = osv.get("package_manager", MISSING)
            if pm is not MISSING:
                if not _is_str(pm):
                    errors.append("os.package_manager: must be a string")
                elif pm not in PACKAGE_MANAGERS:
                    errors.append(
                        "os.package_manager: unsupported package manager '%s' (invalid value; must be one of: brew, apt, yum)" % pm)
            elif "packages" in osv or "applications" in osv:
                errors.append(
                    "os.package_manager: required when packages or applications are present")

            for key in ("packages", "applications"):
                if key not in osv:
                    continue
                items = osv[key]
                if not isinstance(items, list):
                    errors.append("os.%s: must be a list" % key)
                    continue
                for i, item in enumerate(items):
                    if not _is_str(item) or not item.strip():
                        errors.append("os.%s[%d]: must be a non-empty string" % (key, i))

    # 9-13. actions
    actions = data.get("actions", MISSING)
    if actions is MISSING:
        return
    if not isinstance(actions, list):
        errors.append("actions: must be a list")
        return
    objs = []
    for i, act in enumerate(actions):
        if not isinstance(act, dict):
            errors.append("actions[%d]: must be an object" % i)
        else:
            objs.append((i, act))

    types = {}
    for i, act in objs:
        t = act.get("type", MISSING)
        if t is MISSING:
            errors.append("actions[%d].type: required" % i)
        elif not _is_str(t):
            errors.append("actions[%d].type: must be a string" % i)
        elif t not in ACTION_TYPES:
            errors.append("actions[%d].type: unknown action type '%s'" % (i, t))
        else:
            types[i] = t

    sources = {}
    for i, act in objs:
        s = act.get("source", MISSING)
        if s is MISSING:
            errors.append("actions[%d].source: required" % i)
        elif not _is_str(s):
            errors.append("actions[%d].source: must be a string" % i)
        elif not s.strip():
            errors.append("actions[%d].source: must be non-empty" % i)
        elif s != "*" and s.startswith("/"):
            errors.append(
                "actions[%d].source: invalid source '%s': must be module-relative "
                "(a relative path within the module directory); absolute path not allowed; "
                "must not start with '/' (must not start with /)" % (i, s))
        else:
            sources[i] = s

    for i, act in objs:
        t = types.get(i)
        d = act.get("destination", MISSING)
        if t == "run":
            # destination ignored for run, but validate format if present
            if d is MISSING:
                continue
        if d is MISSING:
            if t in ("link", "copy"):
                errors.append("actions[%d].destination: required" % i)
            continue
        if not _is_str(d):
            errors.append("actions[%d].destination: must be a string" % i)
            continue
        if not (d.startswith("/") or d.startswith("~")):
            errors.append(
                "actions[%d].destination: must be an absolute path or start with '~'" % i)
            continue
        if sources.get(i) == "*" and not d.endswith("/"):
            errors.append(
                "actions[%d].destination: must end with '/' for wildcard source" % i)

    for i, act in objs:
        for key in ("hidden", "elevated"):
            if key in act and not isinstance(act[key], bool):
                errors.append("actions[%d].%s: must be a boolean" % (i, key))


def run_validation(root):
    files = discover(root)
    results = []
    for f in files:
        if f["parse_error"] is not None:
            f["errors"] = [f["parse_error"]]
        else:
            f["errors"] = validate_config(f["data"])

    # 14. duplicate module schemas per directory
    by_dir = {}
    for f in files:
        if f["parse_error"] is None and f["data"].get("schema") == "module" \
                and f["rel_dir"] != "":
            by_dir.setdefault(f["rel_dir"], []).append(f)
    for rel_dir, group in by_dir.items():
        if len(group) > 1:
            for f in group[1:]:
                f["errors"].append("duplicate 'module' schema in '%s'" % rel_dir)

    docks = [f for f in files if f["parse_error"] is None
             and f["data"].get("schema") == "dock"]
    for f in docks[1:]:
        f["errors"].append("multiple 'dock' schemas found \u2014 only one is allowed")

    manifests = [f for f in files if f["parse_error"] is None
                 and f["data"].get("schema") == "manifest"]
    root_manifests = []
    for f in manifests:
        if f["rel_dir"] != "":
            f["errors"].append("manifest schema must be in the root directory, found in '%s'"
                               % f["rel_dir"])
        else:
            root_manifests.append(f)
    for f in root_manifests[1:]:
        f["errors"].append("multiple 'manifest' schemas found — only one is allowed")

    all_valid = True
    for f in files:
        entry = {"path": f["path"], "valid": not f["errors"]}
        if f["errors"]:
            entry["errors"] = list(f["errors"])
            all_valid = False
        results.append(entry)
    return {"valid": all_valid, "files": results}, files


# ------------------------------------------------------------------ planning

def expand_home(path):
    if not path.startswith("~"):
        return path
    home = os.environ.get("HOME") or os.path.expanduser("~")
    rest = path[1:]
    if rest and not rest.startswith("/"):
        rest = "/" + rest
    return os.path.normpath(home + rest) + ("/" if path.endswith("/") and rest else "")


def hide(name):
    return name if name.startswith(".") else "." + name


def apply_hidden(dest, hidden):
    if not hidden:
        return dest
    head, tail = os.path.split(dest.rstrip("/") if dest != "/" else dest)
    if not tail:
        return dest
    return os.path.join(head, hide(tail))


class PlanError(Exception):
    def __init__(self, kind, details):
        Exception.__init__(self, details)
        self.kind = kind
        self.details = details


def wildcard_files(module_dir):
    out = []
    for name in sorted(os.listdir(module_dir)):
        full = os.path.join(module_dir, name)
        if os.path.isdir(full):
            continue
        if name.startswith("."):
            continue
        if name.lower().endswith(CONFIG_EXTS):
            continue
        out.append(name)
    return out


def plan_file_actions(name, f):
    data = f["data"]
    module_dir = os.path.abspath(f["dir"])
    actions = []
    for act in data.get("actions") or []:
        t = act["type"]
        src = act["source"]
        hidden = act.get("hidden", False)
        elevated = act.get("elevated", False)
        dest = act.get("destination")
        if src == "*":
            for fname in wildcard_files(module_dir):
                item = {"type": t, "source": os.path.join(module_dir, fname)}
                if t != "run":
                    dname = hide(fname) if hidden else fname
                    item["destination"] = os.path.normpath(expand_home(dest) + "/" + dname)
                item["elevated"] = elevated
                actions.append(item)
            continue
        src_abs = os.path.normpath(os.path.join(module_dir, src))
        if not os.path.exists(src_abs):
            raise PlanError(
                "file_not_found",
                "module '%s': missing source file '%s'" % (name, src))
        item = {"type": t, "source": src_abs}
        if t != "run":
            item["destination"] = apply_hidden(os.path.normpath(expand_home(dest)), hidden)
        item["elevated"] = elevated
        actions.append(item)
    return actions


def version_ok(p, os_version):
    if os_version is None:
        return True
    idx = OS_VERSIONS.index(os_version)
    lo = OS_VERSIONS.index(p["min_version"]) if "min_version" in p else 0
    hi = OS_VERSIONS.index(p["max_version"]) if "max_version" in p else len(OS_VERSIONS) - 1
    return lo <= idx <= hi


def plan_preferences(f, os_version):
    out = []
    for p in f["data"].get("preferences") or []:
        if p.get("enabled", True) is False:
            continue
        if not version_ok(p, os_version):
            continue
        item = {"type": "set_preference"}
        for key in ("name", "domain", "key", "value", "value_type", "apply_command"):
            item[key] = p[key]
        if "check_command" in p:
            item["check_command"] = p["check_command"]
            if "expected_state" in p:
                item["expected_state"] = p["expected_state"]
        out.append(item)
    return out


def plan_module(name, group, os_name, os_version):
    """Return module plan dict or None if excluded."""
    mod = group.get("module")
    prefs = group.get("preferences", [])
    dock = group.get("dock")
    envs = group.get("environments", [])
    if mod is not None and os_name is not None:
        osv = mod["data"].get("os")
        if isinstance(osv, dict) and osv.get("name") != os_name:
            return None
    if dock is not None and os_name is not None and os_name != "macos":
        dock = None
    if mod is None and not prefs and dock is None and not envs:
        return None

    actions = []
    if mod is not None:
        osv = mod["data"].get("os")
        if isinstance(osv, dict):
            pm = osv.get("package_manager")
            for pkg in sorted(osv.get("packages") or []):
                actions.append({"type": "install_package", "manager": pm, "package": pkg})
            for app in sorted(osv.get("applications") or []):
                actions.append({"type": "install_application", "manager": pm,
                                "application": app})
        actions.extend(plan_file_actions(name, mod))
    for pf in prefs:
        actions.extend(plan_preferences(pf, os_version))
    if dock is not None:
        actions.append({"type": "configure_dock", "items": list(dock["data"]["items"])})
    for ef in envs:
        actions.extend(plan_environments(ef))
    return {"name": name, "actions": actions}


def plan_environments(f):
    out = []
    for env in f["data"]["environments"]:
        lang = env["language"]
        mgr = env["manager"]
        mname = mgr["name"]
        for v in env["versions"]:
            out.append({"type": "install_runtime", "language": lang, "version": v,
                        "manager": mname})
        plugins = mgr.get("plugins") or []
        for plug in plugins:
            out.append({"type": "install_plugin", "manager": mname, "plugin": plug["name"]})
        for plug in plugins:
            for ve in plug.get("virtual_environments") or []:
                out.append({"type": "create_virtual_env", "language": lang,
                            "manager": mname, "plugin": plug["name"],
                            "version": ve["version"], "name": ve["name"]})
    return out


class DependencyError(Exception):
    def __init__(self, payload):
        Exception.__init__(self, payload["error"])
        self.payload = payload


def order_modules(modules, deps, priority=None):
    """Topologically order modules (alphabetical or priority tie-break)."""
    import heapq
    names = set(m["name"] for m in modules)
    for n in sorted(names):
        for d in sorted(deps.get(n, ())):
            if d not in names:
                raise DependencyError({"error": "missing_dependency", "module": n,
                                       "missing": d})
    indeg = dict((n, len(deps.get(n, ()))) for n in names)
    dependents = dict((n, []) for n in names)
    for n in names:
        for d in deps.get(n, ()):
            dependents[d].append(n)
    def key(n):
        if priority is not None:
            return (priority.get(n, len(priority)), n)
        return (0, n)
    heap = [(key(n), n) for n in names if indeg[n] == 0]
    heapq.heapify(heap)
    order = []
    while heap:
        _, n = heapq.heappop(heap)
        order.append(n)
        for c in dependents[n]:
            indeg[c] -= 1
            if indeg[c] == 0:
                heapq.heappush(heap, (key(c), c))
    if len(order) != len(names):
        remaining = set(names) - set(order)
        raise DependencyError({"error": "circular_dependency",
                               "cycle": find_cycle(remaining, deps)})
    by_name = dict((m["name"], m) for m in modules)
    return [by_name[n] for n in order]


def find_cycle(nodes, deps):
    # Every remaining node has an unresolved dependency inside the remaining
    # set, so following dependencies must eventually revisit a node.
    start = min(nodes)
    path = [start]
    pos = {start: 0}
    cur = start
    while True:
        nxt = sorted(d for d in deps.get(cur, ()) if d in nodes)[0]
        if nxt in pos:
            return path[pos[nxt]:] + [nxt]
        pos[nxt] = len(path)
        path.append(nxt)
        cur = nxt


class ConflictError(Exception):
    def __init__(self, conflicts):
        Exception.__init__(self, "conflict")
        self.conflicts = conflicts


def find_conflicts(modules):
    by_dest = {}
    for m in modules:
        for a in m["actions"]:
            if a["type"] in ("link", "copy"):
                by_dest.setdefault(a["destination"], []).append(
                    {"module": m["name"], "type": a["type"], "source": a["source"]})
    conflicts = []
    for dest in sorted(by_dest):
        srcs = by_dest[dest]
        if len(srcs) > 1:
            srcs.sort(key=lambda s: (s["module"], s["source"], s["type"]))
            conflicts.append({"destination": dest, "sources": srcs})
    return conflicts


class ProfileError(Exception):
    def __init__(self, payload):
        Exception.__init__(self, payload["error"])
        self.payload = payload


def find_manifest(files):
    for f in files:
        if f["rel_dir"] == "" and f["parse_error"] is None and \
                f["data"].get("schema") == "manifest":
            return f
    return None


def resolve_profile(profiles, name):
    """Return ordered, deduplicated module list for profile `name`."""
    chain = []
    pos = {}
    cur = name
    while cur is not None:
        if cur in pos:
            raise ProfileError({"error": "circular_inheritance",
                                "cycle": chain[pos[cur]:] + [cur]})
        pos[cur] = len(chain)
        chain.append(cur)
        cur = profiles[cur].get("extends")
    out = []
    seen = set()
    for pname in reversed(chain):
        for m in profiles[pname]["modules"]:
            if m not in seen:
                seen.add(m)
                out.append(m)
    return out


def check_profile(pname, resolved, known):
    missing = sorted(set(m for m in resolved if m not in known))
    if missing:
        raise ProfileError({"error": "invalid_profile", "profile": pname,
                            "missing_modules": missing})


def list_profiles(root):
    payload, files = run_validation(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    manifest = find_manifest(files)
    if manifest is None:
        return {"profiles": []}
    profiles = manifest["data"]["profiles"]
    known = set(collect_groups(files))
    resolved = {}
    for name in sorted(profiles):
        resolved[name] = resolve_profile(profiles, name)
    for name in sorted(profiles):
        check_profile(name, resolved[name], known)
    return {"profiles": [{"name": n, "modules": sorted(resolved[n])}
                         for n in sorted(profiles)]}


def build_plan(root, os_name, module_names, os_version=None, profile=None,
               profile_scope=None):
    payload, files = run_validation(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    if not files:
        raise PlanError("no_configs", "no valid rig config files discovered in '%s'" % root)
    if os_version is not None and os_version not in OS_VERSIONS:
        raise PlanError("unknown_os_version", "unknown version '%s'" % os_version)

    groups = collect_groups(files)
    deps = dict((name, groups[name].get("depends_on", set())) for name in groups)

    priority = None
    if profile is not None:
        manifest = find_manifest(files)
        if manifest is None:
            raise PlanError("no_manifest", "no manifest found but --profile was specified")
        profiles = manifest["data"]["profiles"]
        if profile not in profiles:
            raise PlanError("unknown_profile", "unknown profile '%s'" % profile)
        # Validate the whole manifest (like list-profiles): resolve every
        # profile and report the alphabetically first invalid one.
        all_resolved = {}
        for name in sorted(profiles):
            all_resolved[name] = resolve_profile(profiles, name)
        known = set(groups)
        scope = sorted(profiles) if profile_scope is None else sorted(profile_scope)
        for name in scope:
            check_profile(name, all_resolved[name], known)
        resolved = all_resolved[profile]
        if module_names is not None:
            resolved = [m for m in resolved if m in module_names]
        # auto-include dependencies (transitively), appended in discovery order
        ordered = list(resolved)
        seen = set(ordered)
        i = 0
        while i < len(ordered):
            for d in sorted(deps.get(ordered[i], ())):
                if d not in seen and d in groups:
                    seen.add(d)
                    ordered.append(d)
            i += 1
        module_names = seen
        priority = dict((n, idx) for idx, n in enumerate(ordered))

    modules = []
    for name in sorted(groups):
        if module_names is not None and name not in module_names:
            continue
        m = plan_module(name, groups[name], os_name, os_version)
        if m is not None:
            modules.append(m)

    modules = order_modules(modules, deps, priority)

    conflicts = find_conflicts(modules)
    if conflicts:
        raise ConflictError(conflicts)
    return {"modules": modules}


def collect_groups(files):
    groups = {}
    for f in files:
        if f["rel_dir"] == "":
            continue
        schema = f["data"].get("schema")
        if schema == "manifest":
            continue
        g = groups.setdefault(f["rel_dir"], {})
        if schema == "module":
            g["module"] = f
        elif schema == "preferences":
            g.setdefault("preferences", []).append(f)
        elif schema == "dock":
            g["dock"] = f
        elif schema == "environments":
            g.setdefault("environments", []).append(f)
        dl = f["data"].get("depends_on")
        if isinstance(dl, list):
            g.setdefault("depends_on", set()).update(dl)
    return groups


# --------------------------------------------------------------------- build

INSTALLER_NAME = "install.sh"

INSTALLER_HEADER = r'''#!/usr/bin/env bash
# Generated by rig. Standalone installer for profile %(profile)s on %(os)s.
set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
cd "$SCRIPT_DIR" || exit 1

DRY_RUN=0
for _arg in "$@"; do
  case "$_arg" in
    --dry-run) DRY_RUN=1 ;;
    -h|--help) echo "usage: $0 [--dry-run]"; exit 0 ;;
    *) echo "unknown argument: $_arg" >&2; exit 2 ;;
  esac
done

RIG_FAILED=0

rig_fail() {
  echo "[rig] error: $*" >&2
  RIG_FAILED=1
}

as_root() {
  if [ "$(id -u)" = "0" ]; then
    "$@"
  elif command -v sudo >/dev/null 2>&1; then
    sudo "$@"
  else
    "$@"
  fi
}

maybe_root() {
  local elevated="$1"; shift
  if [ "$elevated" = "1" ]; then as_root "$@"; else "$@"; fi
}

rig_pkg() {
  local manager="$1" kind="$2" name="$3"
  case "$manager" in
    brew)
      if [ "$kind" = "application" ]; then
        brew list --cask "$name" >/dev/null 2>&1 || brew install --cask "$name"
      else
        brew list --formula "$name" >/dev/null 2>&1 || brew install "$name"
      fi ;;
    apt)
      DEBIAN_FRONTEND=noninteractive as_root apt-get install -y "$name" ;;
    yum)
      as_root yum install -y "$name" ;;
    *)
      "$manager" install "$name" ;;
  esac
}

rig_link() {
  local src="$SCRIPT_DIR/$1" dest="$2" elevated="$3"
  maybe_root "$elevated" mkdir -p "$(dirname "$dest")" &&
  maybe_root "$elevated" ln -sfn "$src" "$dest"
}

rig_copy() {
  local src="$SCRIPT_DIR/$1" dest="$2" elevated="$3"
  maybe_root "$elevated" mkdir -p "$(dirname "$dest")" || return 1
  if [ -d "$src" ]; then
    maybe_root "$elevated" rm -rf "$dest" &&
    maybe_root "$elevated" cp -R "$src" "$dest"
  else
    if [ -L "$dest" ] || [ -d "$dest" ]; then maybe_root "$elevated" rm -rf "$dest"; fi
    maybe_root "$elevated" cp -f "$src" "$dest"
  fi
}

rig_run() {
  local src="$SCRIPT_DIR/$1" elevated="$2"
  if [ -x "$src" ] && [ ! -d "$src" ]; then
    maybe_root "$elevated" "$src"
  else
    maybe_root "$elevated" bash "$src"
  fi
}

rig_pref() {
  local apply="$1" check="$2" expected="$3" has_check="$4"
  if [ "$has_check" = "1" ]; then
    local current
    current="$(bash -c "$check" 2>/dev/null)"
    if [ "$current" = "$expected" ]; then
      return 0
    fi
  fi
  bash -c "$apply"
}

rig_dock() {
  if command -v dockutil >/dev/null 2>&1; then
    dockutil --remove all --no-restart >/dev/null 2>&1 || true
    local item
    for item in "$@"; do
      dockutil --add "$item" --no-restart >/dev/null 2>&1 || dockutil --add "$item" --no-restart
    done
  else
    defaults write com.apple.dock persistent-apps -array || return 1
    local item
    for item in "$@"; do
      defaults write com.apple.dock persistent-apps -array-add \
        "<dict><key>tile-data</key><dict><key>file-data</key><dict><key>_CFURLString</key><string>${item}</string><key>_CFURLStringType</key><integer>0</integer></dict></dict></dict>"
    done
  fi
  killall Dock >/dev/null 2>&1 || true
}

rig_mgr_root() {
  local manager="$1" var root
  var="$(printf '%%s' "$manager" | tr '[:lower:]' '[:upper:]')_ROOT"
  root="${!var:-}"
  if [ -z "$root" ]; then root="$HOME/.$manager"; fi
  printf '%%s\n' "$root"
}

rig_runtime() {
  local manager="$1" language="$2" version="$3"
  case "$manager" in
    asdf)
      asdf plugin add "$language" >/dev/null 2>&1 || true
      asdf install "$language" "$version" ;;
    mise|rtx)
      "$manager" install "$language@$version" ;;
    nvm)
      if [ -s "${NVM_DIR:-$HOME/.nvm}/nvm.sh" ]; then . "${NVM_DIR:-$HOME/.nvm}/nvm.sh"; fi
      nvm install "$version" ;;
    rustup)
      rustup toolchain install "$version" ;;
    *)
      "$manager" install -s "$version" ;;
  esac
}

rig_plugin() {
  local manager="$1" plugin="$2"
  case "$manager" in
    asdf|mise|rtx)
      "$manager" plugin add "$plugin" >/dev/null 2>&1 || "$manager" plugin list 2>/dev/null | grep -qx "$plugin" ;;
    pyenv|rbenv|nodenv|goenv|jenv|plenv|phpenv)
      local root
      root="$(rig_mgr_root "$manager")"
      if [ -d "$root/plugins/$plugin" ]; then return 0; fi
      mkdir -p "$root/plugins" &&
      git clone "https://github.com/$manager/$plugin.git" "$root/plugins/$plugin" ;;
    *)
      "$manager" plugin install "$plugin" ;;
  esac
}

rig_venv() {
  local manager="$1" plugin="$2" language="$3" version="$4" name="$5"
  case "$manager" in
    pyenv)
      if pyenv versions --bare 2>/dev/null | grep -qx "$name"; then return 0; fi
      pyenv virtualenv "$version" "$name" ;;
    asdf)
      asdf "${plugin#asdf-}" create "$version" "$name" 2>/dev/null ||
        asdf venv create "$language" "$version" "$name" ;;
    *)
      "$manager" virtualenv "$version" "$name" ;;
  esac
}

rig_step() {
  # $1 = dry-run line, rest = command
  local line="$1"; shift
  if [ "$DRY_RUN" = "1" ]; then
    printf '%%s\n' "$line"
    return 0
  fi
  printf '%%s\n' "$line"
  "$@" || rig_fail "action failed: ${line#\[rig\] }"
}

'''

INSTALLER_FOOTER = r'''
if [ "$DRY_RUN" = "1" ]; then
  exit 0
fi
exit "$RIG_FAILED"
'''


def _q(s):
    import shlex
    return shlex.quote(str(s))


def _package_source(root_abs, src_abs, module_name):
    rel = os.path.relpath(src_abs, root_abs).replace(os.sep, "/")
    if rel == ".." or rel.startswith("../"):
        rel = module_name + "/_external/" + os.path.basename(src_abs.rstrip("/"))
    return rel


def installer_lines(plan, root_abs):
    """Return (script body lines, list of (abs_src, rel_src))."""
    body = []
    files = []
    for m in plan["modules"]:
        body.append("# module: %s" % m["name"])
        for a in m["actions"]:
            t = a["type"]
            if t in ("install_package", "install_application"):
                kind = "package" if t == "install_package" else "application"
                line = "[rig] %s %s %s" % (t, a["manager"], a[kind])
                cmd = ["rig_pkg", a["manager"], kind, a[kind]]
            elif t in ("link", "copy", "run"):
                rel = _package_source(root_abs, a["source"], m["name"])
                files.append((a["source"], rel))
                el = "1" if a.get("elevated") else "0"
                if t == "run":
                    line = "[rig] run %s" % rel
                    cmd = ["rig_run", rel, el]
                else:
                    line = "[rig] %s %s %s" % (t, rel, a["destination"])
                    cmd = ["rig_" + t, rel, a["destination"], el]
            elif t == "set_preference":
                line = "[rig] set_preference %s" % a["name"]
                has = "check_command" in a and "expected_state" in a
                cmd = ["rig_pref", a["apply_command"], a.get("check_command", ""),
                       a.get("expected_state", ""), "1" if has else "0"]
            elif t == "configure_dock":
                line = "[rig] configure_dock %d items" % len(a["items"])
                cmd = ["rig_dock"] + list(a["items"])
            elif t == "install_runtime":
                line = "[rig] install_runtime %s %s %s" % (a["manager"], a["language"],
                                                         a["version"])
                cmd = ["rig_runtime", a["manager"], a["language"], a["version"]]
            elif t == "install_plugin":
                line = "[rig] install_plugin %s %s" % (a["manager"], a["plugin"])
                cmd = ["rig_plugin", a["manager"], a["plugin"]]
            elif t == "create_virtual_env":
                line = "[rig] create_virtual_env %s %s %s" % (a["manager"], a["plugin"],
                                                             a["name"])
                cmd = ["rig_venv", a["manager"], a["plugin"], a["language"],
                       a["version"], a["name"]]
            else:
                continue
            body.append("rig_step %s %s" % (_q(line), " ".join(_q(c) for c in cmd)))
    return body, files


def _remove_path(path):
    import shutil
    if os.path.islink(path) or os.path.isfile(path):
        os.remove(path)
    elif os.path.isdir(path):
        shutil.rmtree(path)


def write_package(pkg_dir, profile, os_name, plan, root_abs):
    import shutil
    body, files = installer_lines(plan, root_abs)
    _remove_path(pkg_dir)
    os.makedirs(pkg_dir)
    for src, rel in files:
        dest = os.path.join(pkg_dir, *rel.split("/"))
        if os.path.lexists(dest):
            continue
        parent = os.path.dirname(dest)
        if not os.path.isdir(parent):
            os.makedirs(parent)
        if os.path.isdir(src):
            shutil.copytree(src, dest, symlinks=False)
        else:
            shutil.copy2(src, dest)
    script = INSTALLER_HEADER % {"profile": profile, "os": os_name}
    script += "\n".join(body) + "\n" + INSTALLER_FOOTER
    ipath = os.path.join(pkg_dir, INSTALLER_NAME)
    with open(ipath, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(script)
    os.chmod(ipath, 0o755)


def write_archive(pkg_dir, archive_path):
    import tarfile
    _remove_path(archive_path)
    tmp = archive_path + ".tmp"
    with tarfile.open(tmp, "w:gz") as tar:
        for name in sorted(os.listdir(pkg_dir)):
            tar.add(os.path.join(pkg_dir, name), arcname=name)
    os.replace(tmp, archive_path)


def _safe_name(s):
    # Injective encoding: anything outside [A-Za-z0-9_.-] (including the
    # '@' component separator) is escaped as %XX so distinct names never map
    # to the same path.
    out = []
    for c in s:
        if (c.isascii() and c.isalnum()) or c in "-_.":
            out.append(c)
        else:
            out.extend("%%%02X" % b for b in c.encode("utf-8"))
    out = "".join(out)
    if out in ("", ".", ".."):
        out = "".join("%%%02X" % b for b in s.encode("utf-8")) or "%00"
    return out


def run_build(root, os_name, os_version, profile, output, release):
    # Compute every plan before writing anything.
    targets = []
    if profile is not None:
        targets.append((profile, build_plan(root, os_name, None, os_version, profile)))
    else:
        payload, files = run_validation(root)
        if not payload["valid"]:
            raise PlanError("validation_failed", payload)
        manifest = find_manifest(files)
        if manifest is None:
            targets.append(("default", build_plan(root, os_name, None, os_version, None)))
        else:
            profiles = manifest["data"]["profiles"]
            extended = set(p.get("extends") for p in profiles.values())
            leaves = sorted(n for n in profiles if n not in extended)
            if not leaves:
                # Only possible with inheritance cycles; surface that error.
                build_plan(root, os_name, None, os_version, sorted(profiles)[0])
            for name in leaves:
                targets.append((name, build_plan(root, os_name, None, os_version, name,
                                                 profile_scope=leaves)))

    if output is None:
        output = "rig-build"
    root_abs = os.path.abspath(root)
    packages = []
    for pname, plan in sorted(targets, key=lambda t: t[0]):
        base = "%s@%s" % (_safe_name(pname), _safe_name(os_name))
        if os_version:
            base += "@" + _safe_name(os_version)
        pkg_dir = os.path.normpath(os.path.join(output, base))
        write_package(pkg_dir, pname, os_name, plan, root_abs)
        entry = {"profile": pname, "os": os_name, "directory": pkg_dir,
                 "modules": [m["name"] for m in plan["modules"]]}
        if release:
            archive = pkg_dir + ".tar.gz"
            write_archive(pkg_dir, archive)
            entry["archive"] = archive
        packages.append(entry)
    return {"packages": packages}


# ----------------------------------------------------------------------- CLI

def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig")
    sub = parser.add_subparsers(dest="command")
    p_val = sub.add_parser("validate")
    p_val.add_argument("dir")
    p_plan = sub.add_parser("plan")
    p_plan.add_argument("dir")
    p_plan.add_argument("--os", dest="os_name", default=None)
    p_plan.add_argument("--module", dest="modules", nargs="+", action="append",
                        default=None)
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
    p_build.add_argument("--release", dest="release", action="store_true")
    args = parser.parse_args(argv)

    if args.command == "build":
        if not args.os_name:
            sys.stderr.write(json.dumps({"error": "missing_flag",
                                         "details": "--os is required for build"}) + "\n")
            return 1
        try:
            out = run_build(args.dir, args.os_name, args.os_version, args.profile,
                            args.output, args.release)
        except (DependencyError, ProfileError) as exc:
            sys.stderr.write(json.dumps(exc.payload) + "\n")
            return 1
        except ConflictError as exc:
            sys.stderr.write(json.dumps({"error": "conflict", "conflicts": exc.conflicts}) + "\n")
            return 1
        except PlanError as exc:
            sys.stderr.write(json.dumps({"error": exc.kind, "details": exc.details}) + "\n")
            return 1
        except OSError as exc:
            sys.stderr.write(json.dumps({"error": "build_failed", "details": str(exc)}) + "\n")
            return 1
        sys.stdout.write(json.dumps(out) + "\n")
        return 0

    if args.command == "list-profiles":
        try:
            out = list_profiles(args.dir)
        except ProfileError as exc:
            sys.stderr.write(json.dumps(exc.payload) + "\n")
            return 1
        except PlanError as exc:
            sys.stderr.write(json.dumps({"error": exc.kind, "details": exc.details}) + "\n")
            return 1
        sys.stdout.write(json.dumps(out) + "\n")
        return 0

    if args.command == "validate":
        payload, _ = run_validation(args.dir)
        sys.stdout.write(json.dumps(payload) + "\n")
        return 0 if payload["valid"] else 1

    if args.command == "plan":
        module_names = None
        if args.modules is not None:
            module_names = set(n for group in args.modules for n in group)
        try:
            plan = build_plan(args.dir, args.os_name, module_names, args.os_version,
                              args.profile)
        except (DependencyError, ProfileError) as exc:
            sys.stderr.write(json.dumps(exc.payload) + "\n")
            return 1
        except ConflictError as exc:
            sys.stderr.write(json.dumps({"error": "conflict", "conflicts": exc.conflicts}) + "\n")
            return 1
        except PlanError as exc:
            sys.stderr.write(json.dumps({"error": exc.kind, "details": exc.details}) + "\n")
            return 1
        sys.stdout.write(json.dumps(plan) + "\n")
        return 0

    parser.print_help(sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
