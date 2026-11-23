#!/usr/bin/env python3
"""rig: dry-run system provisioning planner."""
import argparse
import heapq
import json
import os
import shlex
import shutil
import sys
import tarfile

import yaml

CONFIG_EXTS = (".yaml", ".yml", ".json")
OS_NAMES = ("macos", "linux")
PACKAGE_MANAGERS = ("brew", "apt", "yum")
ACTION_TYPES = ("link", "copy", "run")
KNOWN_SCHEMAS = ("module", "preferences", "dock", "environments", "manifest")
VALUE_TYPES = ("bool", "int", "string", "float")
OS_VERSIONS = ("yosemite", "el_capitan", "sierra", "high_sierra", "mojave",
               "catalina", "big_sur", "monterey", "ventura", "sonoma")


# --------------------------------------------------------------------------
# Discovery
# --------------------------------------------------------------------------

class ConfigFile:
    def __init__(self, rel_path, abs_path):
        self.path = rel_path          # relative, '/'-separated
        self.abs_path = abs_path
        self.data = None
        self.errors = []

    @property
    def module_name(self):
        d = os.path.dirname(self.path)
        return d  # '' for root-level

    @property
    def schema(self):
        if isinstance(self.data, dict):
            return self.data.get("schema")
        return None

    @property
    def is_module(self):
        return self.schema == "module"


def _one_line(text):
    return " ".join(str(text).split())


def parse_file(abs_path):
    """Return (data, error_message)."""
    try:
        with open(abs_path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        return None, "parse error: %s" % _one_line(exc)
    try:
        if abs_path.lower().endswith(".json"):
            return json.loads(text), None
        return yaml.safe_load(text), None
    except (ValueError, yaml.YAMLError) as exc:
        return None, "parse error: %s" % _one_line(exc)


def discover(root):
    configs = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(filenames):
            if not name.lower().endswith(CONFIG_EXTS):
                continue
            abs_path = os.path.join(dirpath, name)
            if not os.path.isfile(abs_path):
                continue
            rel = os.path.relpath(abs_path, root).replace(os.sep, "/")
            data, err = parse_file(abs_path)
            if err is not None:
                cfg = ConfigFile(rel, abs_path)
                cfg.errors.append(err)
                configs.append(cfg)
                continue
            if not isinstance(data, dict) or "version" not in data:
                continue
            cfg = ConfigFile(rel, abs_path)
            cfg.data = data
            configs.append(cfg)
    configs.sort(key=lambda c: c.path)
    return configs


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def _is_nonempty_str(v):
    return isinstance(v, str) and v != ""


def _repr(v):
    if isinstance(v, str):
        return v
    return json.dumps(v)


def validate_config(data):
    errors = _validate_header(data)
    schema = data.get("schema")
    if schema == "preferences":
        errors.extend(validate_preferences(data))
    elif schema == "dock":
        errors.extend(validate_dock(data))
    elif schema == "environments":
        errors.extend(validate_environments(data))
    elif schema == "manifest":
        errors.extend(validate_manifest(data))
    else:
        errors.extend(validate_module(data))
    return errors


def _validate_header(data):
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
    elif not isinstance(data["schema"], str):
        errors.append("schema: must be a string")
    elif data["schema"] not in KNOWN_SCHEMAS:
        errors.append("schema: unknown schema '%s'" % data["schema"])

    if "depends_on" in data:
        deps = data["depends_on"]
        if not isinstance(deps, list):
            errors.append("depends_on: must be a list of non-empty strings")
        else:
            for i, d in enumerate(deps):
                if not _is_nonempty_str(d):
                    errors.append("depends_on[%d]: must be a non-empty string" % i)
    return errors


def validate_environments(data):
    errors = []
    if "environments" not in data:
        return ["environments: required"]
    envs = data["environments"]
    if not isinstance(envs, list) or not envs:
        return ["environments: must be a non-empty list"]
    for i, env in enumerate(envs):
        pre = "environments[%d]" % i
        if not isinstance(env, dict):
            errors.append("%s: must be an object" % pre)
            continue
        if "language" not in env:
            errors.append("%s.language: required" % pre)
        elif not _is_nonempty_str(env["language"]):
            errors.append("%s.language: must be a non-empty string" % pre)
        versions = None
        if "versions" not in env:
            errors.append("%s.versions: required" % pre)
        else:
            v = env["versions"]
            if not isinstance(v, list) or not v:
                errors.append("%s.versions: must be a non-empty list of non-empty strings"
                              % pre)
            else:
                for j, ver in enumerate(v):
                    if not _is_nonempty_str(ver):
                        errors.append("%s.versions[%d]: must be a non-empty string" % (pre, j))
                versions = [x for x in v if _is_nonempty_str(x)]
        if "manager" not in env:
            errors.append("%s.manager: required" % pre)
            continue
        mgr = env["manager"]
        if not isinstance(mgr, dict):
            errors.append("%s.manager: must be an object" % pre)
            continue
        if "name" not in mgr:
            errors.append("%s.manager.name: required" % pre)
        elif not _is_nonempty_str(mgr["name"]):
            errors.append("%s.manager.name: must be a non-empty string" % pre)
        if "plugins" not in mgr:
            continue
        plugins = mgr["plugins"]
        if not isinstance(plugins, list):
            errors.append("%s.manager.plugins: must be a list" % pre)
            continue
        for m, pl in enumerate(plugins):
            ppre = "%s.manager.plugins[%d]" % (pre, m)
            if not isinstance(pl, dict):
                errors.append("%s: must be an object" % ppre)
                continue
            if "name" not in pl:
                errors.append("%s.name: required" % ppre)
            elif not _is_nonempty_str(pl["name"]):
                errors.append("%s.name: must be a non-empty string" % ppre)
            if "virtual_environments" not in pl:
                continue
            venvs = pl["virtual_environments"]
            if not isinstance(venvs, list):
                errors.append("%s.virtual_environments: must be a list" % ppre)
                continue
            for k, ve in enumerate(venvs):
                vpre = "%s.virtual_environments[%d]" % (ppre, k)
                if not isinstance(ve, dict):
                    errors.append("%s: must be an object" % vpre)
                    continue
                if "version" not in ve:
                    errors.append("%s.version: required" % vpre)
                elif versions is not None and ve.get("version") not in versions:
                    errors.append("%s.version: '%s' is not in the environment's versions list"
                                  % (vpre, _repr(ve["version"])))
                if "name" not in ve:
                    errors.append("%s.name: required" % vpre)
                elif not _is_nonempty_str(ve["name"]):
                    errors.append("%s.name: must be a non-empty string" % vpre)
    return errors


def validate_manifest(data):
    if "profiles" not in data:
        return ["profiles: required"]
    profiles = data["profiles"]
    if not isinstance(profiles, dict) or not profiles:
        return ["profiles: must be a non-empty object"]
    errors = []
    for name, prof in profiles.items():
        pre = "profiles.%s" % name
        if not isinstance(prof, dict):
            errors.append("%s: must be an object" % pre)
            continue
        if "modules" not in prof:
            errors.append("%s.modules: required" % pre)
        else:
            mods = prof["modules"]
            if not isinstance(mods, list) or not mods:
                errors.append("%s.modules: must be a non-empty list" % pre)
            else:
                for i, m in enumerate(mods):
                    if not _is_nonempty_str(m):
                        errors.append("%s.modules[%d]: must be a non-empty string" % (pre, i))
        if "extends" in prof:
            ext = prof["extends"]
            if not _is_nonempty_str(ext):
                errors.append("%s.extends: must be a non-empty string" % pre)
            elif ext not in profiles:
                errors.append("%s.extends: unknown profile '%s'" % (pre, ext))
    return errors


def validate_preferences(data):
    errors = []
    if "preferences" not in data:
        errors.append("preferences: required")
        return errors
    prefs = data["preferences"]
    if not isinstance(prefs, list):
        errors.append("preferences: must be a list")
        return errors
    for i, p in enumerate(prefs):
        pre = "preferences[%d]" % i
        if not isinstance(p, dict):
            errors.append("%s: must be an object" % pre)
            continue
        for key in ("name", "domain", "key", "value", "value_type", "apply_command"):
            if key not in p:
                errors.append("%s.%s: required" % (pre, key))
            elif key != "value" and not isinstance(p[key], str):
                errors.append("%s.%s: must be a string" % (pre, key))
            elif key in ("name", "domain", "key", "apply_command") and p[key] == "":
                errors.append("%s.%s: must be a non-empty string (empty string not allowed)"
                              % (pre, key))
            elif key == "value_type" and p[key] not in VALUE_TYPES:
                errors.append("%s.value_type: must be 'bool', 'int', 'string', or 'float', "
                              "got '%s'" % (pre, p[key]))
        for key in ("check_command", "expected_state"):
            if key in p and not isinstance(p[key], str):
                errors.append("%s.%s: must be a string" % (pre, key))
        good = {}
        for key in ("min_version", "max_version"):
            if key not in p:
                continue
            v = p[key]
            if not isinstance(v, str) or v not in OS_VERSIONS:
                errors.append("%s.%s: unknown version '%s'" % (pre, key, _repr(v)))
            else:
                good[key] = v
        if len(good) == 2 and (OS_VERSIONS.index(good["min_version"])
                               > OS_VERSIONS.index(good["max_version"])):
            errors.append("%s: min_version '%s' is later than max_version '%s'"
                          % (pre, good["min_version"], good["max_version"]))
        if "enabled" in p and not isinstance(p["enabled"], bool):
            errors.append("%s.enabled: must be a boolean" % pre)
    return errors


def validate_dock(data):
    errors = []
    if data.get("os") != "macos":
        errors.append("dock: 'os' is required and must be 'macos'")
    items = data.get("items")
    if (not isinstance(items, list) or not items
            or not all(isinstance(x, str) for x in items)):
        errors.append("dock.items: must be a non-empty list of strings")
    return errors


def validate_module(data):
    errors = []

    # 4. os
    os_obj = data.get("os")
    has_os = "os" in data
    if has_os and not isinstance(os_obj, dict):
        errors.append("os: must be an object")
        os_obj = None
    if os_obj is not None:
        # 5. os.name
        if "name" not in os_obj:
            errors.append("os.name: required")
        elif not isinstance(os_obj["name"], str):
            errors.append("os.name: must be a string")
        elif os_obj["name"] not in OS_NAMES:
            errors.append("os.name: unsupported value '%s' (expected one of: %s)"
                          % (os_obj["name"], ", ".join(OS_NAMES)))

        # 6. os.package_manager
        needs_pm = "packages" in os_obj or "applications" in os_obj
        if "package_manager" in os_obj:
            pm = os_obj["package_manager"]
            if not isinstance(pm, str):
                errors.append("os.package_manager: must be a string")
            elif pm not in PACKAGE_MANAGERS:
                errors.append(
                    "os.package_manager: unsupported value '%s' (expected one of: %s)"
                    % (pm, ", ".join(PACKAGE_MANAGERS)))
        elif needs_pm:
            errors.append(
                "os.package_manager: required when packages or applications are present")

        # 7/8. os.packages / os.applications
        for key in ("packages", "applications"):
            if key not in os_obj:
                continue
            items = os_obj[key]
            if not isinstance(items, list):
                errors.append("os.%s: must be a list" % key)
                continue
            for i, item in enumerate(items):
                if not isinstance(item, str):
                    errors.append("os.%s[%d]: must be a string" % (key, i))
                elif item == "":
                    errors.append("os.%s[%d]: must be a non-empty string (empty string not allowed)"
                                  % (key, i))

    # 9. actions
    actions = []
    if "actions" in data:
        raw = data["actions"]
        if not isinstance(raw, list):
            errors.append("actions: must be a list")
        else:
            for i, a in enumerate(raw):
                if not isinstance(a, dict):
                    errors.append("actions[%d]: must be an object" % i)
                else:
                    actions.append((i, a))

    # 10. type
    types = {}
    for i, a in actions:
        if "type" not in a:
            errors.append("actions[%d].type: required" % i)
        elif not isinstance(a["type"], str):
            errors.append("actions[%d].type: must be a string" % i)
        elif a["type"] not in ACTION_TYPES:
            errors.append("actions[%d].type: unknown action type '%s'" % (i, a["type"]))
        else:
            types[i] = a["type"]

    # 11. source
    sources = {}
    for i, a in actions:
        if "source" not in a:
            errors.append("actions[%d].source: required" % i)
        elif not isinstance(a["source"], str):
            errors.append("actions[%d].source: must be a string" % i)
        elif a["source"] == "":
            errors.append("actions[%d].source: must be a non-empty string (empty string not allowed)"
                          % i)
        elif a["source"] != "*" and a["source"].startswith("/"):
            errors.append("actions[%d].source: must be module-relative and must not start with '/' "
                          "(absolute path '%s' is not allowed; it must be relative to the "
                          "module directory)" % (i, a["source"]))
        else:
            sources[i] = a["source"]

    # 12. destination
    for i, a in actions:
        t = types.get(i)
        if "destination" not in a:
            if t in ("link", "copy"):
                errors.append("actions[%d].destination: required" % i)
            continue
        dest = a["destination"]
        if not isinstance(dest, str):
            errors.append("actions[%d].destination: must be a string" % i)
            continue
        if not (dest.startswith("/") or dest.startswith("~")):
            errors.append("actions[%d].destination: must start with '/' or '~'" % i)
            continue
        if sources.get(i) == "*" and not dest.endswith("/"):
            errors.append(
                "actions[%d].destination: must end with '/' for wildcard source" % i)

    # 13. hidden / elevated
    for i, a in actions:
        for key in ("hidden", "elevated"):
            if key in a and not isinstance(a[key], bool):
                errors.append("actions[%d].%s: must be a boolean" % (i, key))

    return errors


def validate_tree(root):
    configs = discover(root)
    for cfg in configs:
        if cfg.data is not None:
            cfg.errors.extend(validate_config(cfg.data))

    docks = [c for c in configs if c.schema == "dock"]
    if len(docks) > 1:
        for cfg in docks:
            cfg.errors.append("multiple 'dock' schemas found \u2014 only one is allowed")

    manifests = [c for c in configs if c.schema == "manifest"]
    root_manifests = []
    for cfg in manifests:
        if cfg.module_name != "":
            cfg.errors.append("manifest schema must be in the root directory, found in '%s'"
                              % cfg.module_name)
        else:
            root_manifests.append(cfg)
    if len(root_manifests) > 1:
        for cfg in root_manifests:
            cfg.errors.append("multiple 'manifest' schemas found \u2014 only one is allowed")

    # 14. duplicate module schema check (per directory, root excluded)
    by_dir = {}
    for cfg in configs:
        if cfg.is_module and cfg.module_name != "":
            by_dir.setdefault(cfg.module_name, []).append(cfg)
    for name, group in by_dir.items():
        if len(group) > 1:
            for cfg in group:
                cfg.errors.append("duplicate 'module' schema in '%s'" % name)

    files = []
    all_valid = True
    for cfg in configs:
        entry = {"path": cfg.path, "valid": not cfg.errors}
        if cfg.errors:
            entry["errors"] = list(cfg.errors)
            all_valid = False
        files.append(entry)
    return {"valid": all_valid, "files": files}, configs


# --------------------------------------------------------------------------
# Planning
# --------------------------------------------------------------------------

class PlanError(Exception):
    def __init__(self, kind, details):
        super().__init__(details)
        self.kind = kind
        self.details = details


def expand_home(path):
    if not path.startswith("~"):
        return path
    home = os.environ.get("HOME") or os.path.expanduser("~")
    rest = path[1:]
    if rest == "":
        return home
    if rest.startswith("/"):
        return home.rstrip("/") + rest if home != "/" else rest
    # '~user' style: fall back to standard expansion
    return os.path.expanduser(path)


def hide_name(name):
    if name and not name.startswith("."):
        return "." + name
    return name


def apply_hidden(dest):
    head, tail = os.path.split(dest)
    if tail == "":
        return dest
    return os.path.join(head, hide_name(tail))


def wildcard_files(module_dir):
    try:
        names = os.listdir(module_dir)
    except OSError:
        return []
    out = []
    for n in names:
        if n.startswith("."):
            continue
        if n.lower().endswith(CONFIG_EXTS):
            continue
        if os.path.isdir(os.path.join(module_dir, n)):
            continue
        out.append(n)
    return sorted(out)


def plan_module(name, module_dir, data):
    actions = []
    os_obj = data.get("os") if isinstance(data.get("os"), dict) else None
    if os_obj:
        pm = os_obj.get("package_manager")
        for pkg in sorted(os_obj.get("packages") or []):
            actions.append({"type": "install_package", "manager": pm, "package": pkg})
        for app in sorted(os_obj.get("applications") or []):
            actions.append({"type": "install_application", "manager": pm,
                            "application": app})

    for a in data.get("actions") or []:
        t = a["type"]
        src = a["source"]
        hidden = a.get("hidden", False)
        elevated = a.get("elevated", False)
        dest = a.get("destination") if t != "run" else None
        if dest is not None:
            dest = expand_home(dest)

        if src == "*":
            for fname in wildcard_files(module_dir):
                item = {"type": t, "source": os.path.join(module_dir, fname)}
                if t != "run":
                    target = hide_name(fname) if hidden else fname
                    item["destination"] = dest + target
                item["elevated"] = elevated
                actions.append(item)
            continue

        abs_src = os.path.normpath(os.path.join(module_dir, src))
        if not os.path.exists(abs_src):
            raise PlanError(
                "file_not_found",
                "module '%s': missing source file '%s'" % (name, src))
        item = {"type": t, "source": abs_src}
        if t != "run":
            if dest.endswith("/") and dest.rstrip("/"):
                dest = dest.rstrip("/")
            if hidden:
                dest = apply_hidden(dest)
            item["destination"] = dest
        item["elevated"] = elevated
        actions.append(item)
    return {"name": name, "actions": actions}


def pref_in_range(p, os_version):
    if os_version is None:
        return True
    idx = OS_VERSIONS.index(os_version)
    lo = OS_VERSIONS.index(p["min_version"]) if "min_version" in p else 0
    hi = (OS_VERSIONS.index(p["max_version"]) if "max_version" in p
          else len(OS_VERSIONS) - 1)
    return lo <= idx <= hi


def pref_action(p):
    item = {
        "type": "set_preference",
        "name": p["name"],
        "domain": p["domain"],
        "key": p["key"],
        "value": p["value"],
        "value_type": p["value_type"],
        "apply_command": p["apply_command"],
    }
    if "check_command" in p:
        item["check_command"] = p["check_command"]
        if "expected_state" in p:
            item["expected_state"] = p["expected_state"]
    return item


def find_conflicts(modules):
    by_dest = {}
    for mod in modules:
        for a in mod["actions"]:
            if a["type"] not in ("link", "copy"):
                continue
            key = os.path.normpath(a["destination"])
            by_dest.setdefault(key, []).append(
                {"module": mod["name"], "type": a["type"], "source": a["source"]})
    conflicts = []
    for dest in sorted(by_dest):
        srcs = by_dest[dest]
        if len(srcs) > 1:
            srcs.sort(key=lambda x: (x["module"], x["source"], x["type"]))
            conflicts.append({"destination": dest, "sources": srcs})
    return conflicts


class ConflictError(Exception):
    def __init__(self, conflicts):
        super().__init__("conflict")
        self.conflicts = conflicts


def environment_actions(data):
    actions = []
    for env in data.get("environments") or []:
        lang = env["language"]
        mgr = env["manager"]["name"]
        for ver in env["versions"]:
            actions.append({"type": "install_runtime", "language": lang,
                            "version": ver, "manager": mgr})
        plugins = env["manager"].get("plugins") or []
        for pl in plugins:
            actions.append({"type": "install_plugin", "manager": mgr,
                            "plugin": pl["name"]})
        for pl in plugins:
            for ve in pl.get("virtual_environments") or []:
                actions.append({"type": "create_virtual_env", "language": lang,
                                "manager": mgr, "plugin": pl["name"],
                                "version": ve["version"], "name": ve["name"]})
    return actions


class DependencyError(Exception):
    def __init__(self, payload):
        super().__init__(payload.get("error"))
        self.payload = payload


def order_modules(modules, deps_of, priority=None):
    by_name = {m["name"]: m for m in modules}

    def key(n):
        if priority is None:
            return (0, n)
        return (priority.get(n, len(priority)), n)
    names = sorted(by_name)
    for name in names:
        for dep in sorted(deps_of.get(name, ())):
            if dep not in by_name:
                raise DependencyError({"error": "missing_dependency",
                                       "module": name, "missing": dep})
    indeg = {n: len(deps_of.get(n, ())) for n in names}
    dependents = {n: [] for n in names}
    for n in names:
        for d in deps_of.get(n, ()):
            dependents[d].append(n)
    heap = [(key(n), n) for n in names if indeg[n] == 0]
    heapq.heapify(heap)
    order = []
    while heap:
        _, n = heapq.heappop(heap)
        order.append(n)
        for m in dependents[n]:
            indeg[m] -= 1
            if indeg[m] == 0:
                heapq.heappush(heap, (key(m), m))
    if len(order) != len(names):
        remaining = set(n for n in names if indeg[n] > 0)
        raise DependencyError({"error": "circular_dependency",
                               "cycle": find_cycle(remaining, deps_of)})
    return [by_name[n] for n in order]


def find_cycle(remaining, deps_of):
    # Every remaining node has at least one dependency in `remaining`
    # (otherwise it would have been ordered), so walking always closes a loop.
    start = min(remaining)
    path = [start]
    index = {start: 0}
    cur = start
    while True:
        nxt = min(d for d in deps_of[cur] if d in remaining)
        if nxt in index:
            return path[index[nxt]:] + [nxt]
        index[nxt] = len(path)
        path.append(nxt)
        cur = nxt


def find_manifest(configs):
    for cfg in configs:
        if cfg.schema == "manifest" and cfg.module_name == "":
            return cfg
    return None


def module_groups(configs):
    groups = {}
    for cfg in configs:
        if cfg.module_name == "":
            continue
        if cfg.schema in KNOWN_SCHEMAS and cfg.schema != "manifest":
            groups.setdefault(cfg.module_name, []).append(cfg)
    return groups


def find_inheritance_cycle(profiles):
    for start in sorted(profiles):
        path = [start]
        index = {start: 0}
        cur = start
        while True:
            nxt = profiles[cur].get("extends")
            if nxt is None or nxt not in profiles:
                break
            if nxt in index:
                return path[index[nxt]:] + [nxt]
            index[nxt] = len(path)
            path.append(nxt)
            cur = nxt
    return None


def resolve_profile(profiles, name):
    chain = []
    cur = name
    while cur is not None:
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


def resolve_all_profiles(manifest_cfg, known_modules):
    """Resolve every profile; raise DependencyError on cycle/missing modules."""
    profiles = manifest_cfg.data["profiles"]
    cycle = find_inheritance_cycle(profiles)
    if cycle is not None:
        raise DependencyError({"error": "circular_inheritance", "cycle": cycle})
    resolved = {}
    for name in sorted(profiles):
        resolved[name] = resolve_profile(profiles, name)
    for name in sorted(resolved):
        missing = sorted(m for m in resolved[name] if m not in known_modules)
        if missing:
            raise DependencyError({"error": "invalid_profile", "profile": name,
                                   "missing_modules": missing})
    return resolved


def resolve_candidate_profiles(manifest_cfg, known_modules, candidates):
    """Resolve only the given profiles (alphabetically); raise on cycle/missing."""
    profiles = manifest_cfg.data["profiles"]
    cycle = find_inheritance_cycle(profiles)
    if cycle is not None:
        raise DependencyError({"error": "circular_inheritance", "cycle": cycle})
    resolved = {}
    for name in sorted(candidates):
        resolved[name] = resolve_profile(profiles, name)
        missing = sorted(m for m in resolved[name] if m not in known_modules)
        if missing:
            raise DependencyError({"error": "invalid_profile", "profile": name,
                                   "missing_modules": missing})
    return resolved


def leaf_profiles(profiles):
    extended = set()
    for prof in profiles.values():
        if isinstance(prof, dict) and isinstance(prof.get("extends"), str):
            extended.add(prof["extends"])
    return sorted(n for n in profiles if n not in extended)


def list_profiles(root):
    report, configs = validate_tree(root)
    manifest = find_manifest(configs)
    if manifest is None and report["valid"]:
        return {"profiles": []}
    if not report["valid"]:
        raise PlanError("validation_failed", report)
    resolved = resolve_all_profiles(manifest, set(module_groups(configs)))
    return {"profiles": [{"name": n, "modules": sorted(resolved[n])}
                         for n in sorted(resolved)]}


def build_plan(root, os_filter=None, module_filter=None, os_version=None,
               profile=None, profile_only_check=False):
    report, configs = validate_tree(root)
    if not report["valid"]:
        raise PlanError("validation_failed", report)
    if not configs:
        raise PlanError("no_configs", "no rig config files discovered in '%s'" % root)

    groups = module_groups(configs)

    selected = None
    priority = None
    if profile is not None:
        manifest = find_manifest(configs)
        if manifest is None:
            raise PlanError("no_manifest", "no manifest found but --profile was specified")
        if profile not in manifest.data["profiles"]:
            raise PlanError("unknown_profile", "unknown profile '%s'" % profile)
        if profile_only_check:
            resolved = resolve_candidate_profiles(manifest, set(groups), [profile])
        else:
            resolved = resolve_all_profiles(manifest, set(groups))
        ordered = list(resolved[profile])
        if module_filter is not None:
            ordered = [m for m in ordered if m in module_filter]
        # auto-include dependencies (transitively)
        seen = set(ordered)
        i = 0
        while i < len(ordered):
            name = ordered[i]
            i += 1
            deps = set()
            for c in groups.get(name, ()):
                deps.update(c.data.get("depends_on") or [])
            for d in sorted(deps):
                if d not in seen and d in groups:
                    seen.add(d)
                    ordered.append(d)
        selected = seen
        priority = {n: idx for idx, n in enumerate(ordered)}
    elif module_filter is not None:
        selected = set(module_filter)

    out = []
    deps_of = {}
    for name in sorted(groups):
        if selected is not None and name not in selected:
            continue
        group = groups[name]
        mod_cfg = next((c for c in group if c.schema == "module"), None)
        pref_cfgs = [c for c in group if c.schema == "preferences"]
        dock_cfg = next((c for c in group if c.schema == "dock"), None)
        env_cfgs = [c for c in group if c.schema == "environments"]

        if os_filter is not None:
            if mod_cfg is not None:
                os_obj = mod_cfg.data.get("os")
                if isinstance(os_obj, dict) and os_obj.get("name") != os_filter:
                    continue
            if dock_cfg is not None and os_filter != "macos":
                dock_cfg = None
                if mod_cfg is None and not pref_cfgs and not env_cfgs:
                    continue

        deps = set()
        for c in group:
            deps.update(c.data.get("depends_on") or [])
        deps_of[name] = deps

        if mod_cfg is not None:
            module_dir = os.path.dirname(mod_cfg.abs_path)
            mod = plan_module(name, module_dir, mod_cfg.data)
        else:
            mod = {"name": name, "actions": []}
        for pc in pref_cfgs:
            for p in pc.data.get("preferences") or []:
                if p.get("enabled", True) is False:
                    continue
                if not pref_in_range(p, os_version):
                    continue
                mod["actions"].append(pref_action(p))
        if dock_cfg is not None:
            mod["actions"].append({"type": "configure_dock",
                                   "items": list(dock_cfg.data["items"])})
        for ec in env_cfgs:
            mod["actions"].extend(environment_actions(ec.data))
        out.append(mod)

    out = order_modules(out, deps_of, priority)

    conflicts = find_conflicts(out)
    if conflicts:
        raise ConflictError(conflicts)
    return {"modules": out}


# --------------------------------------------------------------------------
# Build (standalone installer packages)
# --------------------------------------------------------------------------

INSTALLER_NAME = "install.sh"
SOURCE_ACTIONS = ("link", "copy", "run")


def q(s):
    return shlex.quote(str(s))


def dry_line(a, rel):
    t = a["type"]
    if t == "install_package":
        return "[rig] install_package %s %s" % (a["manager"], a["package"])
    if t == "install_application":
        return "[rig] install_application %s %s" % (a["manager"], a["application"])
    if t in ("link", "copy"):
        return "[rig] %s %s %s" % (t, rel, a["destination"])
    if t == "run":
        return "[rig] run %s" % rel
    if t == "set_preference":
        return "[rig] set_preference %s" % a["name"]
    if t == "configure_dock":
        return "[rig] configure_dock %d items" % len(a["items"])
    if t == "install_runtime":
        return "[rig] install_runtime %s %s %s" % (a["manager"], a["language"], a["version"])
    if t == "install_plugin":
        return "[rig] install_plugin %s %s" % (a["manager"], a["plugin"])
    if t == "create_virtual_env":
        return "[rig] create_virtual_env %s %s %s" % (a["manager"], a["plugin"], a["name"])
    return "[rig] %s" % t


def _pkg_cmd(manager, name, app):
    if manager == "brew":
        return "brew install %s%s" % ("--cask " if app else "", q(name))
    if manager == "apt":
        return "as_root apt-get install -y %s" % q(name)
    if manager == "yum":
        return "as_root yum install -y %s" % q(name)
    return "%s install %s" % (q(manager), q(name))


def _dock_item_path(item):
    if item.startswith("/") or item.startswith("~"):
        return item
    if item.endswith(".app"):
        return "/Applications/" + item
    return "/Applications/%s.app" % item


def action_commands(a, rel, target_os):
    t = a["type"]
    if t in ("install_package", "install_application"):
        key = "package" if t == "install_package" else "application"
        return [_pkg_cmd(a["manager"], a[key], t == "install_application")]
    if t in ("link", "copy", "run"):
        pre = "as_root " if a.get("elevated") else ""
        src = '"$SCRIPT_DIR"/%s' % q(rel)
        if t == "run":
            return ['if [ -x %s ] && [ ! -d %s ]; then %s%s; else %sbash %s; fi'
                    % (src, src, pre, src, pre, src)]
        dest = q(a["destination"])
        cmds = ['%smkdir -p "$(dirname %s)"' % (pre, dest)]
        if t == "link":
            cmds.append('if [ -d %s ] && [ ! -L %s ]; then %srm -rf %s; fi'
                        % (dest, dest, pre, dest))
            cmds.append("%sln -sfn %s %s" % (pre, src, dest))
        else:
            cmds.append('if [ -d %s ]; then %srm -rf %s; %scp -R %s %s; '
                        'else %scp -f %s %s; fi'
                        % (src, pre, dest, pre, src, dest, pre, src, dest))
        return cmds
    if t == "set_preference":
        apply_cmd = "bash -c %s" % q(a["apply_command"])
        if "check_command" in a and "expected_state" in a:
            return ['rig_current="$(bash -c %s 2>/dev/null || true)"' % q(a["check_command"]),
                    'if [ "$rig_current" != %s ]; then %s; fi'
                    % (q(a["expected_state"]), apply_cmd)]
        return [apply_cmd]
    if t == "configure_dock":
        cmds = ["if command -v dockutil >/dev/null 2>&1; then",
                "  dockutil --remove all --no-restart || true"]
        for item in a["items"]:
            cmds.append("  dockutil --add %s --no-restart || true"
                        % q(_dock_item_path(item)))
        cmds.append("else")
        cmds.append("  defaults write com.apple.dock persistent-apps -array")
        for item in a["items"]:
            tile = ("<dict><key>tile-data</key><dict><key>file-data</key><dict>"
                    "<key>_CFURLString</key><string>%s</string>"
                    "<key>_CFURLStringType</key><integer>0</integer>"
                    "</dict></dict></dict>" % _dock_item_path(item))
            cmds.append("  defaults write com.apple.dock persistent-apps -array-add %s"
                        % q(tile))
        cmds.append("fi")
        cmds.append("killall Dock >/dev/null 2>&1 || true")
        return cmds
    mgr = a.get("manager")
    if t == "install_runtime":
        lang, ver = a["language"], a["version"]
        if mgr == "pyenv":
            return ["pyenv install -s %s" % q(ver)]
        if mgr == "rbenv":
            return ["rbenv install -s %s" % q(ver)]
        if mgr == "asdf":
            return ["asdf plugin add %s >/dev/null 2>&1 || true" % q(lang),
                    "asdf install %s %s" % (q(lang), q(ver))]
        if mgr == "nvm":
            return ['[ -s "${NVM_DIR:-$HOME/.nvm}/nvm.sh" ] && . "${NVM_DIR:-$HOME/.nvm}/nvm.sh"',
                    "nvm install %s" % q(ver)]
        return ["%s install %s %s" % (q(mgr), q(lang), q(ver))]
    if t == "install_plugin":
        plugin = a["plugin"]
        if mgr == "pyenv":
            return ['rig_pyenv_root="${PYENV_ROOT:-}"',
                    'if [ -z "$rig_pyenv_root" ]; then '
                    'rig_pyenv_root="$(pyenv root 2>/dev/null || true)"; fi',
                    'if [ -z "$rig_pyenv_root" ] || [ "${rig_pyenv_root#/}" = "$rig_pyenv_root" ]; then '
                    'rig_pyenv_root="$HOME/.pyenv"; fi',
                    'rig_plugin_dir="$rig_pyenv_root/plugins/"%s' % q(plugin),
                    'if [ ! -d "$rig_plugin_dir" ]; then',
                    '  mkdir -p "$rig_pyenv_root/plugins"',
                    '  if ! git clone %s "$rig_plugin_dir"; then'
                    % q("https://github.com/pyenv/%s.git" % plugin),
                    '    if command -v brew >/dev/null 2>&1; then brew install %s; '
                    'else exit 1; fi' % q(plugin),
                    '  fi',
                    'fi']
        if mgr == "asdf":
            return ["asdf plugin add %s || true" % q(plugin)]
        return ["%s plugin add %s" % (q(mgr), q(plugin))]
    if t == "create_virtual_env":
        plugin, ver, name = a["plugin"], a["version"], a["name"]
        if mgr == "pyenv":
            return ["if ! pyenv versions --bare | grep -qx %s; then "
                    "pyenv virtualenv %s %s; fi" % (q(name), q(ver), q(name))]
        if mgr == "asdf":
            return ["asdf %s create %s %s" % (q(plugin.replace("asdf-", "", 1)), q(ver), q(name))]
        return ["%s %s %s %s" % (q(mgr), q(plugin), q(ver), q(name))]
    return []


def render_installer(steps, target_os):
    lines = [
        "#!/usr/bin/env bash",
        "# Generated by rig: standalone installer (target os: %s)" % target_os,
        'SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"',
        'cd "$SCRIPT_DIR"',
        "DRY_RUN=0",
        'for rig_arg in "$@"; do',
        '  case "$rig_arg" in',
        "    --dry-run) DRY_RUN=1 ;;",
        "  esac",
        "done",
        "as_root() {",
        '  if [ "$(id -u)" -eq 0 ]; then "$@"; else sudo "$@"; fi',
        "}",
        "",
        'if [ "$DRY_RUN" -eq 1 ]; then',
    ]
    for line, _ in steps:
        lines.append("  printf '%%s\\n' %s" % q(line))
    lines += ["  exit 0", "fi", "", "RIG_FAILED=0", ""]
    for line, cmds in steps:
        lines.append("printf '%%s\\n' %s" % q(line))
        lines.append("(")
        lines.append("  set -e")
        lines.extend("  " + c for c in cmds)
        lines.append(")")
        lines.append('if [ "$?" -ne 0 ]; then')
        lines.append("  printf '%%s\\n' %s >&2" % q("[rig] FAILED: " + line[len("[rig] "):]))
        lines.append("  RIG_FAILED=1")
        lines.append("fi")
        lines.append("")
    lines.append('exit "$RIG_FAILED"')
    return "\n".join(lines) + "\n"


def select_build_profiles(root, profile):
    """Return list of profile names (None meaning 'default'); raise on errors."""
    report, configs = validate_tree(root)
    if not report["valid"]:
        raise PlanError("validation_failed", report)
    if not configs:
        raise PlanError("no_configs", "no rig config files discovered in '%s'" % root)
    manifest = find_manifest(configs)
    groups = module_groups(configs)
    if profile is not None:
        if manifest is None:
            raise PlanError("no_manifest", "no manifest found but --profile was specified")
        if profile not in manifest.data["profiles"]:
            raise PlanError("unknown_profile", "unknown profile '%s'" % profile)
        resolve_candidate_profiles(manifest, set(groups), [profile])
        return [profile]
    if manifest is None:
        return [None]
    leaves = leaf_profiles(manifest.data["profiles"])
    resolve_candidate_profiles(manifest, set(groups), leaves)
    return leaves


def build_packages(root, target_os, os_version, profile, output, release):
    profiles = select_build_profiles(root, profile)
    plans = []
    for pname in profiles:
        plan = build_plan(root, target_os, None, os_version, pname,
                          profile_only_check=True)
        plans.append((pname or "default", plan))

    if output is None:
        output = "build"
    results = []
    for pname, plan in sorted(plans, key=lambda x: x[0]):
        pkg_name = "%s-%s-package" % (pname, target_os)
        pkg_dir = os.path.normpath(os.path.join(output, pkg_name))
        files = {}
        steps = []
        for mod in plan["modules"]:
            for a in mod["actions"]:
                rel = None
                if a["type"] in SOURCE_ACTIONS:
                    rel = os.path.relpath(a["source"], root).replace(os.sep, "/")
                    if rel.startswith("../"):
                        rel = "_external/" + "/".join(
                            p for p in rel.split("/") if p not in ("..", "."))
                    files[rel] = a["source"]
                steps.append((dry_line(a, rel), action_commands(a, rel, target_os)))

        if os.path.islink(pkg_dir) or os.path.isfile(pkg_dir):
            os.remove(pkg_dir)
        elif os.path.isdir(pkg_dir):
            shutil.rmtree(pkg_dir)
        os.makedirs(pkg_dir)
        for rel, src in sorted(files.items()):
            dst = os.path.join(pkg_dir, *rel.split("/"))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if os.path.isdir(src):
                shutil.copytree(src, dst, symlinks=True)
            else:
                shutil.copy2(src, dst)
        installer = os.path.join(pkg_dir, INSTALLER_NAME)
        with open(installer, "w", encoding="utf-8") as fh:
            fh.write(render_installer(steps, target_os))
        os.chmod(installer, 0o755)

        entry = {"profile": pname, "os": target_os, "directory": pkg_dir,
                 "modules": [m["name"] for m in plan["modules"]]}
        if release:
            archive = pkg_dir + ".tar.gz"
            if os.path.isdir(archive) and not os.path.islink(archive):
                shutil.rmtree(archive)
            elif os.path.lexists(archive):
                os.remove(archive)
            with tarfile.open(archive, "w:gz") as tar:
                for name in sorted(os.listdir(pkg_dir)):
                    tar.add(os.path.join(pkg_dir, name), arcname=name)
            entry["archive"] = archive
        results.append(entry)
    return {"packages": results}


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def emit(obj, stream=sys.stdout):
    stream.write(json.dumps(obj) + "\n")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig")
    sub = parser.add_subparsers(dest="command")
    p_val = sub.add_parser("validate")
    p_val.add_argument("dir")
    p_plan = sub.add_parser("plan")
    p_plan.add_argument("dir")
    p_plan.add_argument("--os", dest="os_name")
    p_plan.add_argument("--os-version", dest="os_version")
    p_plan.add_argument("--module", dest="modules", nargs="+", action="append")
    p_plan.add_argument("--profile", dest="profile")
    p_lp = sub.add_parser("list-profiles")
    p_lp.add_argument("dir")
    p_build = sub.add_parser("build")
    p_build.add_argument("dir")
    p_build.add_argument("--os", dest="os_name")
    p_build.add_argument("--os-version", dest="os_version")
    p_build.add_argument("--profile", dest="profile")
    p_build.add_argument("--output", dest="output")
    p_build.add_argument("--release", action="store_true")
    args = parser.parse_args(argv)

    if args.command is None:
        parser.print_usage(sys.stderr)
        return 2

    root = os.path.abspath(args.dir)

    if args.command == "build":
        if not args.os_name:
            emit({"error": "missing_flag", "details": "--os is required for build"},
                 sys.stderr)
            return 1
        if args.os_version is not None and args.os_version not in OS_VERSIONS:
            emit({"error": "unknown_os_version",
                  "details": "unknown version '%s'" % args.os_version}, sys.stderr)
            return 1
        try:
            result = build_packages(root, args.os_name, args.os_version, args.profile,
                                    args.output, args.release)
        except DependencyError as exc:
            emit(exc.payload, sys.stderr)
            return 1
        except ConflictError as exc:
            emit({"error": "conflict", "conflicts": exc.conflicts}, sys.stderr)
            return 1
        except PlanError as exc:
            emit({"error": exc.kind, "details": exc.details}, sys.stderr)
            return 1
        except OSError as exc:
            emit({"error": "io_error", "details": _one_line(exc)}, sys.stderr)
            return 1
        emit(result)
        return 0

    if args.command == "validate":
        report, _ = validate_tree(root)
        emit(report)
        return 0 if report["valid"] else 1

    if args.command == "list-profiles":
        try:
            result = list_profiles(root)
        except DependencyError as exc:
            emit(exc.payload, sys.stderr)
            return 1
        except PlanError as exc:
            emit({"error": exc.kind, "details": exc.details}, sys.stderr)
            return 1
        emit(result)
        return 0

    module_filter = None
    if args.modules:
        module_filter = set(m for group in args.modules for m in group)
    if args.os_version is not None and args.os_version not in OS_VERSIONS:
        emit({"error": "unknown_os_version",
              "details": "unknown version '%s'" % args.os_version}, sys.stderr)
        return 1
    try:
        plan = build_plan(root, args.os_name, module_filter, args.os_version,
                          args.profile)
    except DependencyError as exc:
        emit(exc.payload, sys.stderr)
        return 1
    except ConflictError as exc:
        emit({"error": "conflict", "conflicts": exc.conflicts}, sys.stderr)
        return 1
    except PlanError as exc:
        emit({"error": exc.kind, "details": exc.details}, sys.stderr)
        return 1
    emit(plan)
    return 0


if __name__ == "__main__":
    sys.exit(main())
