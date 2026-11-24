#!/usr/bin/env python3
"""rig: dry-run system provisioning planner."""

import argparse
import json
import os
import re
import sys

try:  # pragma: no cover - depends on environment
    import yaml as _pyyaml
except Exception:  # pragma: no cover
    _pyyaml = None

CONFIG_EXTS = (".yaml", ".yml", ".json")
OS_NAMES = ("macos", "linux")
PACKAGE_MANAGERS = ("brew", "apt", "yum")
ACTION_TYPES = ("link", "copy", "run")
SCHEMAS = ("module", "preferences", "dock", "environments", "manifest")
VALUE_TYPES = ("bool", "int", "string", "float")
OS_VERSIONS = (
    "yosemite", "el_capitan", "sierra", "high_sierra", "mojave",
    "catalina", "big_sur", "monterey", "ventura", "sonoma",
)
MULTI_DOCK_ERROR = "multiple 'dock' schemas found \u2014 only one is allowed"
MULTI_MANIFEST_ERROR = "multiple 'manifest' schemas found \u2014 only one is allowed"


class ParseError(Exception):
    pass


# ---------------------------------------------------------------------------
# Minimal YAML fallback (used only when PyYAML is unavailable)
# ---------------------------------------------------------------------------

_INT_RE = re.compile(r"^[-+]?\d+$")
_FLOAT_RE = re.compile(r"^[-+]?(\d+\.\d*|\.\d+|\d+(\.\d*)?[eE][-+]?\d+)$")


def _strip_comment(text):
    quote = None
    i = 0
    while i < len(text):
        c = text[i]
        if quote:
            if c == "\\" and quote == '"':
                i += 2
                continue
            if c == quote:
                quote = None
        elif c in "\"'" and (i == 0 or text[i - 1] in " \t:-[{,"):
            quote = c
        elif c == "#" and (i == 0 or text[i - 1] in " \t"):
            return text[:i].rstrip()
        i += 1
    return text.rstrip()


def _split_flow(body):
    items, depth, quote, cur = [], 0, None, ""
    for c in body:
        if quote:
            cur += c
            if c == quote:
                quote = None
            continue
        if c in "\"'":
            quote = c
        elif c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
        if c == "," and depth == 0:
            items.append(cur.strip())
            cur = ""
        else:
            cur += c
    if quote or depth:
        raise ParseError("unterminated flow collection")
    if cur.strip():
        items.append(cur.strip())
    return items


def _scalar(text):
    t = text.strip()
    if t == "":
        return None
    if t[0] == '"':
        if len(t) < 2 or not t.endswith('"'):
            raise ParseError("unterminated double-quoted string")
        try:
            return json.loads(t)
        except ValueError as e:
            raise ParseError("invalid double-quoted string: %s" % e)
    if t[0] == "'":
        if len(t) < 2 or not t.endswith("'"):
            raise ParseError("unterminated single-quoted string")
        return t[1:-1].replace("''", "'")
    if t[0] == "[":
        if not t.endswith("]"):
            raise ParseError("unterminated flow sequence")
        return [_scalar(x) for x in _split_flow(t[1:-1])]
    if t[0] == "{":
        if not t.endswith("}"):
            raise ParseError("unterminated flow mapping")
        out = {}
        for item in _split_flow(t[1:-1]):
            k, sep, v = item.partition(":")
            if not sep:
                raise ParseError("invalid flow mapping entry")
            out[_scalar(k)] = _scalar(v)
        return out
    if t[0] in "]}&*!|>%@`":
        raise ParseError("unsupported or invalid scalar %r" % t)
    low = t.lower()
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if low in ("null", "~"):
        return None
    if _INT_RE.match(t):
        return int(t)
    if _FLOAT_RE.match(t):
        return float(t)
    if ": " in t or t.endswith(":"):
        raise ParseError("mapping values are not allowed here")
    return t


def _split_key(content):
    """Return (key, rest) if content is a mapping entry, else None."""
    if content[:1] in ("{", "["):
        return None
    quote = None
    for i, c in enumerate(content):
        if quote:
            if c == quote:
                quote = None
            continue
        if c in "\"'" and i == 0:
            quote = c
        elif c == ":" and (i + 1 == len(content) or content[i + 1] in " \t"):
            return content[:i].strip(), content[i + 1:].strip()
    return None


def _mini_yaml(text):
    lines = []
    for n, raw in enumerate(text.splitlines(), 1):
        if "\t" in raw[: len(raw) - len(raw.lstrip())]:
            raise ParseError("line %d: tabs are not allowed for indentation" % n)
        stripped = _strip_comment(raw)
        if not stripped.strip() or stripped.strip() in ("---", "..."):
            continue
        indent = len(stripped) - len(stripped.lstrip(" "))
        lines.append([indent, stripped.strip(), n])

    def parse_block(i, indent):
        if lines[i][1] == "-" or lines[i][1].startswith("- "):
            return parse_list(i, indent)
        return parse_map(i, indent)

    def child(i, indent, allow_same_list=False):
        if i < len(lines):
            ni, nc, _ = lines[i]
            if ni > indent:
                return parse_block(i, ni)
            if allow_same_list and ni == indent and (nc == "-" or nc.startswith("- ")):
                return parse_list(i, ni)
        return None, i

    def parse_list(i, indent):
        out = []
        while i < len(lines) and lines[i][0] == indent:
            content = lines[i][1]
            if not (content == "-" or content.startswith("- ")):
                break
            rest = content[1:].lstrip(" ")
            if rest == "":
                val, i = child(i + 1, indent)
                out.append(val)
                continue
            col = indent + (len(content) - len(rest))
            if rest.startswith("- ") or _split_key(rest) is not None:
                lines[i] = [col, rest, lines[i][2]]
                val, i = parse_block(i, col)
                out.append(val)
                continue
            out.append(_scalar(rest))
            i += 1
        if i < len(lines) and lines[i][0] > indent:
            raise ParseError("line %d: bad indentation" % lines[i][2])
        return out, i

    def parse_map(i, indent):
        out = {}
        while i < len(lines) and lines[i][0] == indent:
            content, ln = lines[i][1], lines[i][2]
            if content == "-" or content.startswith("- "):
                break
            kv = _split_key(content)
            if kv is None:
                raise ParseError("line %d: expected a mapping entry" % ln)
            key, rest = kv
            key = _scalar(key) if key else None
            if rest == "":
                val, i = child(i + 1, indent, allow_same_list=True)
            else:
                val = _scalar(rest)
                i += 1
            out[key] = val
        if i < len(lines) and lines[i][0] > indent:
            raise ParseError("line %d: bad indentation" % lines[i][2])
        return out, i

    if not lines:
        return None
    if len(lines) == 1 and _split_key(lines[0][1]) is None and not lines[0][1].startswith("-"):
        return _scalar(lines[0][1])
    val, i = parse_block(0, lines[0][0])
    if i != len(lines):
        raise ParseError("line %d: unexpected content" % lines[i][2])
    return val


def load_file(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as e:
        raise ParseError(str(e))
    if path.endswith(".json"):
        try:
            return json.loads(text)
        except ValueError as e:
            raise ParseError(str(e))
    if _pyyaml is not None:
        try:
            return _pyyaml.safe_load(text)
        except _pyyaml.YAMLError as e:
            raise ParseError(" ".join(str(e).split()))
    if text.lstrip()[:1] in ("{", "["):
        try:
            return json.loads(text)
        except ValueError:
            pass
    return _mini_yaml(text)


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def discover(root):
    """Return sorted list of (relpath, data, parse_error)."""
    found = []
    if not os.path.isdir(root):
        return found
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in filenames:
            if not name.endswith(CONFIG_EXTS):
                continue
            full = os.path.join(dirpath, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            try:
                data = load_file(full)
            except ParseError as e:
                found.append((rel, None, "parse error: %s" % e))
                continue
            if isinstance(data, dict) and "version" in data:
                found.append((rel, data, None))
    found.sort(key=lambda t: t[0])
    return found


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def _is_nonempty_str(v):
    return isinstance(v, str) and v != ""


def _fmt(v):
    return v if isinstance(v, str) else json.dumps(v)


def validate_config(data):
    errors = _validate_schema(data)
    errors.extend(_validate_depends_on(data))
    return errors


def _validate_depends_on(data):
    if "depends_on" not in data:
        return []
    deps = data["depends_on"]
    if not isinstance(deps, list):
        return ["depends_on: must be a list"]
    errors = []
    for idx, d in enumerate(deps):
        if not _is_nonempty_str(d):
            errors.append("depends_on[%d]: must be a non-empty string" % idx)
    return errors


def _validate_schema(data):
    errors = []
    version = data.get("version")
    if not isinstance(version, str):
        errors.append("version: must be a string")
    elif version != "1":
        errors.append("unsupported version '%s'" % version)

    if "schema" not in data:
        errors.append("schema: required")
    elif not isinstance(data["schema"], str):
        errors.append("schema: must be a string")
    elif data["schema"] not in SCHEMAS:
        errors.append("schema: unrecognized schema '%s'" % data["schema"])
    elif data["schema"] == "preferences":
        errors.extend(_validate_preferences(data))
        return errors
    elif data["schema"] == "dock":
        errors.extend(_validate_dock(data))
        return errors
    elif data["schema"] == "environments":
        errors.extend(_validate_environments(data))
        return errors
    elif data["schema"] == "manifest":
        errors.extend(_validate_manifest(data))
        return errors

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
                errors.append("os.name: unsupported os '%s' (expected 'macos' or 'linux')" % osd["name"])

            needs_pm = "packages" in osd or "applications" in osd
            if "package_manager" in osd:
                pm = osd["package_manager"]
                if not isinstance(pm, str):
                    errors.append("os.package_manager: must be a string")
                elif pm not in PACKAGE_MANAGERS:
                    errors.append("os.package_manager: unsupported package manager '%s' (expected 'brew', 'apt' or 'yum')" % pm)
            elif needs_pm:
                errors.append("os.package_manager: required when packages or applications are present")

            for key in ("packages", "applications"):
                if key not in osd:
                    continue
                items = osd[key]
                if not isinstance(items, list):
                    errors.append("os.%s: must be a list" % key)
                    continue
                for idx, item in enumerate(items):
                    if not isinstance(item, str):
                        errors.append("os.%s[%d]: must be a string" % (key, idx))
                    elif item == "":
                        errors.append("os.%s[%d]: must be a non-empty string" % (key, idx))

    if "actions" in data:
        actions = data["actions"]
        if not isinstance(actions, list):
            errors.append("actions: must be a list")
        else:
            for idx, act in enumerate(actions):
                if not isinstance(act, dict):
                    errors.append("actions[%d]: must be an object" % idx)
                    continue
                errors.extend(_validate_action(idx, act))
    return errors


def _validate_preferences(data):
    errors = []
    if "preferences" not in data:
        return ["preferences: required"]
    prefs = data["preferences"]
    if not isinstance(prefs, list):
        return ["preferences: must be a list"]
    for idx, pref in enumerate(prefs):
        p = "preferences[%d]" % idx
        if not isinstance(pref, dict):
            errors.append("%s: must be an object" % p)
            continue
        for key in ("name", "domain", "key", "apply_command"):
            if key not in pref:
                errors.append("%s.%s: required" % (p, key))
            elif not _is_nonempty_str(pref[key]):
                errors.append("%s.%s: must be a non-empty string" % (p, key))
        if "value" not in pref:
            errors.append("%s.value: required" % p)
        if "value_type" not in pref:
            errors.append("%s.value_type: required" % p)
        elif pref["value_type"] not in VALUE_TYPES or not isinstance(pref["value_type"], str):
            errors.append("%s.value_type: must be 'bool', 'int', 'string', or 'float', got '%s'"
                          % (p, _fmt(pref["value_type"])))
        for key in ("check_command", "expected_state"):
            if key in pref and not isinstance(pref[key], str):
                errors.append("%s.%s: must be a string" % (p, key))
        if "enabled" in pref and not isinstance(pref["enabled"], bool):
            errors.append("%s.enabled: must be a boolean" % p)
        ok = True
        for key in ("min_version", "max_version"):
            if key in pref and pref[key] is not None:
                if not isinstance(pref[key], str) or pref[key] not in OS_VERSIONS:
                    errors.append("%s.%s: unknown version '%s'" % (p, key, _fmt(pref[key])))
                    ok = False
        if ok and pref.get("min_version") is not None and pref.get("max_version") is not None:
            if OS_VERSIONS.index(pref["min_version"]) > OS_VERSIONS.index(pref["max_version"]):
                errors.append("%s: min_version '%s' is later than max_version '%s'"
                              % (p, pref["min_version"], pref["max_version"]))
    return errors


def _validate_dock(data):
    errors = []
    if data.get("os") != "macos":
        errors.append("dock: 'os' is required and must be 'macos'")
    if "items" not in data:
        errors.append("items: required")
    else:
        items = data["items"]
        if not isinstance(items, list):
            errors.append("items: must be a list")
        elif not items:
            errors.append("items: must be a non-empty list")
        else:
            for idx, item in enumerate(items):
                if not isinstance(item, str) or item == "":
                    errors.append("items[%d]: must be a non-empty string" % idx)
    return errors


def _validate_environments(data):
    if "environments" not in data:
        return ["environments: required"]
    envs = data["environments"]
    if not isinstance(envs, list):
        return ["environments: must be a list"]
    if not envs:
        return ["environments: must be a non-empty list"]
    errors = []
    for i, env in enumerate(envs):
        p = "environments[%d]" % i
        if not isinstance(env, dict):
            errors.append("%s: must be an object" % p)
            continue
        if "language" not in env:
            errors.append("%s.language: required" % p)
        elif not _is_nonempty_str(env["language"]):
            errors.append("%s.language: must be a non-empty string" % p)
        versions = []
        if "versions" not in env:
            errors.append("%s.versions: required" % p)
        elif not isinstance(env["versions"], list):
            errors.append("%s.versions: must be a list" % p)
        elif not env["versions"]:
            errors.append("%s.versions: must be a non-empty list" % p)
        else:
            for j, v in enumerate(env["versions"]):
                if not _is_nonempty_str(v):
                    errors.append("%s.versions[%d]: must be a non-empty string" % (p, j))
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
        elif not _is_nonempty_str(mgr["name"]):
            errors.append("%s.manager.name: must be a non-empty string" % p)
        if "plugins" not in mgr or mgr["plugins"] is None:
            continue
        plugins = mgr["plugins"]
        if not isinstance(plugins, list):
            errors.append("%s.manager.plugins: must be a list" % p)
            continue
        for k, plug in enumerate(plugins):
            pp = "%s.manager.plugins[%d]" % (p, k)
            if not isinstance(plug, dict):
                errors.append("%s: must be an object" % pp)
                continue
            if "name" not in plug:
                errors.append("%s.name: required" % pp)
            elif not _is_nonempty_str(plug["name"]):
                errors.append("%s.name: must be a non-empty string" % pp)
            if "virtual_environments" not in plug or plug["virtual_environments"] is None:
                continue
            venvs = plug["virtual_environments"]
            if not isinstance(venvs, list):
                errors.append("%s.virtual_environments: must be a list" % pp)
                continue
            for m, ve in enumerate(venvs):
                vp = "%s.virtual_environments[%d]" % (pp, m)
                if not isinstance(ve, dict):
                    errors.append("%s: must be an object" % vp)
                    continue
                if "version" not in ve:
                    errors.append("%s.version: required" % vp)
                elif not _is_nonempty_str(ve["version"]):
                    errors.append("%s.version: must be a non-empty string" % vp)
                elif ve["version"] not in versions:
                    errors.append("%s.version: '%s' is not in the environment's versions list"
                                  % (vp, ve["version"]))
                if "name" not in ve:
                    errors.append("%s.name: required" % vp)
                elif not _is_nonempty_str(ve["name"]):
                    errors.append("%s.name: must be a non-empty string" % vp)
    return errors


def _validate_manifest(data):
    if "profiles" not in data:
        return ["profiles: required"]
    profiles = data["profiles"]
    if not isinstance(profiles, dict):
        return ["profiles: must be an object"]
    if not profiles:
        return ["profiles: must be a non-empty object"]
    errors = []
    for name, prof in profiles.items():
        p = "profiles.%s" % name
        if not isinstance(prof, dict):
            errors.append("%s: must be an object" % p)
            continue
        if "modules" not in prof:
            errors.append("%s.modules: required" % p)
        elif not isinstance(prof["modules"], list):
            errors.append("%s.modules: must be a list" % p)
        elif not prof["modules"]:
            errors.append("%s.modules: must be a non-empty list" % p)
        else:
            for i, m in enumerate(prof["modules"]):
                if not _is_nonempty_str(m):
                    errors.append("%s.modules[%d]: must be a non-empty string" % (p, i))
        if "extends" in prof:
            ext = prof["extends"]
            if not _is_nonempty_str(ext):
                errors.append("%s.extends: must be a non-empty string" % p)
            elif ext not in profiles:
                errors.append("%s.extends: unknown profile '%s'" % (p, ext))
    return errors


class ProfileError(Exception):
    def __init__(self, payload):
        super().__init__(payload["error"])
        self.payload = payload


def find_manifest(entries):
    for e in entries:
        if e["data"] is not None and e["data"].get("schema") == "manifest" \
                and module_name_for(e["rel"]) is None:
            return e["data"]
    return None


def resolve_profile(profiles, name):
    """Return ordered, deduplicated module list (inherited first)."""
    chain = []
    cur = name
    while cur is not None:
        if cur in chain:
            raise ProfileError({"error": "circular_inheritance",
                                "cycle": chain[chain.index(cur):] + [cur]})
        chain.append(cur)
        cur = profiles[cur].get("extends")
    out = []
    for prof in reversed(chain):
        for m in profiles[prof]["modules"]:
            if m not in out:
                out.append(m)
    return out


def check_profile(profiles, name, known):
    resolved = resolve_profile(profiles, name)
    missing = sorted(m for m in resolved if m not in known)
    if missing:
        raise ProfileError({"error": "invalid_profile", "profile": name,
                            "missing_modules": missing})
    return resolved


def environment_actions(env_configs):
    actions = []
    for data in env_configs:
        for env in data.get("environments") or []:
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
                    actions.append({"type": "create_virtual_env", "language": lang,
                                    "manager": mgr, "plugin": plug["name"],
                                    "version": ve["version"], "name": ve["name"]})
    return actions


def order_modules(entries, deps, rank=None):
    """Topologically order plan entries; alphabetical (or rank) tie-break."""
    key = (lambda n: (rank.get(n, len(rank)), n)) if rank is not None else (lambda n: n)
    by_name = {e["name"]: e for e in entries}
    for name in sorted(by_name):
        for d in sorted(deps.get(name, ())):
            if d not in by_name:
                raise DependencyError({"error": "missing_dependency",
                                       "module": name, "missing": d})
    cycle = _find_cycle(sorted(by_name), deps)
    if cycle:
        raise DependencyError({"error": "circular_dependency", "cycle": cycle})
    import heapq
    indeg = {n: len(deps.get(n, ())) for n in by_name}
    dependents = {n: [] for n in by_name}
    for n in by_name:
        for d in deps.get(n, ()):
            dependents[d].append(n)
    heap = [(key(n), n) for n in by_name if indeg[n] == 0]
    heapq.heapify(heap)
    out = []
    while heap:
        _, n = heapq.heappop(heap)
        out.append(by_name[n])
        for m in dependents[n]:
            indeg[m] -= 1
            if indeg[m] == 0:
                heapq.heappush(heap, (key(m), m))
    return out


def _find_cycle(names, deps):
    state = {}
    for start in names:
        if state.get(start):
            continue
        stack = [(start, iter(sorted(deps.get(start, ()))))]
        path = [start]
        state[start] = 1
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
                stack.append((nxt, iter(sorted(deps.get(nxt, ())))))
    return None


class DependencyError(Exception):
    def __init__(self, payload):
        super().__init__(payload["error"])
        self.payload = payload


def _validate_action(idx, act):
    errors = []
    p = "actions[%d]" % idx
    atype = act.get("type")
    if "type" not in act:
        errors.append("%s.type: required" % p)
    elif not isinstance(atype, str):
        errors.append("%s.type: must be a string" % p)
    elif atype not in ACTION_TYPES:
        errors.append("%s.type: unknown action type '%s'" % (p, atype))

    source = act.get("source")
    if "source" not in act:
        errors.append("%s.source: required" % p)
    elif not isinstance(source, str):
        errors.append("%s.source: must be a string" % p)
    elif source == "":
        errors.append("%s.source: must be a non-empty string" % p)
    elif source != "*" and source.startswith("/"):
        errors.append("%s.source: must be module-relative (must not start with '/')" % p)

    wildcard = source == "*"
    if act.get("destination") is None:
        if atype in ("link", "copy"):
            errors.append("%s.destination: required" % p)
    else:
        dest = act["destination"]
        if not isinstance(dest, str):
            errors.append("%s.destination: must be a string" % p)
        elif not (dest.startswith("/") or dest.startswith("~")):
            errors.append("%s.destination: must be absolute or start with '~'" % p)
        elif wildcard and not dest.endswith("/"):
            errors.append("%s.destination: must end with '/' for wildcard source" % p)

    for key in ("hidden", "elevated"):
        if key in act and not isinstance(act[key], bool):
            errors.append("%s.%s: must be a boolean" % (p, key))
    return errors


def module_name_for(rel):
    if "/" not in rel:
        return None
    return rel.rsplit("/", 1)[0]


def run_validation(root):
    """Return (payload, entries) where entries are dicts with rel, data, errors."""
    entries = []
    for rel, data, perr in discover(root):
        errors = [perr] if perr else validate_config(data)
        entries.append({"rel": rel, "data": data, "errors": errors})

    seen = {}
    for e in entries:
        data = e["data"]
        if data is None or data.get("schema") != "module":
            continue
        mod = module_name_for(e["rel"])
        if mod is None:
            continue
        if mod in seen:
            e["errors"].append("duplicate 'module' schema in '%s'" % mod)
        else:
            seen[mod] = e["rel"]

    manifests = [e for e in entries
                 if e["data"] is not None and e["data"].get("schema") == "manifest"]
    root_manifests = []
    for e in manifests:
        mod = module_name_for(e["rel"])
        if mod is not None:
            e["errors"].append("manifest schema must be in the root directory, found in '%s'" % mod)
        else:
            root_manifests.append(e)
    if len(root_manifests) > 1:
        for e in root_manifests:
            e["errors"].append(MULTI_MANIFEST_ERROR)

    docks = [e for e in entries if e["data"] is not None and e["data"].get("schema") == "dock"]
    if len(docks) > 1:
        for e in docks:
            e["errors"].append(MULTI_DOCK_ERROR)

    files = []
    for e in entries:
        f = {"path": e["rel"], "valid": not e["errors"]}
        if e["errors"]:
            f["errors"] = list(e["errors"])
        files.append(f)
    payload = {"valid": all(f["valid"] for f in files), "files": files}
    return payload, entries


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------


class PlanError(Exception):
    def __init__(self, kind, details):
        super().__init__(kind)
        self.kind = kind
        self.details = details


def resolve_home(dest, home):
    if dest.startswith("~"):
        return home.rstrip("/") + dest[1:] if dest[1:2] in ("", "/") else home.rstrip("/") + "/" + dest[1:]
    return dest


def apply_hidden(dest):
    head, sep, tail = dest.rpartition("/")
    if tail and not tail.startswith("."):
        tail = "." + tail
    return head + sep + tail


def wildcard_files(module_dir):
    try:
        names = os.listdir(module_dir)
    except OSError:
        return []
    out = []
    for n in names:
        if n.startswith(".") or n.endswith(CONFIG_EXTS):
            continue
        if not os.path.isfile(os.path.join(module_dir, n)):
            continue
        out.append(n)
    return sorted(out)


def plan_module(name, data, module_dir, home):
    actions = []
    osd = data.get("os") or {}
    pm = osd.get("package_manager")
    for pkg in sorted(osd.get("packages") or []):
        actions.append({"type": "install_package", "manager": pm, "package": pkg})
    for app in sorted(osd.get("applications") or []):
        actions.append({"type": "install_application", "manager": pm, "application": app})

    for act in data.get("actions") or []:
        atype = act["type"]
        source = act["source"]
        hidden = act.get("hidden", False)
        elevated = act.get("elevated", False)
        dest = act.get("destination")
        if source == "*":
            pairs = [(f, (dest + f) if dest is not None else None) for f in wildcard_files(module_dir)]
        else:
            src_path = os.path.join(module_dir, source)
            if not os.path.exists(src_path):
                raise PlanError(
                    "file_not_found",
                    "module '%s': missing source file '%s'" % (name, source),
                )
            pairs = [(source, dest)]
        for src, d in pairs:
            item = {"type": atype, "source": os.path.normpath(os.path.join(module_dir, src))}
            if atype != "run":
                d = resolve_home(d, home)
                d = os.path.normpath(d)
                if d.startswith("//"):
                    d = "/" + d.lstrip("/")
                if hidden:
                    d = apply_hidden(d)
                item["destination"] = d
            item["elevated"] = elevated
            actions.append(item)
    return {"name": name, "actions": actions}


def _pref_in_range(pref, version):
    if version is None:
        return True
    idx = OS_VERSIONS.index(version)
    lo = pref.get("min_version")
    hi = pref.get("max_version")
    lo_i = OS_VERSIONS.index(lo) if lo is not None else 0
    hi_i = OS_VERSIONS.index(hi) if hi is not None else len(OS_VERSIONS) - 1
    return lo_i <= idx <= hi_i


def preference_actions(prefs_configs, os_version):
    actions = []
    for data in prefs_configs:
        for pref in data.get("preferences") or []:
            if pref.get("enabled", True) is False:
                continue
            if not _pref_in_range(pref, os_version):
                continue
            item = {"type": "set_preference"}
            for key in ("name", "domain", "key", "value", "value_type", "apply_command"):
                item[key] = pref[key]
            if pref.get("check_command") is not None:
                item["check_command"] = pref["check_command"]
                if "expected_state" in pref and pref["expected_state"] is not None:
                    item["expected_state"] = pref["expected_state"]
            actions.append(item)
    return actions


def find_conflicts(modules):
    by_dest = {}
    for m in modules:
        for a in m["actions"]:
            if a["type"] not in ("link", "copy"):
                continue
            by_dest.setdefault(a["destination"], []).append(
                {"module": m["name"], "type": a["type"], "source": a["source"]})
    conflicts = []
    for dest in sorted(by_dest):
        srcs = by_dest[dest]
        if len(srcs) < 2:
            continue
        srcs.sort(key=lambda x: (x["module"], x["source"], x["type"]))
        conflicts.append({"destination": dest, "sources": srcs})
    return conflicts


def build_plan(root, os_filter, module_filter, os_version=None, profile=None):
    payload, entries = run_validation(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    if not entries:
        raise PlanError("no_configs", "no rig config files discovered in '%s'" % root)
    if os_version is not None and os_version not in OS_VERSIONS:
        raise PlanError("unknown_os_version", "unknown version '%s'" % os_version)

    home = os.environ.get("HOME") or os.path.expanduser("~")
    abs_root = os.path.abspath(root)
    modules = {}
    for e in entries:
        mod = module_name_for(e["rel"])
        if mod is None:
            continue
        schema = e["data"].get("schema")
        slot = modules.setdefault(mod, {"module": None, "preferences": [], "dock": None,
                                        "environments": [], "depends_on": set()})
        for d in e["data"].get("depends_on") or []:
            slot["depends_on"].add(d)
        if schema == "module":
            slot["module"] = e["data"]
        elif schema == "preferences":
            slot["preferences"].append(e["data"])
        elif schema == "dock":
            slot["dock"] = e["data"]
        elif schema == "environments":
            slot["environments"].append(e["data"])

    rank = None
    if profile is not None:
        man = find_manifest(entries)
        if man is None:
            raise PlanError("no_manifest", "no manifest found but --profile was specified")
        profiles = man["profiles"]
        if profile not in profiles:
            raise PlanError("unknown_profile", "unknown profile '%s'" % profile)
        # Validate every profile (like list-profiles) so the alphabetically
        # first invalid profile is reported, whichever one was requested.
        for name in sorted(profiles):
            check_profile(profiles, name, modules)
        selected = check_profile(profiles, profile, modules)
        if module_filter is not None:
            selected = [m for m in selected if m in module_filter]
        i = 0
        while i < len(selected):
            slot = modules.get(selected[i])
            if slot is not None:
                for d in sorted(slot["depends_on"]):
                    if d not in selected:
                        selected.append(d)
            i += 1
        module_filter = selected
        rank = {n: i for i, n in enumerate(selected)}

    out = []
    for name in sorted(modules):
        slot = modules[name]
        data = slot["module"]
        if module_filter is not None and name not in module_filter:
            continue
        if data is not None:
            osd = data.get("os")
            if os_filter is not None and osd is not None and osd.get("name") != os_filter:
                continue
        dock = slot["dock"]
        if dock is not None and os_filter is not None and os_filter != dock.get("os"):
            dock = None
            if data is None and not slot["preferences"] and not slot["environments"]:
                continue
        module_dir = os.path.join(abs_root, *name.split("/"))
        if data is not None:
            entry = plan_module(name, data, module_dir, home)
        else:
            entry = {"name": name, "actions": []}
        entry["actions"].extend(preference_actions(slot["preferences"], os_version))
        if dock is not None:
            entry["actions"].append({"type": "configure_dock", "items": list(dock["items"])})
        entry["actions"].extend(environment_actions(slot["environments"]))
        out.append(entry)

    out = order_modules(out, {n: modules[n]["depends_on"] for n in modules}, rank)

    conflicts = find_conflicts(out)
    if conflicts:
        raise ConflictError(conflicts)
    return {"modules": out}


def list_profiles(root):
    payload, entries = run_validation(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    man = find_manifest(entries)
    if man is None:
        return {"profiles": []}
    known = {module_name_for(e["rel"]) for e in entries} - {None}
    profiles = man["profiles"]
    out = []
    for name in sorted(profiles):
        out.append({"name": name, "modules": sorted(check_profile(profiles, name, known))})
    return {"profiles": out}


class ConflictError(Exception):
    def __init__(self, conflicts):
        super().__init__("conflict")
        self.conflicts = conflicts


# ---------------------------------------------------------------------------
# Build (standalone installer packages)
# ---------------------------------------------------------------------------

INSTALLER_NAME = "install.sh"


def _q(s):
    import shlex
    return shlex.quote(str(s))


def select_build_plans(root, os_name, os_version, profile):
    """Validate everything and return [(profile_name, plan)] sorted by profile."""
    if profile is not None:
        return [(profile, build_plan(root, os_name, None, os_version, profile))]
    payload, entries = run_validation(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    man = find_manifest(entries)
    if man is None:
        return [("default", build_plan(root, os_name, None, os_version, None))]
    profiles = man["profiles"]
    known = {module_name_for(e["rel"]) for e in entries} - {None}
    for name in sorted(profiles):
        check_profile(profiles, name, known)
    extended = {p.get("extends") for p in profiles.values() if isinstance(p, dict)}
    leaves = sorted(n for n in profiles if n not in extended)
    return [(n, build_plan(root, os_name, None, os_version, n)) for n in leaves]


def _pkg_cmds(mgr, item, app=False):
    if mgr == "brew":
        return ["brew install %s%s" % ("--cask " if app else "", _q(item))]
    if mgr == "apt":
        return ["as_root apt-get install -y %s" % _q(item)]
    if mgr == "yum":
        return ["as_root yum install -y %s" % _q(item)]
    return ["%s install %s" % (_q(mgr), _q(item))]


def _action_script(a, rel):
    """Return (dry_run_line, [shell commands]) for one plan action."""
    t = a["type"]
    if t == "install_package":
        return ("install_package %s %s" % (a["manager"], a["package"]),
                _pkg_cmds(a["manager"], a["package"]))
    if t == "install_application":
        return ("install_application %s %s" % (a["manager"], a["application"]),
                _pkg_cmds(a["manager"], a["application"], app=True))
    if t in ("link", "copy", "run"):
        src = '"$SCRIPT_DIR"/%s' % _q(rel)
        pre = "as_root " if a.get("elevated") else ""
        if t == "run":
            return ("run %s" % rel, [
                "if [ -x %s ]; then %s%s; else %sbash %s; fi" % (src, pre, src, pre, src)])
        dest = _q(a["destination"])
        parent = _q(os.path.dirname(a["destination"]) or "/")
        cmds = ["%smkdir -p %s" % (pre, parent)]
        if t == "link":
            cmds.append("%sln -sfn %s %s" % (pre, src, dest))
        else:
            cmds.append("%scp -f %s %s" % (pre, src, dest))
        return ("%s %s %s" % (t, rel, a["destination"]), cmds)
    if t == "set_preference":
        apply = "eval %s" % _q(a["apply_command"])
        if a.get("check_command") is not None and a.get("expected_state") is not None:
            cmds = ['current="$(eval %s 2>/dev/null || true)"' % _q(a["check_command"]),
                    'if [ "$current" != %s ]; then %s; fi' % (_q(a["expected_state"]), apply)]
        else:
            cmds = [apply]
        return ("set_preference %s" % a["name"], cmds)
    if t == "configure_dock":
        cmds = ["dockutil --remove all --no-restart || true"]
        for item in a["items"]:
            cmds.append("dockutil --add %s --no-restart" % _q(item))
        cmds.append("killall Dock || true")
        return ("configure_dock %d items" % len(a["items"]), cmds)
    mgr = a["manager"]
    if t == "install_runtime":
        line = "install_runtime %s %s %s" % (mgr, a["language"], a["version"])
        if mgr == "pyenv":
            cmds = ["pyenv install -s %s" % _q(a["version"])]
        elif mgr == "asdf":
            cmds = ["asdf plugin add %s || true" % _q(a["language"]),
                    "asdf install %s %s" % (_q(a["language"]), _q(a["version"]))]
        else:
            cmds = ["%s install %s %s" % (_q(mgr), _q(a["language"]), _q(a["version"]))]
        return line, cmds
    if t == "install_plugin":
        line = "install_plugin %s %s" % (mgr, a["plugin"])
        if mgr == "pyenv":
            plug = _q(a["plugin"])
            cmds = ['pyroot="${PYENV_ROOT:-}"',
                    'if [ -z "$pyroot" ]; then pyroot="$(pyenv root 2>/dev/null || true)"; fi',
                    'if [ -z "$pyroot" ]; then pyroot="$HOME/.pyenv"; fi',
                    'mkdir -p "$pyroot/plugins"',
                    'plugdir="$pyroot/plugins/"%s' % plug,
                    'if [ ! -d "$plugdir" ]; then git clone https://github.com/pyenv/%s.git '
                    '"$plugdir"; fi' % plug]
        else:
            cmds = ["%s plugin add %s || true" % (_q(mgr), _q(a["plugin"]))]
        return line, cmds
    if t == "create_virtual_env":
        line = "create_virtual_env %s %s %s" % (mgr, a["plugin"], a["name"])
        if mgr == "pyenv":
            cmds = ["if ! pyenv versions --bare | grep -qx %s; then pyenv virtualenv %s %s; fi"
                    % (_q(a["name"]), _q(a["version"]), _q(a["name"]))]
        else:
            cmds = ["%s %s create %s %s" % (_q(mgr), _q(a["plugin"]), _q(a["version"]),
                                              _q(a["name"]))]
        return line, cmds
    raise ValueError("unknown action type %r" % t)


def render_installer(plan, abs_root, os_name):
    dry, real = [], []
    for m in plan["modules"]:
        for a in m["actions"]:
            rel = None
            if a["type"] in ("link", "copy", "run"):
                rel = os.path.relpath(a["source"], abs_root).replace(os.sep, "/")
            line, cmds = _action_script(a, rel)
            dry.append("  printf '%%s\\n' %s" % _q("[rig] " + line))
            real.append("# " + line.replace("\n", " "))
            real.extend(cmds)
    lines = [
        "#!/usr/bin/env bash",
        "# Generated by rig build (target os: %s)" % os_name,
        "set -e",
        'SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"',
        'cd "$SCRIPT_DIR"',
        "as_root() {",
        '  if [ "$(id -u)" -eq 0 ]; then "$@"; else sudo "$@"; fi',
        "}",
        'if [ "${1:-}" = "--dry-run" ]; then',
        *dry,
        "  exit 0",
        "fi",
        *real,
        "",
    ]
    return "\n".join(lines)


def write_package(plan, abs_root, os_name, pkg_dir):
    import shutil
    if os.path.islink(pkg_dir) or os.path.isfile(pkg_dir):
        os.remove(pkg_dir)
    elif os.path.isdir(pkg_dir):
        shutil.rmtree(pkg_dir)
    os.makedirs(pkg_dir)
    for m in plan["modules"]:
        for a in m["actions"]:
            if a["type"] not in ("link", "copy", "run"):
                continue
            rel = os.path.relpath(a["source"], abs_root)
            target = os.path.join(pkg_dir, rel)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copy2(a["source"], target)
    inst = os.path.join(pkg_dir, INSTALLER_NAME)
    with open(inst, "w") as fh:
        fh.write(render_installer(plan, abs_root, os_name))
    os.chmod(inst, 0o755)


def write_archive(pkg_dir, archive):
    import tarfile
    if os.path.isdir(archive) and not os.path.islink(archive):
        import shutil
        shutil.rmtree(archive)
    elif os.path.lexists(archive):
        os.remove(archive)
    with tarfile.open(archive, "w:gz") as tf:
        for name in sorted(os.listdir(pkg_dir)):
            tf.add(os.path.join(pkg_dir, name), arcname=name)


def run_build(root, os_name, os_version, profile, output, release):
    if os_name is None:
        raise PlanError("missing_flag", "--os is required for build")
    plans = select_build_plans(root, os_name, os_version, profile)
    abs_root = os.path.abspath(root)
    out_dir = output if output is not None else os.path.abspath("rig-build")
    os.makedirs(out_dir, exist_ok=True)
    packages = []
    for name, plan in sorted(plans, key=lambda x: x[0]):
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", name)
        pkg_dir = os.path.join(out_dir, "%s-%s-package" % (safe, os_name))
        write_package(plan, abs_root, os_name, pkg_dir)
        entry = {"profile": name, "os": os_name, "directory": pkg_dir,
                 "modules": [m["name"] for m in plan["modules"]]}
        if release:
            archive = pkg_dir + ".tar.gz"
            write_archive(pkg_dir, archive)
            entry["archive"] = archive
        packages.append(entry)
    return {"packages": packages}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig", description="Dry-run provisioning planner")
    sub = parser.add_subparsers(dest="command", required=True)
    pv = sub.add_parser("validate", help="validate rig configs")
    pv.add_argument("dir")
    pp = sub.add_parser("plan", help="generate a provisioning plan")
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

    if args.command == "list-profiles":
        try:
            print(json.dumps(list_profiles(args.dir)))
        except ProfileError as e:
            sys.stderr.write(json.dumps(e.payload) + "\n")
            return 1
        except PlanError as e:
            sys.stderr.write(json.dumps({"error": e.kind, "details": e.details}) + "\n")
            return 1
        return 0

    if args.command == "validate":
        payload, _ = run_validation(args.dir)
        print(json.dumps(payload))
        return 0 if payload["valid"] else 1

    try:
        if args.command == "build":
            plan = run_build(args.dir, args.os_name, args.os_version, args.profile,
                             args.output, args.release)
        else:
            plan = build_plan(args.dir, args.os_name, args.modules, args.os_version,
                              args.profile)
    except (DependencyError, ProfileError) as e:
        sys.stderr.write(json.dumps(e.payload) + "\n")
        return 1
    except ConflictError as e:
        sys.stderr.write(json.dumps({"error": "conflict", "conflicts": e.conflicts}) + "\n")
        return 1
    except PlanError as e:
        sys.stderr.write(json.dumps({"error": e.kind, "details": e.details}) + "\n")
        return 1
    print(json.dumps(plan))
    return 0


if __name__ == "__main__":
    sys.exit(main())
