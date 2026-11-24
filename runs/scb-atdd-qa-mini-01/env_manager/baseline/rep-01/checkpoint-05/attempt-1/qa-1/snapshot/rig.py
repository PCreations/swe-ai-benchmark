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
DOCK_MULTI_MSG = "multiple 'dock' schemas found \u2014 only one is allowed"
MANIFEST_MULTI_MSG = ("multiple 'manifest' schemas found \u2014 only one is "
                      "allowed")


# ---------------------------------------------------------------- discovery

def parse_file(path):
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    if path.lower().endswith(".json"):
        return json.loads(text)
    return yaml.safe_load(text)


def discover(root):
    """Return list of dicts: {path, abs, dir_rel, data, errors}."""
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(filenames):
            if not name.lower().endswith(CONFIG_EXTS):
                continue
            abspath = os.path.join(dirpath, name)
            if not os.path.isfile(abspath):
                continue
            rel = os.path.relpath(abspath, root).replace(os.sep, "/")
            dir_rel = os.path.dirname(rel)
            entry = {"path": rel, "abs": abspath, "dir_rel": dir_rel,
                     "data": None, "errors": []}
            try:
                data = parse_file(abspath)
            except Exception as exc:  # parse error of any kind
                msg = " ".join(str(exc).split())
                entry["errors"].append("parse error: %s" % msg)
                found.append(entry)
                continue
            if not isinstance(data, dict) or "version" not in data:
                continue  # not a rig config
            entry["data"] = data
            found.append(entry)
    found.sort(key=lambda e: e["path"])
    return found


# ---------------------------------------------------------------- validation

def is_nonempty_str(v):
    return isinstance(v, str) and v != ""


def validate_str_list(value, field, errors):
    if not isinstance(value, list):
        errors.append("%s: must be a list" % field)
        return
    for i, item in enumerate(value):
        if not isinstance(item, str):
            errors.append("%s[%d]: must be a string" % (field, i))
        elif item.strip() == "":
            errors.append("%s[%d]: must be a non-empty string (empty string not allowed)" % (field, i))


def validate_config(data):
    errors = []
    # version
    version = data.get("version")
    if not isinstance(version, str):
        errors.append("version: must be a string")
    elif version != "1":
        errors.append("unsupported version '%s'" % version)

    # schema
    schema = data.get("schema")
    if "schema" not in data:
        errors.append("schema: required")
    elif not isinstance(schema, str):
        errors.append("schema: must be a string")
    elif schema not in SCHEMAS:
        errors.append("schema: unrecognized schema '%s'" % schema)

    if "depends_on" in data:
        validate_str_list(data["depends_on"], "depends_on", errors)

    if schema == "environments":
        validate_environments(data, errors)
        return errors
    if schema == "preferences":
        validate_preferences(data, errors)
        return errors
    if schema == "dock":
        validate_dock(data, errors)
        return errors
    if schema == "manifest":
        validate_manifest(data, errors)
        return errors

    # os
    if "os" in data:
        osv = data["os"]
        if not isinstance(osv, dict):
            errors.append("os: must be an object")
        else:
            if "name" not in osv:
                errors.append("os.name: required")
            elif not isinstance(osv["name"], str):
                errors.append("os.name: must be a string")
            elif osv["name"] not in OS_NAMES:
                errors.append("os.name: unsupported os.name '%s' (invalid value; must be one of: macos, linux)" % osv["name"])

            needs_pm = "packages" in osv or "applications" in osv
            if "package_manager" in osv:
                pm = osv["package_manager"]
                if not isinstance(pm, str):
                    errors.append("os.package_manager: must be a string")
                elif pm not in PACKAGE_MANAGERS:
                    errors.append(
                        "os.package_manager: unsupported package_manager '%s' "
                        "(invalid value; must be one of: brew, apt, yum)" % pm)
            elif needs_pm:
                errors.append("os.package_manager: required when packages "
                              "or applications are present")

            if "packages" in osv:
                validate_str_list(osv["packages"], "os.packages", errors)
            if "applications" in osv:
                validate_str_list(osv["applications"], "os.applications",
                                  errors)

    # actions
    if "actions" in data:
        actions = data["actions"]
        if not isinstance(actions, list):
            errors.append("actions: must be a list")
        else:
            for i, act in enumerate(actions):
                validate_action(act, i, errors)
    return errors


def validate_preferences(data, errors):
    prefs = data.get("preferences")
    if "preferences" not in data:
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
            if field not in pref:
                errors.append("%s.%s: required" % (p, field))
            elif not is_nonempty_str(pref[field]):
                errors.append("%s.%s: must be a non-empty string" % (p, field))
        if "value" not in pref:
            errors.append("%s.value: required" % p)
        if "value_type" not in pref:
            errors.append("%s.value_type: required" % p)
        elif pref["value_type"] not in VALUE_TYPES:
            errors.append("%s.value_type: must be 'bool', 'int', 'string', "
                          "or 'float', got '%s'" % (p, pref["value_type"]))
        for field in ("check_command", "expected_state"):
            if field in pref and not isinstance(pref[field], str):
                errors.append("%s.%s: must be a string" % (p, field))
        ok = {}
        for field in ("min_version", "max_version"):
            if field in pref:
                v = pref[field]
                if isinstance(v, str) and v in OS_VERSIONS:
                    ok[field] = v
                else:
                    errors.append("%s.%s: unknown version '%s'" % (p, field, v))
        if len(ok) == 2 and (OS_VERSIONS.index(ok["min_version"]) >
                             OS_VERSIONS.index(ok["max_version"])):
            errors.append("%s: min_version '%s' is later than max_version '%s'"
                          % (p, ok["min_version"], ok["max_version"]))
        if "enabled" in pref and not isinstance(pref["enabled"], bool):
            errors.append("%s.enabled: must be a boolean" % p)


def validate_environments(data, errors):
    if "environments" not in data:
        errors.append("environments: required")
        return
    envs = data["environments"]
    if not isinstance(envs, list) or not envs:
        errors.append("environments: must be a non-empty list")
        return
    for i, env in enumerate(envs):
        p = "environments[%d]" % i
        if not isinstance(env, dict):
            errors.append("%s: must be an object" % p)
            continue
        if "language" not in env:
            errors.append("%s.language: required" % p)
        elif not is_nonempty_str(env["language"]):
            errors.append("%s.language: must be a non-empty string" % p)
        versions = []
        if "versions" not in env:
            errors.append("%s.versions: required" % p)
        elif not isinstance(env["versions"], list) or not env["versions"]:
            errors.append("%s.versions: must be a non-empty list" % p)
        else:
            for j, v in enumerate(env["versions"]):
                if not is_nonempty_str(v):
                    errors.append("%s.versions[%d]: must be a non-empty string"
                                  % (p, j))
                else:
                    versions.append(v)
        if "manager" not in env:
            errors.append("%s.manager: required" % p)
            continue
        mgr = env["manager"]
        if not isinstance(mgr, dict):
            errors.append("%s.manager: must be an object" % p)
            continue
        if "name" not in mgr:
            errors.append("%s.manager.name: required" % p)
        elif not is_nonempty_str(mgr["name"]):
            errors.append("%s.manager.name: must be a non-empty string" % p)
        if "plugins" not in mgr:
            continue
        plugins = mgr["plugins"]
        if not isinstance(plugins, list):
            errors.append("%s.manager.plugins: must be a list" % p)
            continue
        for m, plug in enumerate(plugins):
            pp = "%s.manager.plugins[%d]" % (p, m)
            if not isinstance(plug, dict):
                errors.append("%s: must be an object" % pp)
                continue
            if "name" not in plug:
                errors.append("%s.name: required" % pp)
            elif not is_nonempty_str(plug["name"]):
                errors.append("%s.name: must be a non-empty string" % pp)
            if "virtual_environments" not in plug:
                continue
            venvs = plug["virtual_environments"]
            if not isinstance(venvs, list):
                errors.append("%s.virtual_environments: must be a list" % pp)
                continue
            for k, ve in enumerate(venvs):
                vp = "%s.virtual_environments[%d]" % (pp, k)
                if not isinstance(ve, dict):
                    errors.append("%s: must be an object" % vp)
                    continue
                if "version" not in ve:
                    errors.append("%s.version: required" % vp)
                elif not is_nonempty_str(ve["version"]):
                    errors.append("%s.version: must be a non-empty string" % vp)
                elif ve["version"] not in versions:
                    errors.append("%s.version: '%s' is not in the "
                                  "environment's versions list"
                                  % (vp, ve["version"]))
                if "name" not in ve:
                    errors.append("%s.name: required" % vp)
                elif not is_nonempty_str(ve["name"]):
                    errors.append("%s.name: must be a non-empty string" % vp)


def build_env_actions(data):
    out = []
    for env in data.get("environments") or []:
        lang = env["language"]
        mgr = env["manager"]["name"]
        plugins = env["manager"].get("plugins") or []
        for v in env["versions"]:
            out.append({"type": "install_runtime", "language": lang,
                        "version": v, "manager": mgr})
        for plug in plugins:
            out.append({"type": "install_plugin", "manager": mgr,
                        "plugin": plug["name"]})
        for plug in plugins:
            for ve in plug.get("virtual_environments") or []:
                out.append({"type": "create_virtual_env", "language": lang,
                            "manager": mgr, "plugin": plug["name"],
                            "version": ve["version"], "name": ve["name"]})
    return out


def order_modules(mods, deps, priority=None):
    """Topologically order module names; alphabetical (or priority)
    tie-break."""
    import heapq
    if priority is None:
        key = lambda n: (0, n)
    else:
        key = lambda n: (priority.get(n, len(priority)), n)
    names = set(mods)
    for name in sorted(names):
        for d in sorted(deps.get(name, ())):
            if d not in names:
                raise PlanError("missing_dependency",
                                {"module": name, "missing": d})
    indeg = {n: len(deps.get(n, ())) for n in names}
    rdeps = {n: [] for n in names}
    for n in names:
        for d in deps.get(n, ()):
            rdeps[d].append(n)
    heap = [(key(n), n) for n in names if indeg[n] == 0]
    heapq.heapify(heap)
    order = []
    while heap:
        _, n = heapq.heappop(heap)
        order.append(n)
        for m in rdeps[n]:
            indeg[m] -= 1
            if indeg[m] == 0:
                heapq.heappush(heap, (key(m), m))
    if len(order) < len(names):
        remaining = set(names) - set(order)
        raise CycleError(find_cycle(remaining, deps))
    return order


def find_cycle(nodes, deps):
    # Every remaining node has a remaining dependency; walk until repeat.
    start = min(nodes)
    path = [start]
    index = {start: 0}
    cur = start
    while True:
        nxt = min(d for d in deps[cur] if d in nodes)
        if nxt in index:
            cyc = path[index[nxt]:]
            return cyc + [nxt]
        index[nxt] = len(path)
        path.append(nxt)
        cur = nxt


def validate_manifest(data, errors):
    if "profiles" not in data:
        errors.append("profiles: required")
        return
    profiles = data["profiles"]
    if not isinstance(profiles, dict) or not profiles:
        errors.append("profiles: must be a non-empty object")
        return
    for name in profiles:
        prof = profiles[name]
        p = "profiles.%s" % name
        if not isinstance(prof, dict):
            errors.append("%s: must be an object" % p)
            continue
        if "modules" not in prof:
            errors.append("%s.modules: required" % p)
        else:
            mods = prof["modules"]
            if not isinstance(mods, list) or not mods:
                errors.append("%s.modules: must be a non-empty list" % p)
            else:
                for i, m in enumerate(mods):
                    if not isinstance(m, str) or m.strip() == "":
                        errors.append("%s.modules[%d]: must be a non-empty "
                                      "string" % (p, i))
        if "extends" in prof:
            ext = prof["extends"]
            if not isinstance(ext, str):
                errors.append("%s.extends: must be a string" % p)
            elif ext not in profiles:
                errors.append("%s.extends: unknown profile '%s'" % (p, ext))


class InheritanceCycle(Exception):
    def __init__(self, cycle):
        super().__init__("circular_inheritance")
        self.cycle = cycle


def resolve_profile(profiles, name):
    """Return ordered, deduplicated module list for profile `name`."""
    chain = []
    index = {}
    cur = name
    while cur is not None:
        if cur in index:
            raise InheritanceCycle(chain[index[cur]:] + [cur])
        index[cur] = len(chain)
        chain.append(cur)
        cur = (profiles.get(cur) or {}).get("extends")
    out = []
    seen = set()
    for pname in reversed(chain):
        for m in (profiles.get(pname) or {}).get("modules") or []:
            if m not in seen:
                seen.add(m)
                out.append(m)
    return out


def validate_dock(data, errors):
    if data.get("os") != "macos":
        errors.append("dock: 'os' is required and must be 'macos'")
    items = data.get("items")
    if (not isinstance(items, list) or not items
            or not all(isinstance(x, str) for x in items)):
        errors.append("dock.items: must be a non-empty list of strings")


def validate_action(act, i, errors):
    p = "actions[%d]" % i
    if not isinstance(act, dict):
        errors.append("%s: must be an object" % p)
        return
    atype = act.get("type")
    if "type" not in act:
        errors.append("%s.type: required" % p)
        atype = None
    elif not isinstance(atype, str):
        errors.append("%s.type: must be a string" % p)
        atype = None
    elif atype not in ACTION_TYPES:
        errors.append("%s.type: unknown type '%s'" % (p, atype))
        atype = None

    source = act.get("source")
    wildcard = False
    if "source" not in act:
        errors.append("%s.source: required" % p)
    elif not isinstance(source, str):
        errors.append("%s.source: must be a string" % p)
    elif source.strip() == "":
        errors.append("%s.source: must be a non-empty string (empty string not allowed)" % p)
    elif source == "*":
        wildcard = True
    elif source.startswith("/"):
        errors.append("%s.source: must be module-relative and not start with '/' "
                      "(absolute source paths are not allowed)" % p)

    if "destination" not in act:
        if atype in ("link", "copy"):
            errors.append("%s.destination: required" % p)
    else:
        dest = act["destination"]
        if not isinstance(dest, str):
            errors.append("%s.destination: must be a string" % p)
        elif not (dest.startswith("/") or dest.startswith("~")):
            errors.append("%s.destination: must be an absolute path or "
                          "start with '~'" % p)
        elif wildcard and not dest.endswith("/"):
            errors.append("%s.destination: must end with '/' for wildcard "
                          "source" % p)

    for flag in ("hidden", "elevated"):
        if flag in act and not isinstance(act[flag], bool):
            errors.append("%s.%s: must be a boolean" % (p, flag))


def validate_tree(root):
    entries = discover(root)
    for e in entries:
        if e["data"] is not None:
            e["errors"].extend(validate_config(e["data"]))
    # duplicate module schema check
    seen = {}
    for e in entries:
        data = e["data"]
        if data is None or e["dir_rel"] == "":
            continue
        if data.get("schema") != "module":
            continue
        name = e["dir_rel"]
        if name in seen:
            e["errors"].append("duplicate 'module' schema in '%s'" % name)
        else:
            seen[name] = e
    docks = [e for e in entries
             if e["data"] is not None and e["data"].get("schema") == "dock"]
    if len(docks) > 1:
        for e in docks:
            e["errors"].append(DOCK_MULTI_MSG)
    manifests = [e for e in entries if e["data"] is not None
                 and e["data"].get("schema") == "manifest"]
    root_manifests = [e for e in manifests if e["dir_rel"] == ""]
    for e in manifests:
        if e["dir_rel"] != "":
            e["errors"].append("manifest schema must be in the root "
                               "directory, found in '%s'" % e["dir_rel"])
    if len(root_manifests) > 1:
        for e in root_manifests:
            e["errors"].append(MANIFEST_MULTI_MSG)
    files = []
    all_valid = True
    for e in entries:
        item = {"path": e["path"], "valid": not e["errors"]}
        if e["errors"]:
            item["errors"] = list(e["errors"])
            all_valid = False
        files.append(item)
    payload = {"valid": all_valid, "files": files}
    return payload, entries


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
        path = home.rstrip("/") + rest if rest else home
    return path


def finalize_dest(dest, hidden):
    dest = os.path.normpath(dest)
    if hidden:
        head, tail = os.path.split(dest)
        if tail and not tail.startswith("."):
            dest = os.path.join(head, "." + tail)
    return dest


def build_module_actions(name, module_dir, data):
    actions = []
    osv = data.get("os") or {}
    pm = osv.get("package_manager")
    for pkg in sorted(osv.get("packages") or []):
        actions.append({"type": "install_package", "manager": pm,
                        "package": pkg})
    for app in sorted(osv.get("applications") or []):
        actions.append({"type": "install_application", "manager": pm,
                        "application": app})

    for act in data.get("actions") or []:
        atype = act["type"]
        source = act["source"]
        hidden = act.get("hidden", False)
        elevated = act.get("elevated", False)
        dest = act.get("destination")
        if source == "*":
            try:
                names = sorted(os.listdir(module_dir))
            except OSError:
                names = []
            matched = [n for n in names
                       if os.path.isfile(os.path.join(module_dir, n))
                       and not n.lower().endswith(CONFIG_EXTS)
                       and not n.startswith(".")]
            pairs = []
            for n in matched:
                src = os.path.join(module_dir, n)
                d = None
                if dest is not None:
                    fname = n
                    if hidden and not fname.startswith("."):
                        fname = "." + fname
                    d = os.path.normpath(expand_home(dest) + fname)
                pairs.append((src, d))
        else:
            src = os.path.normpath(os.path.join(module_dir, source))
            if not os.path.exists(src):
                raise PlanError(
                    "file_not_found",
                    "module '%s': missing source file '%s'" % (name, source))
            d = None
            if dest is not None:
                d = expand_home(dest)
                d = finalize_dest(d, hidden)
            pairs = [(src, d)]
        for src, d in pairs:
            out = {"type": atype, "source": src}
            if atype != "run":
                out["destination"] = d
            out["elevated"] = elevated
            actions.append(out)
    return actions


def build_pref_actions(data, os_version):
    out = []
    for pref in data.get("preferences") or []:
        if pref.get("enabled", True) is False:
            continue
        if os_version is not None:
            idx = OS_VERSIONS.index(os_version)
            lo = OS_VERSIONS.index(pref.get("min_version", OS_VERSIONS[0]))
            hi = OS_VERSIONS.index(pref.get("max_version", OS_VERSIONS[-1]))
            if not lo <= idx <= hi:
                continue
        act = {"type": "set_preference"}
        for field in ("name", "domain", "key", "value", "value_type",
                      "apply_command"):
            act[field] = pref[field]
        if "check_command" in pref:
            act["check_command"] = pref["check_command"]
            if "expected_state" in pref:
                act["expected_state"] = pref["expected_state"]
        out.append(act)
    return out


def find_conflicts(plan):
    by_dest = {}
    for mod in plan["modules"]:
        for act in mod["actions"]:
            if act["type"] in ("link", "copy") and act.get("destination"):
                by_dest.setdefault(act["destination"], []).append(
                    {"module": mod["name"], "type": act["type"],
                     "source": act["source"]})
    conflicts = []
    for dest in sorted(by_dest):
        srcs = by_dest[dest]
        if len(srcs) > 1:
            srcs.sort(key=lambda x: (x["module"], x["source"], x["type"]))
            conflicts.append({"destination": dest, "sources": srcs})
    return conflicts


class CycleError(Exception):
    def __init__(self, cycle):
        super().__init__("circular_dependency")
        self.cycle = cycle


class ConflictError(Exception):
    def __init__(self, conflicts):
        super().__init__("conflict")
        self.conflicts = conflicts


def collect_groups(entries):
    groups = {}
    for e in entries:
        schema = e["data"].get("schema")
        if e["dir_rel"] == "" or schema not in SCHEMAS or schema == "manifest":
            continue
        g = groups.setdefault(e["dir_rel"],
                              {"module": None, "prefs": [], "dock": None,
                               "envs": [], "deps": set()})
        for d in e["data"].get("depends_on") or []:
            g["deps"].add(d)
        if schema == "module":
            g["module"] = e["data"]
        elif schema == "preferences":
            g["prefs"].append(e["data"])
        elif schema == "environments":
            g["envs"].append(e["data"])
        else:
            g["dock"] = e["data"]
    return groups


def find_manifest(entries):
    for e in entries:
        if (e["dir_rel"] == "" and e["data"] is not None
                and e["data"].get("schema") == "manifest"):
            return e["data"]
    return None


def check_profile(profiles, name, known):
    mods = resolve_profile(profiles, name)
    missing = sorted(set(m for m in mods if m not in known))
    if missing:
        raise PlanError("invalid_profile",
                        {"profile": name, "missing_modules": missing})
    return mods


def list_profiles(root):
    payload, entries = validate_tree(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    manifest = find_manifest(entries)
    if manifest is None:
        return {"profiles": []}
    profiles = manifest["profiles"]
    known = set(collect_groups(entries))
    resolved = {}
    for name in sorted(profiles):
        resolved[name] = resolve_profile(profiles, name)
    for name in sorted(profiles):
        check_profile(profiles, name, known)
    return {"profiles": [{"name": n, "modules": sorted(resolved[n])}
                         for n in sorted(profiles)]}


def module_included(g, os_name):
    data = g["module"]
    if (data is not None and os_name is not None and "os" in data
            and data["os"].get("name") != os_name):
        return False
    dock = g["dock"]
    if dock is not None and os_name is not None and os_name != "macos":
        dock = None
    return not (data is None and not g["prefs"] and dock is None
                and not g["envs"])


def make_plan(root, os_name, module_names, os_version=None, profile=None):
    if os_version is not None and os_version not in OS_VERSIONS:
        raise PlanError("unknown_os_version",
                        "unknown version '%s'" % os_version)
    payload, entries = validate_tree(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    if not entries:
        raise PlanError("no_configs", "no valid rig config files discovered "
                        "in '%s'" % root)
    abs_root = os.path.abspath(root)
    groups = collect_groups(entries)

    priority = None
    if profile is not None:
        manifest = find_manifest(entries)
        if manifest is None:
            raise PlanError("no_manifest",
                            "no manifest found but --profile was specified")
        profiles = manifest["profiles"]
        if profile not in profiles:
            raise PlanError("unknown_profile",
                            "unknown profile '%s'" % profile)
        known = set(groups)
        for pname in sorted(profiles):
            resolve_profile(profiles, pname)
        for pname in sorted(profiles):
            check_profile(profiles, pname, known)
        resolved = resolve_profile(profiles, profile)
        if module_names is not None:
            resolved = [m for m in resolved if m in module_names]
        selected = [m for m in resolved if module_included(groups[m], os_name)]
        # auto-include dependencies
        seen = set(selected)
        i = 0
        while i < len(selected):
            for d in sorted(groups[selected[i]]["deps"]):
                if d not in seen and d in groups and module_included(
                        groups[d], os_name):
                    seen.add(d)
                    selected.append(d)
            i += 1
        priority = {n: idx for idx, n in enumerate(selected)}
        names = selected
    else:
        names = [n for n in sorted(groups)
                 if (module_names is None or n in module_names)
                 and module_included(groups[n], os_name)]

    plan = {"modules": []}
    for name in names:
        g = groups[name]
        data = g["module"]
        dock = g["dock"]
        if dock is not None and os_name is not None and os_name != "macos":
            dock = None
        module_dir = os.path.join(abs_root, *name.split("/"))
        actions = []
        if data is not None:
            actions.extend(build_module_actions(name, module_dir, data))
        for pdata in g["prefs"]:
            actions.extend(build_pref_actions(pdata, os_version))
        if dock is not None:
            actions.append({"type": "configure_dock",
                            "items": list(dock["items"])})
        for edata in g["envs"]:
            actions.extend(build_env_actions(edata))
        plan["modules"].append({"name": name, "actions": actions})
    by_name = {m["name"]: m for m in plan["modules"]}
    order = order_modules(list(by_name),
                          {n: groups[n]["deps"] for n in by_name}, priority)
    plan["modules"] = [by_name[n] for n in order]
    conflicts = find_conflicts(plan)
    if conflicts:
        raise ConflictError(conflicts)
    return plan


# ---------------------------------------------------------------- build

INSTALLER_NAME = "install.sh"


def q(s):
    import shlex
    return shlex.quote(str(s))


def leaf_profiles(profiles):
    extended = set()
    for prof in profiles.values():
        if isinstance(prof, dict) and isinstance(prof.get("extends"), str):
            extended.add(prof["extends"])
    return sorted(n for n in profiles if n not in extended)


def select_build_profiles(root, profile):
    """Validate input and return list of profile names (None = default)."""
    payload, entries = validate_tree(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    if not entries:
        raise PlanError("no_configs", "no valid rig config files discovered "
                        "in '%s'" % root)
    manifest = find_manifest(entries)
    if profile is not None:
        if manifest is None:
            raise PlanError("no_manifest",
                            "no manifest found but --profile was specified")
        if profile not in manifest["profiles"]:
            raise PlanError("unknown_profile",
                            "unknown profile '%s'" % profile)
        return [profile]
    if manifest is None:
        return [None]
    profiles = manifest["profiles"]
    for pname in sorted(profiles):
        resolve_profile(profiles, pname)  # detect circular inheritance
    leaves = leaf_profiles(profiles)
    known = set(collect_groups(entries))
    for pname in leaves:
        check_profile(profiles, pname, known)
    return leaves


def package_rel(abs_root, src, used):
    rel = os.path.relpath(src, abs_root).replace(os.sep, "/")
    if rel == ".." or rel.startswith("../"):
        base = "_external/" + os.path.basename(src)
        rel = base
        n = 1
        while rel in used and used[rel] != src:
            rel = "%s-%d" % (base, n)
            n += 1
    used[rel] = src
    return rel


BASH_HEADER = r'''#!/usr/bin/env bash
# Generated by rig. Standalone installer.
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

DRY_RUN=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    -h|--help) echo "usage: $0 [--dry-run]"; exit 0 ;;
    *) echo "unknown argument: $arg" >&2; exit 2 ;;
  esac
done

if [ "$(id -u)" -eq 0 ]; then SUDO=""; else SUDO="sudo"; fi

rig_say() { printf '%s\n' "$1"; }

rig_pkg() {
  # rig_pkg <manager> <kind> <name>
  case "$1" in
    brew)
      if [ "$2" = "application" ]; then brew install --cask "$3"
      else brew install "$3"; fi ;;
    apt) $SUDO apt-get install -y "$3" ;;
    yum) $SUDO yum install -y "$3" ;;
    *) "$1" install "$3" ;;
  esac
}

rig_link() {
  # rig_link <elevated> <source> <destination>
  local pre=""
  if [ "$1" = 1 ]; then pre="$SUDO"; fi
  $pre mkdir -p "$(dirname "$3")"
  $pre ln -sfn "$SCRIPT_DIR/$2" "$3"
}

rig_copy() {
  local pre=""
  if [ "$1" = 1 ]; then pre="$SUDO"; fi
  $pre mkdir -p "$(dirname "$3")"
  if [ -d "$SCRIPT_DIR/$2" ]; then
    $pre rm -rf "$3"
    $pre cp -R "$SCRIPT_DIR/$2" "$3"
  else
    $pre cp -f "$SCRIPT_DIR/$2" "$3"
  fi
}

rig_run() {
  local pre=""
  if [ "$1" = 1 ]; then pre="$SUDO"; fi
  if [ -x "$SCRIPT_DIR/$2" ]; then
    $pre "$SCRIPT_DIR/$2"
  else
    $pre bash "$SCRIPT_DIR/$2"
  fi
}

rig_pref() {
  # rig_pref <apply_command> [<check_command> <expected_state>]
  if [ "$#" -ge 3 ]; then
    local current
    current="$(bash -c "$2" 2>/dev/null || true)"
    if [ "$current" = "$3" ]; then return 0; fi
  fi
  bash -c "$1"
}

rig_dock() {
  defaults write com.apple.dock persistent-apps -array
  local item path
  for item in "$@"; do
    case "$item" in
      /*) path="$item" ;;
      *.app) path="/Applications/$item" ;;
      *) path="/Applications/$item.app" ;;
    esac
    defaults write com.apple.dock persistent-apps -array-add \
      "<dict><key>tile-data</key><dict><key>file-data</key><dict><key>_CFURLString</key><string>$path</string><key>_CFURLStringType</key><integer>0</integer></dict></dict></dict>"
  done
  killall Dock 2>/dev/null || true
}

rig_load_nvm() {
  export NVM_DIR="${NVM_DIR:-$HOME/.nvm}"
  # shellcheck disable=SC1091
  [ -s "$NVM_DIR/nvm.sh" ] && . "$NVM_DIR/nvm.sh"
}

rig_runtime() {
  # rig_runtime <manager> <language> <version>
  case "$1" in
    pyenv) pyenv install -s "$3" ;;
    rbenv) rbenv install -s "$3" ;;
    nodenv) nodenv install -s "$3" ;;
    goenv) goenv install -s "$3" ;;
    asdf) asdf plugin add "$2" >/dev/null 2>&1 || true
          asdf install "$2" "$3" ;;
    mise) mise install "$2@$3" ;;
    nvm) rig_load_nvm; nvm install "$3" ;;
    rustup) rustup toolchain install "$3" ;;
    sdkman|sdk) sdk install "$2" "$3" ;;
    *) "$1" plugin add "$2" >/dev/null 2>&1 || true
       "$1" install "$2" "$3" ;;
  esac
}

rig_plugin() {
  # rig_plugin <manager> <plugin>
  local root
  case "$1" in
    pyenv)
      root="${PYENV_ROOT:-}"
      [ -n "$root" ] || root="$(pyenv root 2>/dev/null || true)"
      [ -n "$root" ] || root="$HOME/.pyenv"
      if [ ! -d "$root/plugins/$2" ]; then
        mkdir -p "$root/plugins"
        git clone "https://github.com/pyenv/$2.git" "$root/plugins/$2"
      fi ;;
    rbenv)
      root="${RBENV_ROOT:-}"
      [ -n "$root" ] || root="$(rbenv root 2>/dev/null || true)"
      [ -n "$root" ] || root="$HOME/.rbenv"
      if [ ! -d "$root/plugins/$2" ]; then
        mkdir -p "$root/plugins"
        git clone "https://github.com/rbenv/$2.git" "$root/plugins/$2"
      fi ;;
    *) "$1" plugin add "$2" ;;
  esac
}

rig_venv() {
  # rig_venv <manager> <plugin> <language> <version> <name>
  case "$1" in
    pyenv)
      if ! pyenv versions --bare 2>/dev/null | grep -qx "$5"; then
        pyenv virtualenv "$4" "$5"
      fi ;;
    *)
      if [ "$2" != "$1" ] && command -v "$2" >/dev/null 2>&1; then
        "$2" create "$4" "$5"
      else
        "$1" "$2" create "$4" "$5"
      fi ;;
  esac
}

'''


def installer_lines(plan, abs_root, used):
    """Return (bash body lines, list of (rel, abs src))."""
    body = []
    files = []

    def step(line, cmd):
        body.append("rig_say %s" % q("[rig] " + line))
        body.append('if [ "$DRY_RUN" != 1 ]; then %s; fi' % cmd)

    for mod in plan["modules"]:
        for act in mod["actions"]:
            t = act["type"]
            if t in ("install_package", "install_application"):
                kind = "package" if t == "install_package" else "application"
                name = act[kind]
                step("%s %s %s" % (t, act["manager"], name),
                     "rig_pkg %s %s %s" % (q(act["manager"]), kind, q(name)))
            elif t in ("link", "copy", "run"):
                rel = package_rel(abs_root, act["source"], used)
                files.append((rel, act["source"]))
                el = "1" if act.get("elevated") else "0"
                if t == "run":
                    step("run %s" % rel, "rig_run %s %s" % (el, q(rel)))
                else:
                    dest = act["destination"]
                    step("%s %s %s" % (t, rel, dest),
                         "rig_%s %s %s %s" % (t, el, q(rel), q(dest)))
            elif t == "set_preference":
                cmd = "rig_pref %s" % q(act["apply_command"])
                if "check_command" in act and "expected_state" in act:
                    cmd += " %s %s" % (q(act["check_command"]),
                                       q(act["expected_state"]))
                step("set_preference %s" % act["name"], cmd)
            elif t == "configure_dock":
                items = act["items"]
                step("configure_dock %d items" % len(items),
                     "rig_dock " + " ".join(q(i) for i in items))
            elif t == "install_runtime":
                step("install_runtime %s %s %s" % (act["manager"],
                                                   act["language"],
                                                   act["version"]),
                     "rig_runtime %s %s %s" % (q(act["manager"]),
                                               q(act["language"]),
                                               q(act["version"])))
            elif t == "install_plugin":
                step("install_plugin %s %s" % (act["manager"], act["plugin"]),
                     "rig_plugin %s %s" % (q(act["manager"]),
                                           q(act["plugin"])))
            elif t == "create_virtual_env":
                step("create_virtual_env %s %s %s" % (act["manager"],
                                                      act["plugin"],
                                                      act["name"]),
                     "rig_venv %s %s %s %s %s" % (
                         q(act["manager"]), q(act["plugin"]),
                         q(act["language"]), q(act["version"]),
                         q(act["name"])))
    return body, files


def remove_path(path):
    import shutil
    if os.path.islink(path) or os.path.isfile(path):
        os.remove(path)
    elif os.path.isdir(path):
        shutil.rmtree(path)


def write_package(plan, abs_root, pkg_dir):
    import shutil
    used = {}
    body, files = installer_lines(plan, abs_root, used)
    remove_path(pkg_dir)
    os.makedirs(pkg_dir)
    for rel, src in files:
        dst = os.path.join(pkg_dir, *rel.split("/"))
        if os.path.lexists(dst):
            continue
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.isdir(src):
            shutil.copytree(src, dst, symlinks=True)
        else:
            shutil.copy2(src, dst)
    script = os.path.join(pkg_dir, INSTALLER_NAME)
    with open(script, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(BASH_HEADER)
        fh.write("\n".join(body))
        fh.write("\n\nexit 0\n")
    os.chmod(script, 0o755)


def write_archive(pkg_dir, archive):
    import tarfile
    remove_path(archive)
    with tarfile.open(archive, "w:gz") as tar:
        for name in sorted(os.listdir(pkg_dir)):
            tar.add(os.path.join(pkg_dir, name), arcname=name)


def build(root, os_name, os_version, profile, output, release):
    if os_name is None:
        raise PlanError("missing_flag", "--os is required for build")
    if os_name not in OS_NAMES:
        raise PlanError("invalid_os",
                        "unsupported os '%s' (must be one of: macos, linux)"
                        % os_name)
    if os_version is not None and os_version not in OS_VERSIONS:
        raise PlanError("unknown_os_version",
                        "unknown version '%s'" % os_version)
    names = select_build_profiles(root, profile)
    plans = []
    for pname in names:
        plans.append((pname or "default",
                      make_plan(root, os_name, None, os_version, pname)))
    plans.sort(key=lambda x: x[0])
    if output is None:
        output = "build"
    abs_root = os.path.abspath(root)
    os.makedirs(output, exist_ok=True)
    packages = []
    for pname, plan in plans:
        dirname = "%s-%s-package" % (pname, os_name)
        pkg_dir = os.path.normpath(os.path.join(output, dirname))
        write_package(plan, abs_root, pkg_dir)
        entry = {"profile": pname, "os": os_name, "directory": pkg_dir,
                 "modules": [m["name"] for m in plan["modules"]]}
        if release:
            archive = pkg_dir + ".tar.gz"
            write_archive(pkg_dir, archive)
            entry["archive"] = archive
        packages.append(entry)
    return {"packages": packages}


# ---------------------------------------------------------------- CLI

def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig")
    sub = parser.add_subparsers(dest="command")
    sub.required = True
    pv = sub.add_parser("validate")
    pv.add_argument("dir")
    pp = sub.add_parser("plan")
    pp.add_argument("dir")
    pp.add_argument("--os", dest="os_name", default=None)
    pp.add_argument("--module", dest="modules", nargs="+", action="append",
                    default=None)
    pp.add_argument("--os-version", dest="os_version", default=None)
    pp.add_argument("--profile", dest="profile", default=None)
    pl = sub.add_parser("list-profiles")
    pl.add_argument("dir")
    pb = sub.add_parser("build")
    pb.add_argument("dir")
    pb.add_argument("--os", dest="os_name", default=None)
    pb.add_argument("--os-version", dest="os_version", default=None)
    pb.add_argument("--profile", dest="profile", default=None)
    pb.add_argument("--output", dest="output", default=None)
    pb.add_argument("--release", action="store_true")
    args = parser.parse_args(argv)

    if args.command == "validate":
        payload, _ = validate_tree(args.dir)
        print(json.dumps(payload))
        return 0 if payload["valid"] else 1

    module_names = None
    if args.command == "plan" and args.modules is not None:
        module_names = set(n for group in args.modules for n in group)
    try:
        if args.command == "list-profiles":
            plan = list_profiles(args.dir)
        elif args.command == "build":
            plan = build(args.dir, args.os_name, args.os_version,
                         args.profile, args.output, args.release)
        else:
            plan = make_plan(args.dir, args.os_name, module_names,
                             args.os_version, args.profile)
    except ConflictError as exc:
        sys.stderr.write(json.dumps({"error": "conflict",
                                     "conflicts": exc.conflicts}) + "\n")
        return 1
    except InheritanceCycle as exc:
        sys.stderr.write(json.dumps({"error": "circular_inheritance",
                                     "cycle": exc.cycle}) + "\n")
        return 1
    except CycleError as exc:
        sys.stderr.write(json.dumps({"error": "circular_dependency",
                                     "cycle": exc.cycle}) + "\n")
        return 1
    except PlanError as exc:
        if exc.kind in ("missing_dependency", "invalid_profile"):
            sys.stderr.write(json.dumps(dict({"error": exc.kind},
                                             **exc.details)) + "\n")
            return 1
        sys.stderr.write(json.dumps({"error": exc.kind,
                                     "details": exc.details}) + "\n")
        return 1
    print(json.dumps(plan))
    return 0


if __name__ == "__main__":
    sys.exit(main())
