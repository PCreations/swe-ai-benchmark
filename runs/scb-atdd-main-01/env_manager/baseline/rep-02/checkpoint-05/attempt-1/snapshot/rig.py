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
SCHEMAS = ("module", "preferences", "dock", "environments", "manifest")
VALUE_TYPES = ("bool", "int", "string", "float")
OS_VERSIONS = ("yosemite", "el_capitan", "sierra", "high_sierra", "mojave",
               "catalina", "big_sur", "monterey", "ventura", "sonoma")
_MISSING = object()


def _repr(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    return str(value)


# ---------------------------------------------------------------- discovery

class ConfigFile:
    def __init__(self, rel, abspath):
        self.rel = rel
        self.abspath = abspath
        self.data = None
        self.errors = []
        self.module = None  # module name if this is a module config

    @property
    def dir_rel(self):
        d = os.path.dirname(self.rel)
        return d


def _parse(path):
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    if path.lower().endswith(".json"):
        return json.loads(text)
    return yaml.safe_load(text)


def discover(root):
    """Return list of ConfigFile (rig configs and parse failures), sorted."""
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
            cf = ConfigFile(rel, full)
            try:
                data = _parse(full)
            except Exception as exc:  # parse error
                msg = str(exc).strip().replace("\n", " ")
                cf.errors.append("parse error: %s" % msg)
                found.append(cf)
                continue
            if not isinstance(data, dict) or "version" not in data:
                continue  # not a rig config
            cf.data = data
            found.append(cf)
    found.sort(key=lambda c: c.rel)
    return found


# --------------------------------------------------------------- validation

def _is_str(v):
    return isinstance(v, str)


def validate_config(cf):
    _validate_config_body(cf)
    validate_depends_on(cf.data, cf.errors)


def validate_depends_on(data, errs):
    deps = data.get("depends_on", _MISSING)
    if deps is _MISSING:
        return
    if not isinstance(deps, list):
        errs.append("depends_on: must be a list")
        return
    for i, d in enumerate(deps):
        if not _is_str(d):
            errs.append("depends_on[%d]: must be a string" % i)
        elif not d.strip():
            errs.append("depends_on[%d]: must not be empty" % i)


def _check_str(obj, key, pre, errs):
    v = obj.get(key, _MISSING)
    if v is _MISSING:
        errs.append("%s.%s: required" % (pre, key))
        return False
    if not _is_str(v):
        errs.append("%s.%s: must be a string" % (pre, key))
        return False
    if not v.strip():
        errs.append("%s.%s: must not be empty" % (pre, key))
        return False
    return True


def validate_environments(data, errs):
    envs = data.get("environments", _MISSING)
    if envs is _MISSING:
        errs.append("environments: required")
        return
    if not isinstance(envs, list):
        errs.append("environments: must be a list")
        return
    if not envs:
        errs.append("environments: must not be empty")
        return
    for i, env in enumerate(envs):
        pre = "environments[%d]" % i
        if not isinstance(env, dict):
            errs.append("%s: must be an object" % pre)
            continue
        _check_str(env, "language", pre, errs)
        versions = env.get("versions", _MISSING)
        version_set = None
        if versions is _MISSING:
            errs.append("%s.versions: required" % pre)
        elif not isinstance(versions, list):
            errs.append("%s.versions: must be a list" % pre)
        elif not versions:
            errs.append("%s.versions: must not be empty" % pre)
        else:
            version_set = set()
            for j, v in enumerate(versions):
                if not _is_str(v):
                    errs.append("%s.versions[%d]: must be a string" % (pre, j))
                elif not v.strip():
                    errs.append("%s.versions[%d]: must not be empty"
                                % (pre, j))
                else:
                    version_set.add(v)
        mgr = env.get("manager", _MISSING)
        if mgr is _MISSING:
            errs.append("%s.manager: required" % pre)
            continue
        if not isinstance(mgr, dict):
            errs.append("%s.manager: must be an object" % pre)
            continue
        mpre = pre + ".manager"
        _check_str(mgr, "name", mpre, errs)
        plugins = mgr.get("plugins", _MISSING)
        if plugins is _MISSING:
            continue
        if not isinstance(plugins, list):
            errs.append("%s.plugins: must be a list" % mpre)
            continue
        for m, plug in enumerate(plugins):
            ppre = "%s.plugins[%d]" % (mpre, m)
            if not isinstance(plug, dict):
                errs.append("%s: must be an object" % ppre)
                continue
            _check_str(plug, "name", ppre, errs)
            venvs = plug.get("virtual_environments", _MISSING)
            if venvs is _MISSING:
                continue
            if not isinstance(venvs, list):
                errs.append("%s.virtual_environments: must be a list" % ppre)
                continue
            for k, ve in enumerate(venvs):
                vpre = "%s.virtual_environments[%d]" % (ppre, k)
                if not isinstance(ve, dict):
                    errs.append("%s: must be an object" % vpre)
                    continue
                if _check_str(ve, "version", vpre, errs):
                    if version_set is not None and \
                            ve["version"] not in version_set:
                        errs.append("%s.version: '%s' is not in the "
                                    "environment's versions list"
                                    % (vpre, ve["version"]))
                _check_str(ve, "name", vpre, errs)


def _validate_config_body(cf):
    data = cf.data
    errs = cf.errors

    # 2. version
    version = data.get("version")
    if not _is_str(version):
        errs.append("version: must be a string")
    elif version != "1":
        errs.append("unsupported version '%s'" % version)

    # 3. schema
    schema = data.get("schema", _MISSING)
    if schema is _MISSING:
        errs.append("schema: required")
    elif not _is_str(schema):
        errs.append("schema: must be a string")
    elif schema not in SCHEMAS:
        errs.append("unknown schema '%s'" % schema)

    if schema == "preferences":
        validate_preferences(data, errs)
        return
    if schema == "dock":
        validate_dock(data, errs)
        return
    if schema == "environments":
        validate_environments(data, errs)
        return
    if schema == "manifest":
        validate_manifest(data, errs)
        return

    # 4. os
    os_cfg = data.get("os", _MISSING)
    os_ok = False
    if os_cfg is not _MISSING:
        if not isinstance(os_cfg, dict):
            errs.append("os: must be an object")
        else:
            os_ok = True
    if os_ok:
        # 5. os.name
        name = os_cfg.get("name", _MISSING)
        if name is _MISSING:
            errs.append("os.name: required")
        elif not _is_str(name):
            errs.append("os.name: must be a string")
        elif name not in OS_NAMES:
            errs.append("os.name: unsupported value '%s' (expected one of: %s)"
                        % (name, ", ".join(OS_NAMES)))

        # 6. os.package_manager
        pm = os_cfg.get("package_manager", _MISSING)
        needs_pm = "packages" in os_cfg or "applications" in os_cfg
        if pm is _MISSING:
            if needs_pm:
                errs.append("os.package_manager: required when packages or "
                            "applications are present")
        elif not _is_str(pm):
            errs.append("os.package_manager: must be a string")
        elif pm not in PACKAGE_MANAGERS:
            errs.append("os.package_manager: unsupported value '%s' "
                        "(expected one of: %s)"
                        % (pm, ", ".join(PACKAGE_MANAGERS)))

        # 7/8. packages, applications
        for key in ("packages", "applications"):
            items = os_cfg.get(key, _MISSING)
            if items is _MISSING:
                continue
            if not isinstance(items, list):
                errs.append("os.%s: must be a list" % key)
                continue
            for i, item in enumerate(items):
                if not _is_str(item):
                    errs.append("os.%s[%d]: must be a string" % (key, i))
                elif not item.strip():
                    errs.append("os.%s[%d]: must not be empty" % (key, i))

    # 9. actions
    actions = data.get("actions", _MISSING)
    if actions is _MISSING:
        return
    if not isinstance(actions, list):
        errs.append("actions: must be a list")
        return
    objs = []
    for i, act in enumerate(actions):
        if not isinstance(act, dict):
            errs.append("actions[%d]: must be an object" % i)
        else:
            objs.append((i, act))

    # 10. type
    for i, act in objs:
        t = act.get("type", _MISSING)
        if t is _MISSING:
            errs.append("actions[%d].type: required" % i)
        elif not _is_str(t):
            errs.append("actions[%d].type: must be a string" % i)
        elif t not in ACTION_TYPES:
            errs.append("actions[%d].type: unknown action type '%s'" % (i, t))

    # 11. source
    for i, act in objs:
        s = act.get("source", _MISSING)
        if s is _MISSING:
            errs.append("actions[%d].source: required" % i)
        elif not _is_str(s):
            errs.append("actions[%d].source: must be a string" % i)
        elif not s.strip():
            errs.append("actions[%d].source: must not be empty" % i)
        elif s != "*" and s.startswith("/"):
            errs.append("actions[%d].source: must be relative to the module "
                        "directory" % i)

    # 12. destination
    for i, act in objs:
        t = act.get("type")
        d = act.get("destination", _MISSING)
        if d is _MISSING:
            if t in ("link", "copy"):
                errs.append("actions[%d].destination: required" % i)
            continue
        if not _is_str(d):
            errs.append("actions[%d].destination: must be a string" % i)
            continue
        if not (d.startswith("/") or d.startswith("~")):
            errs.append("actions[%d].destination: must be an absolute path "
                        "or start with '~'" % i)
            continue
        if act.get("source") == "*" and t != "run" and not d.endswith("/"):
            errs.append("actions[%d].destination: must end with '/' for "
                        "wildcard source" % i)

    # 13. hidden / elevated
    for i, act in objs:
        for key in ("hidden", "elevated"):
            if key in act and not isinstance(act[key], bool):
                errs.append("actions[%d].%s: must be a boolean" % (i, key))


def validate_preferences(data, errs):
    prefs = data.get("preferences", _MISSING)
    if prefs is _MISSING:
        errs.append("preferences: required")
        return
    if not isinstance(prefs, list):
        errs.append("preferences: must be a list")
        return
    for i, p in enumerate(prefs):
        pre = "preferences[%d]" % i
        if not isinstance(p, dict):
            errs.append("%s: must be an object" % pre)
            continue
        for key in ("name", "domain", "key", "value", "value_type",
                    "apply_command"):
            v = p.get(key, _MISSING)
            if v is _MISSING:
                errs.append("%s.%s: required" % (pre, key))
            elif key == "value_type":
                if not _is_str(v) or v not in VALUE_TYPES:
                    errs.append("%s.value_type: must be 'bool', 'int', "
                                "'string', or 'float', got '%s'"
                                % (pre, _repr(v)))
            elif key != "value":
                if not _is_str(v):
                    errs.append("%s.%s: must be a string" % (pre, key))
                elif not v.strip():
                    errs.append("%s.%s: must not be empty" % (pre, key))
        for key in ("check_command", "expected_state"):
            if key in p and not _is_str(p[key]):
                errs.append("%s.%s: must be a string" % (pre, key))
        vers_ok = True
        for key in ("min_version", "max_version"):
            if key in p:
                v = p[key]
                if not _is_str(v) or v not in OS_VERSIONS:
                    errs.append("%s.%s: unknown version '%s'"
                                % (pre, key, _repr(v)))
                    vers_ok = False
        if vers_ok and "min_version" in p and "max_version" in p:
            if OS_VERSIONS.index(p["min_version"]) > \
                    OS_VERSIONS.index(p["max_version"]):
                errs.append("%s: min_version '%s' is later than "
                            "max_version '%s'"
                            % (pre, p["min_version"], p["max_version"]))
        if "enabled" in p and not isinstance(p["enabled"], bool):
            errs.append("%s.enabled: must be a boolean" % pre)


def validate_manifest(data, errs):
    profiles = data.get("profiles", _MISSING)
    if profiles is _MISSING:
        errs.append("profiles: required")
        return
    if not isinstance(profiles, dict):
        errs.append("profiles: must be an object")
        return
    if not profiles:
        errs.append("profiles: must not be empty")
        return
    for name, prof in profiles.items():
        pre = "profiles.%s" % name
        if not isinstance(prof, dict):
            errs.append("%s: must be an object" % pre)
            continue
        mods = prof.get("modules", _MISSING)
        if mods is _MISSING:
            errs.append("%s.modules: required" % pre)
        elif not isinstance(mods, list):
            errs.append("%s.modules: must be a list" % pre)
        elif not mods:
            errs.append("%s.modules: must not be empty" % pre)
        else:
            for i, m in enumerate(mods):
                if not _is_str(m):
                    errs.append("%s.modules[%d]: must be a string" % (pre, i))
                elif not m.strip():
                    errs.append("%s.modules[%d]: must not be empty" % (pre, i))
        ext = prof.get("extends", _MISSING)
        if ext is _MISSING or ext is None:
            continue
        if not _is_str(ext):
            errs.append("%s.extends: must be a string" % pre)
        elif ext not in profiles:
            errs.append("%s.extends: unknown profile '%s'" % (pre, ext))


def validate_dock(data, errs):
    if data.get("os") != "macos":
        errs.append("dock: 'os' is required and must be 'macos'")
    items = data.get("items", _MISSING)
    if items is _MISSING:
        errs.append("items: required")
    elif not isinstance(items, list):
        errs.append("items: must be a list")
    elif not items:
        errs.append("items: must not be empty")
    else:
        for i, item in enumerate(items):
            if not _is_str(item):
                errs.append("items[%d]: must be a string" % i)
            elif not item.strip():
                errs.append("items[%d]: must not be empty" % i)


class Module:
    def __init__(self, name):
        self.name = name
        self.module_cf = None
        self.pref_cfs = []
        self.dock_cf = None
        self.env_cfs = []
        self.all_cfs = []


def validate_tree(root):
    configs = discover(root)
    for cf in configs:
        if cf.data is not None:
            validate_config(cf)

    # module assignment + 14. duplicate module schema
    seen = {}
    for cf in configs:
        if cf.data is None or cf.data.get("schema") != "module":
            continue
        d = cf.dir_rel
        if not d:
            continue  # root-level configs are not modules
        if d in seen:
            cf.errors.append("duplicate 'module' schema in '%s'" % d)
        else:
            seen[d] = cf
            cf.module = d

    # 15. multiple dock schemas
    docks = [cf for cf in configs
             if cf.data is not None and cf.data.get("schema") == "dock"]
    if len(docks) > 1:
        for cf in docks:
            cf.errors.append(
                "multiple 'dock' schemas found \u2014 only one is allowed")

    # manifest placement / uniqueness
    manifests = [cf for cf in configs
                 if cf.data is not None and cf.data.get("schema") == "manifest"]
    root_manifests = []
    for cf in manifests:
        if cf.dir_rel:
            cf.errors.append("manifest schema must be in the root directory, "
                             "found in '%s'" % cf.dir_rel)
        else:
            root_manifests.append(cf)
    if len(root_manifests) > 1:
        for cf in root_manifests:
            cf.errors.append(
                "multiple 'manifest' schemas found \u2014 only one is allowed")

    modules = {}
    for d, cf in seen.items():
        modules.setdefault(d, Module(d)).module_cf = cf
    for cf in configs:
        if cf.data is None or not cf.dir_rel:
            continue
        sch = cf.data.get("schema")
        if sch == "preferences":
            modules.setdefault(cf.dir_rel, Module(cf.dir_rel)) \
                .pref_cfs.append(cf)
        elif sch == "dock":
            modules.setdefault(cf.dir_rel, Module(cf.dir_rel)).dock_cf = cf
        elif sch == "environments":
            modules.setdefault(cf.dir_rel, Module(cf.dir_rel)) \
                .env_cfs.append(cf)
    for cf in configs:
        if cf.data is None or not cf.dir_rel:
            continue
        if cf.data.get("schema") == "manifest":
            continue
        if cf.dir_rel in modules:
            modules[cf.dir_rel].all_cfs.append(cf)

    files = []
    all_valid = True
    for cf in configs:
        entry = {"path": cf.rel, "valid": not cf.errors}
        if cf.errors:
            entry["errors"] = list(cf.errors)
            all_valid = False
        files.append(entry)
    payload = {"valid": all_valid, "files": files}
    return payload, configs, modules


# ----------------------------------------------------------------- profiles

def find_manifest(configs):
    for cf in configs:
        if cf.data is not None and not cf.dir_rel and \
                cf.data.get("schema") == "manifest":
            return cf
    return None


def _rotate_cycle(cyc):
    ring = cyc[:-1]
    i = ring.index(min(ring))
    ring = ring[i:] + ring[:i]
    return ring + [ring[0]]


def resolve_profile(profiles, name):
    """Return ordered, deduplicated module list for profile `name`."""
    chain = []
    index = {}
    cur = name
    while cur is not None:
        if cur in index:
            raise DependencyError({
                "error": "circular_inheritance",
                "cycle": _rotate_cycle(chain[index[cur]:] + [cur])})
        index[cur] = len(chain)
        chain.append(cur)
        ext = profiles[cur].get("extends")
        cur = ext if ext else None
    out = []
    seen = set()
    for prof in reversed(chain):
        for m in profiles[prof].get("modules") or []:
            if m not in seen:
                seen.add(m)
                out.append(m)
    return out


def check_profile(profiles, name, modules):
    resolved = resolve_profile(profiles, name)
    missing = sorted(m for m in resolved if m not in modules)
    if missing:
        raise DependencyError({"error": "invalid_profile", "profile": name,
                               "missing_modules": missing})
    return resolved


def list_profiles(root):
    payload, configs, modules = validate_tree(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    mf = find_manifest(configs)
    if mf is None:
        return {"profiles": []}
    profiles = mf.data["profiles"]
    resolved = {}
    for name in sorted(profiles):
        resolved[name] = resolve_profile(profiles, name)
    for name in sorted(profiles):
        check_profile(profiles, name, modules)
    return {"profiles": [{"name": n, "modules": sorted(resolved[n])}
                         for n in sorted(profiles)]}


# ----------------------------------------------------------------- planning

class PlanError(Exception):
    def __init__(self, kind, details):
        super().__init__(details)
        self.kind = kind
        self.details = details


def _expand_home(path):
    if path.startswith("~"):
        home = os.environ.get("HOME") or os.path.expanduser("~")
        rest = path[1:]
        if rest and not rest.startswith("/"):
            rest = "/" + rest
        return home.rstrip("/") + rest if rest else home
    return path


def _hide(dest):
    head, tail = os.path.split(dest)
    if tail and not tail.startswith("."):
        tail = "." + tail
    return os.path.join(head, tail) if head else tail


def _wildcard_files(mod_dir):
    out = []
    for name in sorted(os.listdir(mod_dir)):
        full = os.path.join(mod_dir, name)
        if os.path.isdir(full):
            continue
        if name.startswith("."):
            continue
        if name.lower().endswith(CONFIG_EXTS):
            continue
        out.append(name)
    return out


def _version_ok(pref, os_version):
    if os_version is None:
        return True
    idx = OS_VERSIONS.index(os_version)
    lo = OS_VERSIONS.index(pref.get("min_version") or OS_VERSIONS[0])
    hi = OS_VERSIONS.index(pref.get("max_version") or OS_VERSIONS[-1])
    return lo <= idx <= hi


def plan_preferences(pref_cfs, os_version):
    actions = []
    for cf in pref_cfs:
        for p in cf.data.get("preferences") or []:
            if p.get("enabled", True) is False:
                continue
            if not _version_ok(p, os_version):
                continue
            item = {"type": "set_preference"}
            for key in ("name", "domain", "key", "value", "value_type",
                        "apply_command"):
                item[key] = p[key]
            if "check_command" in p:
                item["check_command"] = p["check_command"]
                if "expected_state" in p:
                    item["expected_state"] = p["expected_state"]
            actions.append(item)
    return actions


def plan_environments(env_cfs):
    actions = []
    for cf in env_cfs:
        for env in cf.data.get("environments") or []:
            lang = env["language"]
            mgr = env["manager"]["name"]
            plugins = env["manager"].get("plugins") or []
            for v in env["versions"]:
                actions.append({"type": "install_runtime", "language": lang,
                                "version": v, "manager": mgr})
            for plug in plugins:
                actions.append({"type": "install_plugin", "manager": mgr,
                                "plugin": plug["name"]})
            for plug in plugins:
                for ve in plug.get("virtual_environments") or []:
                    actions.append({"type": "create_virtual_env",
                                    "language": lang, "manager": mgr,
                                    "plugin": plug["name"],
                                    "version": ve["version"],
                                    "name": ve["name"]})
    return actions


def module_deps(mod):
    deps = set()
    for cf in mod.all_cfs:
        for d in cf.data.get("depends_on") or []:
            deps.add(d)
    return deps


def order_modules(entries, deps, rank=None):
    """Topologically order entries (dict name->entry); deps name->set."""
    names = sorted(entries)
    if rank is None:
        key = lambda n: n  # noqa: E731
    else:
        key = lambda n: (rank.get(n, len(rank)), n)  # noqa: E731
    for n in names:
        for d in sorted(deps[n]):
            if d not in entries:
                raise DependencyError({"error": "missing_dependency",
                                       "module": n, "missing": d})
    indeg = {n: len(deps[n]) for n in names}
    rdeps = {n: [] for n in names}
    for n in names:
        for d in deps[n]:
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
        raise DependencyError({"error": "circular_dependency",
                               "cycle": _find_cycle(remaining, deps)})
    return [entries[n] for n in order]


def _find_cycle(nodes, deps):
    # every remaining node has at least one dependency among remaining nodes
    start = min(nodes)
    path = [start]
    index = {start: 0}
    cur = start
    while True:
        nxt = min(d for d in deps[cur] if d in nodes)
        if nxt in index:
            return path[index[nxt]:] + [nxt]
        index[nxt] = len(path)
        path.append(nxt)
        cur = nxt


class DependencyError(Exception):
    def __init__(self, payload):
        super().__init__(payload.get("error"))
        self.payload = payload


def plan_module(name, data, mod_dir):
    actions = []
    if data is None:
        return {"name": name, "actions": actions}
    os_cfg = data.get("os") or {}
    pm = os_cfg.get("package_manager")
    for pkg in sorted(os_cfg.get("packages") or []):
        actions.append({"type": "install_package", "manager": pm,
                        "package": pkg})
    for app in sorted(os_cfg.get("applications") or []):
        actions.append({"type": "install_application", "manager": pm,
                        "application": app})

    for act in data.get("actions") or []:
        t = act["type"]
        src = act["source"]
        hidden = act.get("hidden", False)
        elevated = act.get("elevated", False)
        dest = act.get("destination")

        if src == "*":
            pairs = []
            for fname in _wildcard_files(mod_dir):
                d = None
                if t != "run" and dest is not None:
                    d = _expand_home(dest) + fname
                pairs.append((os.path.join(mod_dir, fname), d))
        else:
            src_abs = os.path.normpath(os.path.join(mod_dir, src))
            if not os.path.exists(src_abs):
                raise PlanError(
                    "file_not_found",
                    "module '%s': missing source file '%s'" % (name, src))
            d = None
            if t != "run":
                d = _expand_home(dest)
                if d.endswith("/"):
                    d = d + os.path.basename(src_abs)
            pairs = [(src_abs, d)]

        for s, d in pairs:
            item = {"type": t, "source": s}
            if t != "run":
                if hidden:
                    d = _hide(d)
                item["destination"] = d
            item["elevated"] = elevated
            actions.append(item)
    return {"name": name, "actions": actions}


def build_plan(root, os_filter=None, module_filter=None, os_version=None,
               profile=None):
    if os_version is not None and os_version not in OS_VERSIONS:
        raise PlanError("unknown_os_version",
                        "unknown version '%s'" % os_version)
    payload, configs, modules = validate_tree(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    if not configs:
        raise PlanError("no_configs", "no rig config files found in '%s'" % root)

    rank = None
    wanted = set(module_filter) if module_filter else None
    if profile is not None:
        mf = find_manifest(configs)
        if mf is None:
            raise PlanError("no_manifest",
                            "no manifest found but --profile was specified")
        profiles = mf.data["profiles"]
        if profile not in profiles:
            raise PlanError("unknown_profile",
                            "unknown profile '%s'" % profile)
        resolved = check_profile(profiles, profile, modules)
        if wanted is not None:
            resolved = [m for m in resolved if m in wanted]
        # auto-include dependencies (transitively)
        selected = list(resolved)
        seen = set(selected)
        i = 0
        while i < len(selected):
            mod = modules.get(selected[i])
            i += 1
            if mod is None:
                continue
            for d in sorted(module_deps(mod)):
                if d not in seen and d in modules:
                    seen.add(d)
                    selected.append(d)
        wanted = seen
        rank = {n: i for i, n in enumerate(selected)}

    root_abs = os.path.abspath(root)
    out = {}
    deps = {}
    for name in sorted(modules):
        mod = modules[name]
        if wanted is not None and name not in wanted:
            continue
        cf = mod.module_cf
        if cf is not None:
            mod_os = cf.data.get("os")
            if os_filter is not None and mod_os is not None:
                if mod_os.get("name") != os_filter:
                    continue
        dock_ok = mod.dock_cf is not None and (
            os_filter is None or os_filter == mod.dock_cf.data.get("os"))
        if cf is None and not mod.pref_cfs and not dock_ok \
                and not mod.env_cfs:
            continue
        mod_dir = os.path.join(root_abs, *name.split("/"))
        entry = plan_module(name, cf.data if cf else None, mod_dir)
        entry["actions"].extend(plan_preferences(mod.pref_cfs, os_version))
        if dock_ok:
            entry["actions"].append({
                "type": "configure_dock",
                "items": list(mod.dock_cf.data["items"])})
        entry["actions"].extend(plan_environments(mod.env_cfs))
        out[name] = entry
        deps[name] = module_deps(mod)
    ordered = order_modules(out, deps, rank)
    check_conflicts(ordered)
    return {"modules": ordered}


def check_conflicts(modules):
    by_dest = {}
    for mod in modules:
        for act in mod["actions"]:
            if act["type"] not in ("link", "copy"):
                continue
            dest = os.path.normpath(act["destination"])
            by_dest.setdefault(dest, []).append(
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


class ConflictError(Exception):
    def __init__(self, conflicts):
        super().__init__("conflict")
        self.conflicts = conflicts


# -------------------------------------------------------------------- build
INSTALLER_NAME = "install.sh"


def _q(s):
    return shlex.quote(str(s))


def select_build_profiles(root, profile):
    """Validate the tree and return the list of profile names to build
    (None meaning the implicit 'default' package)."""
    payload, configs, modules = validate_tree(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    if not configs:
        raise PlanError("no_configs", "no rig config files found in '%s'" % root)
    mf = find_manifest(configs)
    if profile is not None:
        if mf is None:
            raise PlanError("no_manifest",
                            "no manifest found but --profile was specified")
        profiles = mf.data["profiles"]
        if profile not in profiles:
            raise PlanError("unknown_profile",
                            "unknown profile '%s'" % profile)
        check_profile(profiles, profile, modules)
        return [profile]
    if mf is None:
        return [None]
    profiles = mf.data["profiles"]
    extended = set()
    for prof in profiles.values():
        ext = prof.get("extends") if isinstance(prof, dict) else None
        if ext:
            extended.add(ext)
    leaves = sorted(n for n in profiles if n not in extended)
    if not leaves:
        # only possible with inheritance cycles
        for name in sorted(profiles):
            resolve_profile(profiles, name)
    for name in leaves:
        check_profile(profiles, name, modules)
    return leaves


def _packaged_rel(root_abs, mod_name, src_abs):
    rel = os.path.relpath(src_abs, root_abs).replace(os.sep, "/")
    if rel == ".." or rel.startswith("../"):
        rel = mod_name + "/" + os.path.basename(src_abs)
    return rel


def _sudo(elevated):
    return "$SUDO " if elevated else ""


def _pkg_cmd(mgr, name, app=False):
    if mgr == "brew":
        return "brew install %s%s" % ("--cask " if app else "", _q(name))
    if mgr == "apt":
        return ("$SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y %s"
                % _q(name))
    if mgr == "yum":
        return "$SUDO yum install -y %s" % _q(name)
    return "%s install %s" % (_q(mgr), _q(name))


def _dock_cmds(items):
    lines = ["defaults write com.apple.dock persistent-apps -array"]
    for item in items:
        path = item
        if not path.startswith("/") and not path.startswith("~"):
            if not path.endswith(".app"):
                path = path + ".app"
            path = "/Applications/" + path
        tile = ("<dict><key>tile-data</key><dict><key>file-data</key><dict>"
                "<key>_CFURLString</key><string>%s</string>"
                "<key>_CFURLStringType</key><integer>0</integer>"
                "</dict></dict></dict>" % path)
        lines.append("defaults write com.apple.dock persistent-apps "
                     "-array-add %s" % _q(tile))
    lines.append("killall Dock >/dev/null 2>&1 || true")
    return lines


def _runtime_cmds(mgr, lang, version):
    if mgr in ("pyenv", "rbenv", "nodenv", "goenv", "jenv_install"):
        return ["%s install -s %s" % (mgr, _q(version))]
    if mgr == "asdf":
        return ["asdf plugin add %s >/dev/null 2>&1 || true" % _q(lang),
                "asdf install %s %s" % (_q(lang), _q(version))]
    if mgr == "mise":
        return ["mise install %s@%s" % (_q(lang), _q(version))]
    if mgr == "nvm":
        return ['[ -s "${NVM_DIR:-$HOME/.nvm}/nvm.sh" ] && '
                '. "${NVM_DIR:-$HOME/.nvm}/nvm.sh"',
                "nvm install %s" % _q(version)]
    if mgr == "sdkman" or mgr == "sdk":
        return ['[ -s "${SDKMAN_DIR:-$HOME/.sdkman}/bin/sdkman-init.sh" ] && '
                '. "${SDKMAN_DIR:-$HOME/.sdkman}/bin/sdkman-init.sh"',
                "sdk install %s %s" % (_q(lang), _q(version))]
    return ["%s install %s" % (_q(mgr), _q(version))]


def _plugin_cmds(mgr, plugin):
    if mgr in ("pyenv", "rbenv", "nodenv", "goenv"):
        org = {"pyenv": "pyenv", "rbenv": "rbenv", "nodenv": "nodenv",
               "goenv": "go-nv"}[mgr]
        url = "https://github.com/%s/%s.git" % (org, plugin)
        return ['_root="$(%s root)"' % mgr,
                'if [ ! -d "$_root/plugins/%s" ]; then '
                'mkdir -p "$_root/plugins" && git clone %s "$_root/plugins/%s"; '
                'fi' % (plugin, _q(url), plugin)]
    if mgr == "asdf":
        name = plugin[5:] if plugin.startswith("asdf-") else plugin
        return ["asdf plugin add %s >/dev/null 2>&1 || "
                "asdf plugin list | grep -qx %s" % (_q(name), _q(name))]
    return ["%s plugin add %s" % (_q(mgr), _q(plugin))]


def _venv_cmds(mgr, plugin, version, name):
    if mgr == "pyenv":
        return ["if ! pyenv versions --bare | grep -qx %s; then "
                "pyenv virtualenv %s %s; fi" % (_q(name), _q(version), _q(name))]
    if mgr == "asdf":
        sub = plugin[5:] if plugin.startswith("asdf-") else plugin
        return ["asdf %s create %s %s" % (_q(sub), _q(version), _q(name))]
    return ["%s virtualenv %s %s" % (_q(mgr), _q(version), _q(name))]


def _action_script(act, src_rel):
    """Return (dry_run_line, [shell command lines])."""
    t = act["type"]
    if t == "install_package":
        return ("install_package %s %s" % (act["manager"], act["package"]),
                [_pkg_cmd(act["manager"], act["package"])])
    if t == "install_application":
        return ("install_application %s %s"
                % (act["manager"], act["application"]),
                [_pkg_cmd(act["manager"], act["application"], app=True)])
    if t in ("link", "copy"):
        dest = act["destination"]
        sudo = _sudo(act.get("elevated"))
        src = '"$SCRIPT_DIR"/%s' % _q(src_rel)
        cmds = ['%smkdir -p "$(dirname %s)"' % (sudo, _q(dest))]
        if t == "link":
            cmds.append("%sln -sfn %s %s" % (sudo, src, _q(dest)))
        else:
            cmds.append("if [ -L %s ]; then %srm -f %s; fi"
                        % (_q(dest), sudo, _q(dest)))
            cmds.append("%scp -Rf %s %s" % (sudo, src, _q(dest)))
        return ("%s %s %s" % (t, src_rel, dest), cmds)
    if t == "run":
        sudo = _sudo(act.get("elevated"))
        src = '"$SCRIPT_DIR"/%s' % _q(src_rel)
        return ("run %s" % src_rel,
                ["if [ -x %s ]; then %s%s; else %sbash %s; fi"
                 % (src, sudo, src, sudo, src)])
    if t == "set_preference":
        apply_cmd = "bash -c %s" % _q(act["apply_command"])
        if "check_command" in act and "expected_state" in act:
            cmds = ["_current=\"$(bash -c %s 2>/dev/null || true)\""
                    % _q(act["check_command"]),
                    "if [ \"$_current\" != %s ]; then %s; fi"
                    % (_q(act["expected_state"]), apply_cmd)]
        else:
            cmds = [apply_cmd]
        return ("set_preference %s" % act["name"], cmds)
    if t == "configure_dock":
        return ("configure_dock %d items" % len(act["items"]),
                _dock_cmds(act["items"]))
    if t == "install_runtime":
        return ("install_runtime %s %s %s"
                % (act["manager"], act["language"], act["version"]),
                _runtime_cmds(act["manager"], act["language"],
                              act["version"]))
    if t == "install_plugin":
        return ("install_plugin %s %s" % (act["manager"], act["plugin"]),
                _plugin_cmds(act["manager"], act["plugin"]))
    if t == "create_virtual_env":
        return ("create_virtual_env %s %s %s"
                % (act["manager"], act["plugin"], act["name"]),
                _venv_cmds(act["manager"], act["plugin"], act["version"],
                           act["name"]))
    raise ValueError("unknown action type %r" % t)


def render_installer(entries, profile, os_name):
    """entries: list of (action, packaged_rel_or_None)."""
    dry = []
    body = []
    for i, (act, rel) in enumerate(entries):
        line, cmds = _action_script(act, rel)
        dry.append("  printf '%%s\\n' %s" % _q("[rig] " + line))
        body.append("# action %d: %s" % (i + 1, line.replace("\n", " ")))
        body.extend(cmds)
        body.append("")
    out = [
        "#!/usr/bin/env bash",
        "# Generated by rig build (profile: %s, os: %s)" % (profile, os_name),
        "set -e",
        "",
        "DRY_RUN=0",
        'for _arg in "$@"; do',
        '  case "$_arg" in',
        "    --dry-run) DRY_RUN=1 ;;",
        "  esac",
        "done",
        "",
        'SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"',
        'cd "$SCRIPT_DIR"',
        "",
        'if [ "$DRY_RUN" = 1 ]; then',
        "  :",
    ]
    out.extend(dry)
    out.extend([
        "  exit 0",
        "fi",
        "",
        'SUDO=""',
        'if [ "$(id -u)" -ne 0 ]; then SUDO="sudo"; fi',
        "",
    ])
    out.extend(body)
    out.append("exit 0")
    return "\n".join(out) + "\n"


def _write_package(root_abs, plan, pkg_dir, profile, os_name):
    if os.path.lexists(pkg_dir):
        if os.path.isdir(pkg_dir) and not os.path.islink(pkg_dir):
            shutil.rmtree(pkg_dir)
        else:
            os.remove(pkg_dir)
    os.makedirs(pkg_dir)
    entries = []
    copied = set()
    for mod in plan["modules"]:
        for act in mod["actions"]:
            rel = None
            if act["type"] in ("link", "copy", "run"):
                src_abs = act["source"]
                rel = _packaged_rel(root_abs, mod["name"], src_abs)
                if rel not in copied:
                    copied.add(rel)
                    target = os.path.join(pkg_dir, *rel.split("/"))
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    if os.path.isdir(src_abs):
                        shutil.copytree(src_abs, target, symlinks=True)
                    else:
                        shutil.copy2(src_abs, target)
            entries.append((act, rel))
    inst = os.path.join(pkg_dir, INSTALLER_NAME)
    with open(inst, "w", encoding="utf-8") as fh:
        fh.write(render_installer(entries, profile, os_name))
    os.chmod(inst, 0o755)


def _write_archive(pkg_dir, archive):
    if os.path.lexists(archive):
        if os.path.isdir(archive) and not os.path.islink(archive):
            shutil.rmtree(archive)
        else:
            os.remove(archive)
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(pkg_dir, arcname=os.path.basename(pkg_dir))


def _safe_name(s):
    return "".join(c if (c.isalnum() or c in "-_.") else "_" for c in s)


def run_build(args):
    root = args.dir
    names = select_build_profiles(root, args.profile)
    plans = []
    for name in names:
        plan = build_plan(root, args.os_name, None, args.os_version, name)
        plans.append((name if name is not None else "default", plan))
    plans.sort(key=lambda p: p[0])

    output = args.output if args.output is not None else "build"
    output = os.path.normpath(output)
    os.makedirs(output, exist_ok=True)
    root_abs = os.path.abspath(root)
    packages = []
    for prof, plan in plans:
        base = "%s-%s" % (_safe_name(prof), _safe_name(args.os_name))
        pkg_dir = os.path.join(output, base)
        _write_package(root_abs, plan, pkg_dir, prof, args.os_name)
        entry = {"profile": prof, "os": args.os_name, "directory": pkg_dir,
                 "modules": [m["name"] for m in plan["modules"]]}
        if args.release:
            archive = pkg_dir + ".tar.gz"
            _write_archive(pkg_dir, archive)
            entry["archive"] = archive
        packages.append(entry)
    return {"packages": packages}

# ---------------------------------------------------------------------- CLI

def _emit(obj, stream=sys.stdout):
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
    p_plan.add_argument("--module", dest="modules", action="extend",
                        nargs="+", default=None)
    p_plan.add_argument("--os-version", dest="os_version", default=None)
    p_plan.add_argument("--profile", dest="profile", default=None)
    p_lp = sub.add_parser("list-profiles")
    p_lp.add_argument("dir")
    p_b = sub.add_parser("build")
    p_b.add_argument("dir")
    p_b.add_argument("--os", dest="os_name", default=None)
    p_b.add_argument("--os-version", dest="os_version", default=None)
    p_b.add_argument("--profile", dest="profile", default=None)
    p_b.add_argument("--output", dest="output", default=None)
    p_b.add_argument("--release", action="store_true", default=False)
    args = parser.parse_args(argv)

    if args.command == "build" and not args.os_name:
        _emit({"error": "missing_flag",
               "details": "--os is required for build"}, sys.stderr)
        return 1

    if args.command == "validate":
        payload, _, _ = validate_tree(args.dir)
        _emit(payload)
        return 0 if payload["valid"] else 1

    try:
        if args.command == "list-profiles":
            plan = list_profiles(args.dir)
        elif args.command == "build":
            plan = run_build(args)
        else:
            plan = build_plan(args.dir, args.os_name, args.modules,
                              args.os_version, args.profile)
    except DependencyError as exc:
        _emit(exc.payload, sys.stderr)
        return 1
    except ConflictError as exc:
        _emit({"error": "conflict", "conflicts": exc.conflicts}, sys.stderr)
        return 1
    except PlanError as exc:
        _emit({"error": exc.kind, "details": exc.details}, sys.stderr)
        return 1
    _emit(plan)
    return 0


if __name__ == "__main__":
    sys.exit(main())
