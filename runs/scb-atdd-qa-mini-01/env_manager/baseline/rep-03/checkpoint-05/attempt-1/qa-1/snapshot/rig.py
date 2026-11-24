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
MODULE_SCHEMAS = ("module", "preferences", "dock", "environments")
VALUE_TYPES = ("bool", "int", "string", "float")
OS_VERSIONS = ("yosemite", "el_capitan", "sierra", "high_sierra", "mojave",
               "catalina", "big_sur", "monterey", "ventura", "sonoma")


# ---------------------------------------------------------------- discovery

def _parse_file(full_path):
    with open(full_path, "r", encoding="utf-8") as fh:
        text = fh.read()
    if full_path.lower().endswith(".json"):
        return json.loads(text)
    return yaml.safe_load(text)


def discover(root):
    """Return a list of config records sorted by relative path.

    Each record: {"path", "full", "dir", "data", "parse_error"}.
    """
    records = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(filenames):
            if not name.lower().endswith(CONFIG_EXTS):
                continue
            full = os.path.join(dirpath, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            rel_dir = os.path.dirname(rel)
            rec = {"path": rel, "full": full, "dir": rel_dir,
                   "data": None, "parse_error": None}
            try:
                data = _parse_file(full)
            except Exception as exc:  # noqa: BLE001
                msg = str(exc).strip().replace("\n", " ") or exc.__class__.__name__
                rec["parse_error"] = "parse error: %s" % msg
                records.append(rec)
                continue
            if isinstance(data, dict) and "version" in data:
                rec["data"] = data
                records.append(rec)
    records.sort(key=lambda r: r["path"])
    return records


# --------------------------------------------------------------- validation

def _is_nonempty_str(v):
    return isinstance(v, str) and v != ""


def _check_str_list(value, field, errors):
    if not isinstance(value, list):
        errors.append("%s: must be a list" % field)
        return
    for i, item in enumerate(value):
        if not isinstance(item, str):
            errors.append("%s[%d]: must be a string" % (field, i))
        elif item.strip() == "":
            errors.append("%s[%d]: must be a non-empty string" % (field, i))


def _validate_preferences(data, errors):
    if "preferences" not in data:
        errors.append("preferences: required")
        return
    prefs = data["preferences"]
    if not isinstance(prefs, list):
        errors.append("preferences: must be a list")
        return
    for i, pref in enumerate(prefs):
        p = "preferences[%d]" % i
        if not isinstance(pref, dict):
            errors.append("%s: must be an object" % p)
            continue
        for key in ("name", "domain", "key", "apply_command"):
            if key not in pref:
                errors.append("%s.%s: required" % (p, key))
            elif not isinstance(pref[key], str):
                errors.append("%s.%s: must be a string" % (p, key))
            elif pref[key] == "":
                errors.append("%s.%s: must be a non-empty string" % (p, key))
        if "value" not in pref:
            errors.append("%s.value: required" % p)
        if "value_type" not in pref:
            errors.append("%s.value_type: required" % p)
        elif pref["value_type"] not in VALUE_TYPES:
            errors.append(
                "%s.value_type: must be 'bool', 'int', 'string', or 'float', "
                "got '%s'" % (p, pref["value_type"]))
        for key in ("check_command", "expected_state"):
            if key in pref and not isinstance(pref[key], str):
                errors.append("%s.%s: must be a string" % (p, key))
        versions_ok = True
        for key in ("min_version", "max_version"):
            if key in pref and pref[key] not in OS_VERSIONS:
                errors.append("%s.%s: unknown version '%s'" % (p, key, pref[key]))
                versions_ok = False
        if versions_ok and "min_version" in pref and "max_version" in pref:
            if OS_VERSIONS.index(pref["min_version"]) > OS_VERSIONS.index(pref["max_version"]):
                errors.append("%s: min_version '%s' is later than max_version '%s'"
                              % (p, pref["min_version"], pref["max_version"]))
        if "enabled" in pref and not isinstance(pref["enabled"], bool):
            errors.append("%s.enabled: must be a boolean" % p)


def _validate_dock(data, errors):
    if data.get("os") != "macos":
        errors.append("dock: 'os' is required and must be 'macos'")
    items = data.get("items")
    if (not isinstance(items, list) or not items
            or not all(isinstance(x, str) for x in items)):
        errors.append("dock.items: must be a non-empty list of strings")


def _nonempty_str_err(obj, key, p, errors):
    if key not in obj:
        errors.append("%s.%s: required" % (p, key))
        return False
    if not isinstance(obj[key], str):
        errors.append("%s.%s: must be a string" % (p, key))
        return False
    if obj[key].strip() == "":
        errors.append("%s.%s: must be a non-empty string" % (p, key))
        return False
    return True


def _validate_environments(data, errors):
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
        _nonempty_str_err(env, "language", p, errors)
        versions = []
        if "versions" not in env:
            errors.append("%s.versions: required" % p)
        elif not isinstance(env["versions"], list) or not env["versions"]:
            errors.append("%s.versions: must be a non-empty list" % p)
        else:
            for j, v in enumerate(env["versions"]):
                if not isinstance(v, str):
                    errors.append("%s.versions[%d]: must be a string" % (p, j))
                elif v.strip() == "":
                    errors.append("%s.versions[%d]: must be a non-empty string" % (p, j))
                else:
                    versions.append(v)
        if "manager" not in env:
            errors.append("%s.manager: required" % p)
            continue
        mgr = env["manager"]
        mp = p + ".manager"
        if not isinstance(mgr, dict):
            errors.append("%s: must be an object" % mp)
            continue
        _nonempty_str_err(mgr, "name", mp, errors)
        if "plugins" not in mgr:
            continue
        plugins = mgr["plugins"]
        if not isinstance(plugins, list):
            errors.append("%s.plugins: must be a list" % mp)
            continue
        for m, plug in enumerate(plugins):
            pp = "%s.plugins[%d]" % (mp, m)
            if not isinstance(plug, dict):
                errors.append("%s: must be an object" % pp)
                continue
            _nonempty_str_err(plug, "name", pp, errors)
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
                elif not isinstance(ve["version"], str):
                    errors.append("%s.version: must be a string" % vp)
                elif ve["version"] not in versions:
                    errors.append(
                        "%s.version: '%s' is not in the environment's versions list"
                        % (vp, ve["version"]))
                _nonempty_str_err(ve, "name", vp, errors)


def _validate_depends_on(data, errors):
    if "depends_on" not in data:
        return
    deps = data["depends_on"]
    if not isinstance(deps, list):
        errors.append("depends_on: must be a list")
        return
    for i, dep in enumerate(deps):
        if not isinstance(dep, str):
            errors.append("depends_on[%d]: must be a string" % i)
        elif dep.strip() == "":
            errors.append("depends_on[%d]: must be a non-empty string" % i)


def _validate_manifest(data, errors):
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
        elif not isinstance(prof["modules"], list) or not prof["modules"]:
            errors.append("%s.modules: must be a non-empty list" % p)
        else:
            for i, m in enumerate(prof["modules"]):
                if not isinstance(m, str) or m.strip() == "":
                    errors.append("%s.modules[%d]: must be a non-empty string" % (p, i))
        if "extends" in prof:
            ext = prof["extends"]
            if not isinstance(ext, str):
                errors.append("%s.extends: must be a string" % p)
            elif ext not in profiles:
                errors.append("%s.extends: unknown profile '%s'" % (p, ext))


def validate_config(data):
    errors = _validate_config(data)
    if isinstance(data.get("schema"), str) and data["schema"] in MODULE_SCHEMAS:
        _validate_depends_on(data, errors)
    return errors


def _validate_config(data):
    errors = []

    # 2. version
    version = data.get("version")
    if not isinstance(version, str):
        errors.append("version: must be a string")
    elif version != "1":
        errors.append("unsupported version '%s'" % version)

    # 3. schema
    if "schema" not in data:
        errors.append("schema: required")
        return errors
    schema = data["schema"]
    if not isinstance(schema, str):
        errors.append("schema: must be a string")
        return errors
    if schema not in SCHEMAS:
        errors.append("schema: unrecognized schema '%s'" % schema)
        return errors
    if schema == "preferences":
        _validate_preferences(data, errors)
        return errors
    if schema == "dock":
        _validate_dock(data, errors)
        return errors
    if schema == "environments":
        _validate_environments(data, errors)
        return errors
    if schema == "manifest":
        _validate_manifest(data, errors)
        return errors

    # 4-8. os
    if "os" in data:
        osd = data["os"]
        if not isinstance(osd, dict):
            errors.append("os: must be an object")
        else:
            if "name" not in osd:
                errors.append("os.name: required")
            elif not isinstance(osd["name"], str):
                errors.append("os.name: must be a string")
            elif osd["name"] not in OS_NAMES:
                errors.append(
                    "os.name: unsupported os name '%s' (invalid value; must be "
                    "one of 'macos' or 'linux')" % osd["name"])

            needs_pm = "packages" in osd or "applications" in osd
            if "package_manager" in osd:
                pm = osd["package_manager"]
                if not isinstance(pm, str):
                    errors.append("os.package_manager: must be a string")
                elif pm not in PACKAGE_MANAGERS:
                    errors.append(
                        "os.package_manager: unsupported package_manager '%s' (invalid "
                        "value; must be one of 'brew', 'apt', or 'yum')" % pm)
            elif needs_pm:
                errors.append(
                    "os.package_manager: required when packages or applications are present")

            if "packages" in osd:
                _check_str_list(osd["packages"], "os.packages", errors)
            if "applications" in osd:
                _check_str_list(osd["applications"], "os.applications", errors)

    # 9-13. actions
    if "actions" in data:
        actions = data["actions"]
        if not isinstance(actions, list):
            errors.append("actions: must be a list")
        else:
            objs = []
            for i, act in enumerate(actions):
                if not isinstance(act, dict):
                    errors.append("actions[%d]: must be an object" % i)
                else:
                    objs.append((i, act))

            # 10. type
            for i, act in objs:
                p = "actions[%d].type" % i
                if "type" not in act:
                    errors.append("%s: required" % p)
                elif not isinstance(act["type"], str):
                    errors.append("%s: must be a string" % p)
                elif act["type"] not in ACTION_TYPES:
                    errors.append("%s: unknown action type '%s'" % (p, act["type"]))

            # 11. source
            for i, act in objs:
                p = "actions[%d].source" % i
                if "source" not in act:
                    errors.append("%s: required" % p)
                elif not isinstance(act["source"], str):
                    errors.append("%s: must be a string" % p)
                elif act["source"] == "":
                    errors.append("%s: must be a non-empty string" % p)
                elif act["source"] != "*" and act["source"].startswith("/"):
                    errors.append(
                        "%s: must be module-relative and not start with '/' "
                        "(absolute path '%s' not allowed; must be relative "
                        "to the module directory)" % (p, act["source"]))

            # 12. destination
            for i, act in objs:
                p = "actions[%d].destination" % i
                atype = act.get("type")
                required = atype in ("link", "copy")
                if "destination" not in act:
                    if required:
                        errors.append("%s: required" % p)
                    continue
                dest = act["destination"]
                if not isinstance(dest, str):
                    errors.append("%s: must be a string" % p)
                    continue
                if not (dest.startswith("/") or dest.startswith("~")):
                    errors.append("%s: must be an absolute path or start with '~'" % p)
                    continue
                if act.get("source") == "*" and required and not dest.endswith("/"):
                    errors.append(
                        "%s: must end with '/' for wildcard source" % p)

            # 13. modifiers
            for i, act in objs:
                for key in ("hidden", "elevated"):
                    if key in act and not isinstance(act[key], bool):
                        errors.append("actions[%d].%s: must be a boolean" % (i, key))
    return errors


def run_validation(records):
    """Validate all records; return (payload, valid)."""
    per_file = {}
    for rec in records:
        if rec["parse_error"] is not None:
            per_file[rec["path"]] = [rec["parse_error"]]
        else:
            per_file[rec["path"]] = validate_config(rec["data"])

    # 14. duplicate module schema
    by_dir = {}
    for rec in records:
        data = rec["data"]
        if data is not None and data.get("schema") == "module" and rec["dir"] != "":
            by_dir.setdefault(rec["dir"], []).append(rec)
    for mod_dir, recs in by_dir.items():
        if len(recs) > 1:
            for rec in recs:
                per_file[rec["path"]].append(
                    "duplicate 'module' schema in '%s'" % mod_dir)

    docks = [rec for rec in records
             if rec["data"] is not None and rec["data"].get("schema") == "dock"]
    if len(docks) > 1:
        for rec in docks:
            per_file[rec["path"]].append(
                "multiple 'dock' schemas found \u2014 only one is allowed")

    manifests = [rec for rec in records
                 if rec["data"] is not None and rec["data"].get("schema") == "manifest"]
    root_manifests = []
    for rec in manifests:
        if rec["dir"] != "":
            per_file[rec["path"]].append(
                "manifest schema must be in the root directory, found in '%s'"
                % rec["dir"])
        else:
            root_manifests.append(rec)
    if len(root_manifests) > 1:
        for rec in root_manifests:
            per_file[rec["path"]].append(
                "multiple 'manifest' schemas found \u2014 only one is allowed")

    files = []
    all_valid = True
    for rec in records:
        errs = per_file[rec["path"]]
        entry = {"path": rec["path"], "valid": not errs}
        if errs:
            entry["errors"] = errs
            all_valid = False
        files.append(entry)
    return {"valid": all_valid, "files": files}, all_valid


# ----------------------------------------------------------------- planning

def _resolve_dest(dest):
    if dest.startswith("~"):
        home = os.environ.get("HOME") or os.path.expanduser("~")
        dest = home + dest[1:]
    return dest


def _apply_hidden(dest, hidden):
    if not hidden:
        return dest
    head, tail = os.path.split(dest)
    if tail and not tail.startswith("."):
        tail = "." + tail
    return os.path.join(head, tail)


def _wildcard_files(mod_abs):
    out = []
    try:
        names = os.listdir(mod_abs)
    except OSError:
        return out
    for name in sorted(names):
        if name.startswith("."):
            continue
        if name.lower().endswith(CONFIG_EXTS):
            continue
        if os.path.isdir(os.path.join(mod_abs, name)):
            continue
        out.append(name)
    return out


class PlanError(Exception):
    def __init__(self, kind, details):
        Exception.__init__(self, details)
        self.kind = kind
        self.details = details


def plan_module(name, mod_abs, data):
    actions = []
    osd = data.get("os") or {}
    pm = osd.get("package_manager")
    for pkg in sorted(osd.get("packages") or []):
        actions.append({"type": "install_package", "manager": pm, "package": pkg})
    for app in sorted(osd.get("applications") or []):
        actions.append({"type": "install_application", "manager": pm,
                        "application": app})

    for act in data.get("actions") or []:
        atype = act["type"]
        source = act["source"]
        hidden = bool(act.get("hidden", False))
        elevated = bool(act.get("elevated", False))
        dest = act.get("destination")

        if source == "*":
            items = []
            for fname in _wildcard_files(mod_abs):
                d = None
                if atype != "run":
                    d = _resolve_dest(dest) + fname
                items.append((os.path.join(mod_abs, fname), d))
        else:
            src_abs = os.path.normpath(os.path.join(mod_abs, source))
            if not os.path.exists(src_abs):
                raise PlanError(
                    "file_not_found",
                    "module '%s': missing source file '%s'" % (name, source))
            d = None
            if atype != "run":
                d = _resolve_dest(dest)
            items = [(src_abs, d)]

        for src_abs, d in items:
            entry = {"type": atype, "source": src_abs}
            if atype != "run":
                d = _apply_hidden(os.path.normpath(d), hidden)
                entry["destination"] = d
            entry["elevated"] = elevated
            actions.append(entry)
    return actions


def _version_ok(pref, os_version):
    if os_version is None:
        return True
    idx = OS_VERSIONS.index(os_version)
    lo = OS_VERSIONS.index(pref["min_version"]) if "min_version" in pref else 0
    hi = (OS_VERSIONS.index(pref["max_version"]) if "max_version" in pref
          else len(OS_VERSIONS) - 1)
    return lo <= idx <= hi


def plan_preferences(prefs, os_version):
    out = []
    for pref in prefs:
        if pref.get("enabled", True) is False:
            continue
        if not _version_ok(pref, os_version):
            continue
        entry = {"type": "set_preference"}
        for key in ("name", "domain", "key", "value", "value_type", "apply_command"):
            entry[key] = pref[key]
        if "check_command" in pref:
            entry["check_command"] = pref["check_command"]
            if "expected_state" in pref:
                entry["expected_state"] = pref["expected_state"]
        out.append(entry)
    return out


def plan_environments(envs):
    out = []
    for env in envs:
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


class DepError(Exception):
    def __init__(self, payload):
        Exception.__init__(self, payload)
        self.payload = payload


def _find_cycle(nodes, deps):
    """Find a closed cycle among nodes that could not be ordered."""
    nodes = set(nodes)

    def succ(n):
        return iter(sorted(d for d in deps[n] if d in nodes))

    state = {}
    for start in sorted(nodes):
        if start in state:
            continue
        state[start] = 1
        path = [start]
        stack = [(start, succ(start))]
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                stack.pop()
                path.pop()
                state[node] = 2
                continue
            st = state.get(nxt)
            if st == 1:
                return path[path.index(nxt):] + [nxt]
            if st is None:
                state[nxt] = 1
                path.append(nxt)
                stack.append((nxt, succ(nxt)))
    return None


def order_modules(mods, priority=None):
    import heapq
    names = set(m["name"] for m in mods)
    deps = dict((m["name"], set(m["depends_on"])) for m in mods)
    for m in sorted(mods, key=lambda x: x["name"]):
        for dep in sorted(deps[m["name"]]):
            if dep not in names:
                raise DepError({"error": "missing_dependency",
                                "module": m["name"], "missing": dep})
    indeg = dict((n, len(deps[n])) for n in names)
    rdeps = dict((n, []) for n in names)
    for n in names:
        for d in deps[n]:
            rdeps[d].append(n)
    def key(n):
        if priority is None:
            return (0, n)
        return (priority.get(n, len(priority)), n)
    heap = [(key(n), n) for n in names if indeg[n] == 0]
    heapq.heapify(heap)
    order = []
    while heap:
        _, n = heapq.heappop(heap)
        order.append(n)
        for r in rdeps[n]:
            indeg[r] -= 1
            if indeg[r] == 0:
                heapq.heappush(heap, (key(r), r))
    if len(order) != len(names):
        done = set(order)
        cycle = _find_cycle([n for n in names if n not in done], deps)
        raise DepError({"error": "circular_dependency", "cycle": cycle})
    by_name = dict((m["name"], m) for m in mods)
    return [by_name[n] for n in order]


def collect_dirs(records):
    dirs = {}
    for rec in records:
        data = rec["data"]
        if data is None or rec["dir"] == "":
            continue
        schema = data.get("schema")
        if schema not in MODULE_SCHEMAS:
            continue
        d = dirs.setdefault(rec["dir"], {"module": None, "prefs": [], "dock": None,
                                         "envs": [], "deps": []})
        for dep in data.get("depends_on") or []:
            if dep not in d["deps"]:
                d["deps"].append(dep)
        if schema == "module":
            d["module"] = data
        elif schema == "preferences":
            d["prefs"].extend(data.get("preferences") or [])
            d["has_prefs"] = True
        elif schema == "environments":
            d["envs"].extend(data.get("environments") or [])
            d["has_envs"] = True
        else:
            d["dock"] = data
    return dirs


def build_plan(root, records, os_filter, module_filter, os_version=None,
               profile_modules=None):
    root_abs = os.path.abspath(root)
    dirs = collect_dirs(records)

    priority = None
    if profile_modules is not None:
        # auto-include dependencies of the (filtered) profile module set
        selected = list(profile_modules)
        seen = set(selected)
        i = 0
        while i < len(selected):
            d = dirs.get(selected[i])
            i += 1
            if d is None:
                continue
            for dep in d["deps"]:
                if dep not in seen:
                    seen.add(dep)
                    selected.append(dep)
        priority = dict((n, idx) for idx, n in enumerate(selected))
        module_filter = seen

    out = []
    for name in sorted(dirs):
        d = dirs[name]
        if module_filter is not None and name not in module_filter:
            continue
        data = d["module"]
        include = False
        actions = []
        if data is not None:
            osd = data.get("os")
            if (os_filter is not None and isinstance(osd, dict)
                    and osd.get("name") != os_filter):
                continue
            include = True
            mod_abs = os.path.join(root_abs, *name.split("/"))
            actions.extend(plan_module(name, mod_abs, data))
        if d.get("has_prefs"):
            include = True
            actions.extend(plan_preferences(d["prefs"], os_version))
        dock = d["dock"]
        if dock is not None and (os_filter is None or os_filter == dock.get("os")):
            include = True
            actions.append({"type": "configure_dock", "items": list(dock["items"])})
        if d.get("has_envs"):
            include = True
            actions.extend(plan_environments(d["envs"]))
        if include:
            out.append({"name": name, "actions": actions, "depends_on": d["deps"]})
    ordered = order_modules(out, priority)
    return {"modules": [{"name": m["name"], "actions": m["actions"]}
                        for m in ordered]}


def find_conflicts(plan):
    by_dest = {}
    for mod in plan["modules"]:
        for act in mod["actions"]:
            if act["type"] in ("link", "copy"):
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


# ----------------------------------------------------------------- profiles

class ProfileError(Exception):
    def __init__(self, payload):
        Exception.__init__(self, payload)
        self.payload = payload


def find_manifest(records):
    for rec in records:
        if (rec["data"] is not None and rec["dir"] == ""
                and rec["data"].get("schema") == "manifest"):
            return rec["data"]
    return None


def _check_cycles(profiles):
    for start in sorted(profiles):
        path = []
        cur = start
        while cur is not None:
            if cur in path:
                return path[path.index(cur):] + [cur]
            path.append(cur)
            cur = (profiles.get(cur) or {}).get("extends")
            if cur is not None and cur not in profiles:
                break
    return None


def _resolve_one(profiles, name):
    chain = []
    cur = name
    while cur is not None and cur in profiles:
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


def resolve_profiles(manifest, known_modules):
    """Resolve all profiles; raise ProfileError on cycles / missing modules."""
    profiles = manifest.get("profiles") or {}
    cycle = _check_cycles(profiles)
    if cycle is not None:
        raise ProfileError({"error": "circular_inheritance", "cycle": cycle})
    resolved = dict((n, _resolve_one(profiles, n)) for n in profiles)
    for name in sorted(resolved):
        missing = sorted(set(m for m in resolved[name] if m not in known_modules))
        if missing:
            raise ProfileError({"error": "invalid_profile", "profile": name,
                                "missing_modules": missing})
    return resolved


# ---------------------------------------------------------------------- CLI

def _fail(kind, details):
    sys.stderr.write(json.dumps({"error": kind, "details": details}) + "\n")
    return 1


def cmd_validate(args):
    records = discover(args.dir)
    payload, ok = run_validation(records)
    sys.stdout.write(json.dumps(payload) + "\n")
    return 0 if ok else 1


def cmd_plan(args):
    if args.os_version is not None and args.os_version not in OS_VERSIONS:
        return _fail("unknown_os_version", "unknown version '%s'" % args.os_version)
    records = discover(args.dir)
    payload, ok = run_validation(records)
    if not ok:
        return _fail("validation_failed", payload)
    if not records:
        return _fail("no_configs", "no rig config files discovered in '%s'" % args.dir)
    module_filter = set(args.module) if args.module else None
    profile_modules = None
    if args.profile is not None:
        manifest = find_manifest(records)
        if manifest is None:
            return _fail("no_manifest",
                         "no manifest found but --profile was specified")
        if args.profile not in (manifest.get("profiles") or {}):
            return _fail("unknown_profile", "unknown profile '%s'" % args.profile)
        try:
            resolved = resolve_profiles(manifest, set(collect_dirs(records)))
        except ProfileError as exc:
            sys.stderr.write(json.dumps(exc.payload) + "\n")
            return 1
        profile_modules = resolved[args.profile]
        if module_filter is not None:
            profile_modules = [m for m in profile_modules if m in module_filter]
    try:
        plan = build_plan(args.dir, records, args.os, module_filter,
                          args.os_version, profile_modules)
    except PlanError as exc:
        return _fail(exc.kind, exc.details)
    except DepError as exc:
        sys.stderr.write(json.dumps(exc.payload) + "\n")
        return 1
    conflicts = find_conflicts(plan)
    if conflicts:
        sys.stderr.write(json.dumps({"error": "conflict",
                                     "conflicts": conflicts}) + "\n")
        return 1
    sys.stdout.write(json.dumps(plan) + "\n")
    return 0


def cmd_list_profiles(args):
    records = discover(args.dir)
    payload, ok = run_validation(records)
    if not ok:
        return _fail("validation_failed", payload)
    manifest = find_manifest(records)
    if manifest is None:
        sys.stdout.write(json.dumps({"profiles": []}) + "\n")
        return 0
    try:
        resolved = resolve_profiles(manifest, set(collect_dirs(records)))
    except ProfileError as exc:
        sys.stderr.write(json.dumps(exc.payload) + "\n")
        return 1
    out = [{"name": n, "modules": sorted(resolved[n])} for n in sorted(resolved)]
    sys.stdout.write(json.dumps({"profiles": out}) + "\n")
    return 0


# -------------------------------------------------------------------- build

INSTALLER_NAME = "install.sh"


def _q(s):
    import shlex
    return shlex.quote(str(s))


def _leaf_profiles(profiles):
    extended = set()
    for prof in profiles.values():
        if isinstance(prof, dict) and isinstance(prof.get("extends"), str):
            extended.add(prof["extends"])
    return sorted(n for n in profiles if n not in extended)


def _package_rel_source(root_abs, mod_name, src_abs):
    rel = os.path.relpath(src_abs, root_abs).replace(os.sep, "/")
    if rel == ".." or rel.startswith("../") or os.path.isabs(rel):
        rel = mod_name + "/" + os.path.basename(src_abs)
    return rel


def _dry_line(act, srcmap):
    t = act["type"]
    if t == "install_package":
        return "[rig] install_package %s %s" % (act["manager"], act["package"])
    if t == "install_application":
        return "[rig] install_application %s %s" % (act["manager"], act["application"])
    if t in ("link", "copy"):
        return "[rig] %s %s %s" % (t, srcmap[act["source"]], act["destination"])
    if t == "run":
        return "[rig] run %s" % srcmap[act["source"]]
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


def _pkg_cmd(manager, name, app, target_os):
    if manager == "brew":
        if app:
            return "brew install --cask %s" % _q(name)
        return "brew install %s" % _q(name)
    if manager == "apt":
        return "as_root apt-get install -y %s" % _q(name)
    if manager == "yum":
        return "as_root yum install -y %s" % _q(name)
    return "%s install %s" % (_q(manager), _q(name))


def _dock_item_path(item):
    if item.startswith("/") or item.startswith("~"):
        return item
    if item.endswith(".app"):
        return "/Applications/" + item
    return "/Applications/%s.app" % item


def _env_root(mgr):
    return "${%s_ROOT:-$HOME/.%s}" % (mgr.upper(), mgr)


def _exec_lines(act, srcmap, target_os):
    t = act["type"]
    L = []
    if t in ("install_package", "install_application"):
        name = act["package"] if t == "install_package" else act["application"]
        L.append(_pkg_cmd(act["manager"], name, t == "install_application", target_os))
    elif t in ("link", "copy"):
        pre = "as_root " if act.get("elevated") else ""
        src = '"$SCRIPT_DIR"/%s' % _q(srcmap[act["source"]])
        dest = _q(act["destination"])
        L.append('%smkdir -p "$(dirname %s)"' % (pre, dest))
        if t == "link":
            L.append("%sln -sfn %s %s" % (pre, src, dest))
        else:
            L.append("%srm -rf %s" % (pre, dest))
            L.append("%scp -R %s %s" % (pre, src, dest))
    elif t == "run":
        pre = "as_root " if act.get("elevated") else ""
        src = '"$SCRIPT_DIR"/%s' % _q(srcmap[act["source"]])
        L.append('if [ -x %s ]; then %s%s; else %sbash %s; fi'
                 % (src, pre, src, pre, src))
    elif t == "set_preference":
        apply_cmd = "bash -c %s" % _q(act["apply_command"])
        if "check_command" in act and "expected_state" in act:
            L.append('_rig_state="$(bash -c %s 2>/dev/null || true)"'
                     % _q(act["check_command"]))
            L.append('if [ "$_rig_state" != %s ]; then %s; fi'
                     % (_q(act["expected_state"]), apply_cmd))
        else:
            L.append(apply_cmd)
    elif t == "configure_dock":
        L.append("defaults write com.apple.dock persistent-apps -array")
        for item in act["items"]:
            tile = ("<dict><key>tile-data</key><dict><key>file-data</key><dict>"
                    "<key>_CFURLString</key><string>%s</string>"
                    "<key>_CFURLStringType</key><integer>0</integer>"
                    "</dict></dict></dict>" % _dock_item_path(item))
            L.append("defaults write com.apple.dock persistent-apps -array-add %s"
                     % _q(tile))
        L.append("killall Dock >/dev/null 2>&1 || true")
    elif t == "install_runtime":
        mgr, lang, ver = act["manager"], act["language"], act["version"]
        if mgr in ("pyenv", "rbenv", "nodenv", "goenv"):
            L.append('if [ ! -d "%s"/versions/%s ]; then %s install %s; fi'
                     % (_env_root(mgr), _q(ver), _q(mgr), _q(ver)))
        elif mgr == "asdf":
            L.append("asdf plugin add %s >/dev/null 2>&1 || true" % _q(lang))
            L.append("asdf install %s %s" % (_q(lang), _q(ver)))
        elif mgr == "mise":
            L.append("mise install %s@%s" % (_q(lang), _q(ver)))
        elif mgr == "nvm":
            L.append("nvm install %s" % _q(ver))
        else:
            L.append("%s install %s %s" % (_q(mgr), _q(lang), _q(ver)))
    elif t == "install_plugin":
        mgr, plug = act["manager"], act["plugin"]
        if mgr in ("pyenv", "rbenv", "nodenv", "goenv"):
            root = _env_root(mgr)
            pdir = '"%s"/plugins/%s' % (root, _q(plug))
            L.append('mkdir -p "%s"/plugins' % root)
            L.append("if [ ! -d %s ]; then git clone %s %s; fi"
                     % (pdir, _q("https://github.com/%s/%s.git" % (mgr, plug)), pdir))
        elif mgr == "asdf":
            L.append("asdf plugin add %s >/dev/null 2>&1 || true" % _q(plug))
        else:
            L.append("%s plugin add %s" % (_q(mgr), _q(plug)))
    elif t == "create_virtual_env":
        mgr, plug = act["manager"], act["plugin"]
        ver, name = act["version"], act["name"]
        if mgr == "pyenv":
            L.append('if [ ! -e "%s"/versions/%s ]; then pyenv virtualenv %s %s; fi'
                     % (_env_root("pyenv"), _q(name), _q(ver), _q(name)))
        elif mgr == "asdf":
            L.append("asdf venv create %s %s %s"
                     % (_q(act["language"]), _q(ver), _q(name)))
        else:
            L.append("%s %s %s %s" % (_q(mgr), _q(plug), _q(ver), _q(name)))
    return L


def generate_installer(plan, srcmap, target_os, profile):
    out = [
        "#!/usr/bin/env bash",
        "# Generated by rig build (profile: %s, os: %s)" % (profile, target_os),
        "set -eu",
        'SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"',
        'cd "$SCRIPT_DIR"',
        "DRY_RUN=0",
        'for _rig_arg in "$@"; do',
        '  case "$_rig_arg" in',
        "    --dry-run) DRY_RUN=1 ;;",
        "    -h|--help) echo \"usage: $0 [--dry-run]\"; exit 0 ;;",
        "    *) echo \"unknown argument: $_rig_arg\" >&2; exit 1 ;;",
        "  esac",
        "done",
        "as_root() {",
        '  if [ "$(id -u)" -eq 0 ]; then "$@";',
        '  elif command -v sudo >/dev/null 2>&1; then sudo "$@";',
        '  else "$@"; fi',
        "}",
        "",
    ]
    actions = [a for m in plan["modules"] for a in m["actions"]]
    out.append('if [ "$DRY_RUN" -eq 1 ]; then')
    for act in actions:
        out.append("  printf '%%s\\n' %s" % _q(_dry_line(act, srcmap)))
    out.append("  exit 0")
    out.append("fi")
    out.append("")
    for act in actions:
        out.append("printf '%%s\\n' %s" % _q(_dry_line(act, srcmap)))
        out.extend(_exec_lines(act, srcmap, target_os))
        out.append("")
    out.append("exit 0")
    return "\n".join(out) + "\n"


def _remove_path(path):
    import shutil
    if os.path.islink(path) or os.path.isfile(path):
        os.remove(path)
    elif os.path.isdir(path):
        shutil.rmtree(path)


def emit_package(root_abs, plan, target_os, profile, pkg_dir, archive_path):
    import shutil
    import tarfile
    srcmap = {}
    for mod in plan["modules"]:
        for act in mod["actions"]:
            if act["type"] in ACTION_TYPES and act["source"] not in srcmap:
                srcmap[act["source"]] = _package_rel_source(
                    root_abs, mod["name"], act["source"])
    _remove_path(pkg_dir)
    os.makedirs(pkg_dir)
    for src_abs, rel in srcmap.items():
        dst = os.path.join(pkg_dir, *rel.split("/"))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.isdir(src_abs):
            shutil.copytree(src_abs, dst)
        else:
            shutil.copy2(src_abs, dst)
    inst = os.path.join(pkg_dir, INSTALLER_NAME)
    with open(inst, "w", encoding="utf-8") as fh:
        fh.write(generate_installer(plan, srcmap, target_os, profile))
    os.chmod(inst, 0o755)
    if archive_path is not None:
        _remove_path(archive_path)
        with tarfile.open(archive_path, "w:gz") as tar:
            for name in sorted(os.listdir(pkg_dir)):
                tar.add(os.path.join(pkg_dir, name), arcname=name)


def cmd_build(args):
    if not args.os:
        return _fail("missing_flag", "--os is required for build")
    if args.os_version is not None and args.os_version not in OS_VERSIONS:
        return _fail("unknown_os_version", "unknown version '%s'" % args.os_version)
    records = discover(args.dir)
    payload, ok = run_validation(records)
    if not ok:
        return _fail("validation_failed", payload)
    if not records:
        return _fail("no_configs", "no rig config files discovered in '%s'" % args.dir)
    manifest = find_manifest(records)
    targets = []  # (profile name, profile modules or None)
    if manifest is None:
        if args.profile is not None:
            return _fail("no_manifest", "no manifest found but --profile was specified")
        targets.append(("default", None))
    else:
        profiles = manifest.get("profiles") or {}
        if args.profile is not None:
            if args.profile not in profiles:
                return _fail("unknown_profile", "unknown profile '%s'" % args.profile)
            candidates = [args.profile]
        else:
            candidates = _leaf_profiles(profiles)
        cycle = _check_cycles(profiles)
        if cycle is not None:
            sys.stderr.write(json.dumps({"error": "circular_inheritance",
                                         "cycle": cycle}) + "\n")
            return 1
        known = set(collect_dirs(records))
        for name in sorted(candidates):
            mods = _resolve_one(profiles, name)
            missing = sorted(set(m for m in mods if m not in known))
            if missing:
                sys.stderr.write(json.dumps({"error": "invalid_profile",
                                             "profile": name,
                                             "missing_modules": missing}) + "\n")
                return 1
            targets.append((name, mods))

    plans = []
    for name, mods in sorted(targets, key=lambda x: x[0]):
        try:
            plan = build_plan(args.dir, records, args.os, None, args.os_version, mods)
        except PlanError as exc:
            return _fail(exc.kind, exc.details)
        except DepError as exc:
            sys.stderr.write(json.dumps(exc.payload) + "\n")
            return 1
        conflicts = find_conflicts(plan)
        if conflicts:
            sys.stderr.write(json.dumps({"error": "conflict",
                                         "conflicts": conflicts}) + "\n")
            return 1
        plans.append((name, plan))

    if args.output is not None:
        out_dir = os.path.normpath(args.output)
    else:
        out_dir = os.path.abspath("build")
    root_abs = os.path.abspath(args.dir)
    packages = []
    try:
        os.makedirs(out_dir, exist_ok=True)
        for name, plan in plans:
            base = "%s-%s" % (name, args.os)
            pkg_dir = os.path.join(out_dir, base)
            archive = (os.path.join(out_dir, base + ".tar.gz")
                       if args.release else None)
            emit_package(root_abs, plan, args.os, name, pkg_dir, archive)
            entry = {"profile": name, "os": args.os, "directory": pkg_dir,
                     "modules": [m["name"] for m in plan["modules"]]}
            if archive is not None:
                entry["archive"] = archive
            packages.append(entry)
    except OSError as exc:
        return _fail("build_failed", str(exc))
    sys.stdout.write(json.dumps({"packages": packages}) + "\n")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig")
    sub = parser.add_subparsers(dest="command")
    sub.required = True

    p_val = sub.add_parser("validate")
    p_val.add_argument("dir")
    p_val.set_defaults(func=cmd_validate)

    p_plan = sub.add_parser("plan")
    p_plan.add_argument("dir")
    p_plan.add_argument("--os", dest="os", default=None)
    p_plan.add_argument("--os-version", dest="os_version", default=None)
    p_plan.add_argument("--module", dest="module", nargs="+", action="extend",
                        default=None)
    p_plan.add_argument("--profile", dest="profile", default=None)
    p_plan.set_defaults(func=cmd_plan)

    p_lp = sub.add_parser("list-profiles")
    p_lp.add_argument("dir")
    p_lp.set_defaults(func=cmd_list_profiles)

    p_build = sub.add_parser("build")
    p_build.add_argument("dir")
    p_build.add_argument("--os", dest="os", default=None)
    p_build.add_argument("--os-version", dest="os_version", default=None)
    p_build.add_argument("--profile", dest="profile", default=None)
    p_build.add_argument("--output", dest="output", default=None)
    p_build.add_argument("--release", dest="release", action="store_true")
    p_build.set_defaults(func=cmd_build)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
