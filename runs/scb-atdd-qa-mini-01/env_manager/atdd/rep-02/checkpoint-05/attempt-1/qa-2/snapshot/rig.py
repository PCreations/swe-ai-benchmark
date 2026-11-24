#!/usr/bin/env python3
"""rig: dry-run system provisioning planner."""

import argparse
import json
import os
import re
import shlex
import shutil
import sys
import tarfile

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
MULTI_DOCK_ERROR = "multiple 'dock' schemas found — only one is allowed"
MULTI_MANIFEST_ERROR = "multiple 'manifest' schemas found — only one is allowed"


# --------------------------------------------------------------------------
# Minimal YAML subset parser (block mappings/sequences, flow collections,
# plain/quoted scalars, comments). Raises YamlError on malformed input.
# --------------------------------------------------------------------------


class YamlError(Exception):
    pass


_INT_RE = re.compile(r"^[-+]?(0|[1-9][0-9]*)$")
_FLOAT_RE = re.compile(r"^[-+]?(\.[0-9]+|[0-9]+(\.[0-9]*)?)([eE][-+]?[0-9]+)?$")


def _strip_comment(line):
    out = []
    quote = None
    i = 0
    while i < len(line):
        c = line[i]
        if quote:
            if quote == "'" and c == "'" and i + 1 < len(line) and line[i + 1] == "'":
                out.append("''")
                i += 2
                continue
            if quote == '"' and c == "\\" and i + 1 < len(line):
                out.append(line[i:i + 2])
                i += 2
                continue
            if c == quote:
                quote = None
        else:
            if c in ("'", '"') and (i == 0 or line[i - 1] in " \t:[{,-?"):
                quote = c
            elif c == "#" and (i == 0 or line[i - 1] in " \t"):
                break
        out.append(c)
        i += 1
    return "".join(out).rstrip()


def _parse_quoted(text, pos):
    """Parse a quoted scalar starting at text[pos]; return (value, newpos)."""
    q = text[pos]
    i = pos + 1
    buf = []
    while i < len(text):
        c = text[i]
        if q == "'":
            if c == "'":
                if i + 1 < len(text) and text[i + 1] == "'":
                    buf.append("'")
                    i += 2
                    continue
                return "".join(buf), i + 1
            buf.append(c)
            i += 1
        else:
            if c == "\\":
                if i + 1 >= len(text):
                    raise YamlError("unterminated escape in double-quoted string")
                e = text[i + 1]
                simple = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", '"': '"',
                          "\\": "\\", "/": "/", " ": " ", "b": "\b", "f": "\f"}
                if e in simple:
                    buf.append(simple[e])
                    i += 2
                elif e in "xuU":
                    n = {"x": 2, "u": 4, "U": 8}[e]
                    hexs = text[i + 2:i + 2 + n]
                    if len(hexs) != n or not re.match(r"^[0-9a-fA-F]+$", hexs):
                        raise YamlError("invalid escape in double-quoted string")
                    buf.append(chr(int(hexs, 16)))
                    i += 2 + n
                else:
                    raise YamlError("invalid escape '\\%s'" % e)
                continue
            if c == '"':
                return "".join(buf), i + 1
            buf.append(c)
            i += 1
    raise YamlError("unterminated quoted string")


def _plain_scalar(s):
    s = s.strip()
    if s in ("", "~", "null", "Null", "NULL"):
        return None
    if s in ("true", "True", "TRUE"):
        return True
    if s in ("false", "False", "FALSE"):
        return False
    if _INT_RE.match(s):
        return int(s)
    if _FLOAT_RE.match(s) and any(ch.isdigit() for ch in s):
        return float(s)
    if s[0] in "[]{}&*!|>%@`":
        raise YamlError("unexpected character '%s'" % s[0])
    if s.startswith(": ") or s == ":" or ": " in s or s.endswith(":"):
        raise YamlError("mapping values are not allowed here")
    return s


def _parse_flow(text, pos):
    """Parse a flow node starting at text[pos]; return (value, newpos)."""
    n = len(text)

    def skip_ws(p):
        while p < n and text[p] in " \t":
            p += 1
        return p

    pos = skip_ws(pos)
    if pos >= n:
        raise YamlError("unexpected end of flow collection")
    c = text[pos]
    if c == "[":
        items = []
        pos = skip_ws(pos + 1)
        if pos < n and text[pos] == "]":
            return items, pos + 1
        while True:
            val, pos = _parse_flow(text, pos)
            items.append(val)
            pos = skip_ws(pos)
            if pos >= n:
                raise YamlError("unterminated flow sequence")
            if text[pos] == ",":
                pos = skip_ws(pos + 1)
                if pos < n and text[pos] == "]":
                    return items, pos + 1
                continue
            if text[pos] == "]":
                return items, pos + 1
            raise YamlError("expected ',' or ']' in flow sequence")
    if c == "{":
        result = {}
        pos = skip_ws(pos + 1)
        if pos < n and text[pos] == "}":
            return result, pos + 1
        while True:
            key, pos = _parse_flow_scalar(text, pos, key_mode=True)
            pos = skip_ws(pos)
            if pos >= n or text[pos] != ":":
                raise YamlError("expected ':' in flow mapping")
            pos = skip_ws(pos + 1)
            if pos < n and text[pos] in ",}":
                val = None
            else:
                val, pos = _parse_flow(text, pos)
            if not isinstance(key, (str, int, float, bool)) and key is not None:
                raise YamlError("invalid mapping key")
            if key in result:
                raise YamlError("duplicate key '%s'" % key)
            result[key] = val
            pos = skip_ws(pos)
            if pos >= n:
                raise YamlError("unterminated flow mapping")
            if text[pos] == ",":
                pos = skip_ws(pos + 1)
                if pos < n and text[pos] == "}":
                    return result, pos + 1
                continue
            if text[pos] == "}":
                return result, pos + 1
            raise YamlError("expected ',' or '}' in flow mapping")
    return _parse_flow_scalar(text, pos, key_mode=False)


def _parse_flow_scalar(text, pos, key_mode):
    n = len(text)
    if pos < n and text[pos] in "'\"":
        return _parse_quoted(text, pos)
    start = pos
    while pos < n:
        ch = text[pos]
        if ch in ",[]{}":
            break
        if ch == ":" and (key_mode or pos + 1 >= n or text[pos + 1] in " ,]}"):
            break
        pos += 1
    raw = text[start:pos].strip()
    if raw == "" and not key_mode:
        raise YamlError("empty flow entry")
    return _plain_scalar(raw) if raw else None, pos


def _parse_inline(value):
    """Parse an inline (same-line) value."""
    value = value.strip()
    if value == "":
        return None
    if value[0] in "[{":
        result, pos = _parse_flow(value, 0)
        if value[pos:].strip():
            raise YamlError("unexpected content after flow collection")
        return result
    if value[0] in "'\"":
        result, pos = _parse_quoted(value, 0)
        if value[pos:].strip():
            raise YamlError("unexpected content after quoted scalar")
        return result
    if value[0] in "|>":
        raise YamlError("block scalars are not supported")
    return _plain_scalar(value)


def _split_key(content):
    """Split 'key: value' -> (key, value) or None if not a mapping entry."""
    if content[0] in "'\"":
        key, pos = _parse_quoted(content, 0)
        rest = content[pos:]
        if rest == ":" or rest.startswith(": "):
            return key, rest[1:]
        if rest.lstrip().startswith(":"):
            return key, rest.lstrip()[1:]
        return None
    if content[0] in "[{":
        return None
    m = re.match(r"^([^:#]*?[^\s:]?)\s*:(\s+|$)", content)
    if not m:
        # handle keys that contain ':' not followed by space
        idx = None
        for i, ch in enumerate(content):
            if ch == ":" and (i + 1 == len(content) or content[i + 1] == " "):
                idx = i
                break
        if idx is None:
            return None
        return content[:idx].strip(), content[idx + 1:]
    key = m.group(1).strip()
    return key, content[m.end():]


def _key_value(key):
    if isinstance(key, str) and key and key[0] not in "'\"":
        v = _plain_scalar(key) if key not in ("",) else None
        return v
    return key


class _YamlParser:
    def __init__(self, text):
        self.lines = []
        for lineno, raw in enumerate(text.splitlines(), 1):
            if "\t" in raw[: len(raw) - len(raw.lstrip(" \t"))]:
                raise YamlError("line %d: tabs are not allowed for indentation" % lineno)
            stripped = _strip_comment(raw)
            if not stripped.strip():
                continue
            if stripped.strip() in ("---", "..."):
                if stripped.strip() == "---" and self.lines:
                    raise YamlError("multiple documents are not supported")
                continue
            if stripped.startswith("%"):
                continue
            indent = len(stripped) - len(stripped.lstrip(" "))
            self.lines.append((indent, stripped.strip(), lineno))
        self.i = 0

    def parse(self):
        if not self.lines:
            return None
        val = self.parse_node(self.lines[0][0])
        if self.i < len(self.lines):
            raise YamlError("line %d: unexpected content" % self.lines[self.i][2])
        return val

    def parse_node(self, indent):
        ind, content, lineno = self.lines[self.i]
        if content == "-" or content.startswith("- "):
            return self.parse_seq(ind)
        kv = _split_key(content)
        if kv is None:
            # a lone scalar / flow node
            self.i += 1
            return _parse_inline(content)
        return self.parse_map(ind)

    def parse_value(self, rest, parent_indent, allow_same_indent_seq):
        rest = rest.strip()
        if rest:
            self.i += 1
            return _parse_inline(rest)
        self.i += 1
        if self.i >= len(self.lines):
            return None
        nind, ncontent, _ = self.lines[self.i]
        if nind > parent_indent:
            return self.parse_node(nind)
        if allow_same_indent_seq and nind == parent_indent and (
                ncontent == "-" or ncontent.startswith("- ")):
            return self.parse_seq(nind)
        return None

    def parse_map(self, indent):
        result = {}
        while self.i < len(self.lines):
            ind, content, lineno = self.lines[self.i]
            if ind < indent:
                break
            if ind > indent:
                raise YamlError("line %d: bad indentation" % lineno)
            if content == "-" or content.startswith("- "):
                raise YamlError("line %d: unexpected sequence entry" % lineno)
            kv = _split_key(content)
            if kv is None:
                raise YamlError("line %d: expected a mapping entry" % lineno)
            key, rest = kv
            key = _key_value(key) if not content.startswith(("'", '"')) else key
            if key in result:
                raise YamlError("line %d: duplicate key '%s'" % (lineno, key))
            result[key] = self.parse_value(rest, indent, True)
        return result

    def parse_seq(self, indent):
        result = []
        while self.i < len(self.lines):
            ind, content, lineno = self.lines[self.i]
            if ind < indent:
                break
            if ind > indent:
                raise YamlError("line %d: bad indentation" % lineno)
            if not (content == "-" or content.startswith("- ")):
                break
            body = content[1:]
            stripped = body.lstrip(" ")
            if not stripped:
                result.append(self.parse_value("", indent, False))
                continue
            sub_indent = indent + 1 + (len(body) - len(stripped))
            # Replace current line with the item body at its own indent.
            self.lines[self.i] = (sub_indent, stripped, lineno)
            if stripped == "-" or stripped.startswith("- "):
                result.append(self.parse_seq(sub_indent))
            elif stripped[0] not in "[{'\"" and _split_key(stripped) is not None:
                result.append(self.parse_map(sub_indent))
            elif stripped[0] in "'\"" and _split_key(stripped) is not None:
                result.append(self.parse_map(sub_indent))
            else:
                self.i += 1
                result.append(_parse_inline(stripped))
        return result


def yaml_load(text):
    return _YamlParser(text).parse()


# --------------------------------------------------------------------------
# Discovery
# --------------------------------------------------------------------------


class ConfigFile:
    def __init__(self, rel, abspath, data, parse_error=None):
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
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    if path.endswith(".json"):
        return json.loads(text)
    return yaml_load(text)


def discover(root):
    configs = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for fn in sorted(filenames):
            if not fn.endswith(CONFIG_EXTS):
                continue
            full = os.path.join(dirpath, fn)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            try:
                data = _load(full)
            except (ValueError, YamlError, UnicodeDecodeError, OSError, RecursionError) as exc:
                msg = str(exc).strip() or exc.__class__.__name__
                configs.append(ConfigFile(rel, full, None, "parse error: %s" % msg))
                continue
            if isinstance(data, dict) and "version" in data:
                configs.append(ConfigFile(rel, full, data))
    configs.sort(key=lambda c: c.rel)
    return configs


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------


def _fmt(value):
    if isinstance(value, str):
        return value
    return json.dumps(value)


def _non_empty_str(v):
    return isinstance(v, str) and v != ""


def validate_config(cfg):
    errors = []
    if cfg.parse_error:
        errors.append(cfg.parse_error)
        return errors
    data = cfg.data

    version = data.get("version")
    if not isinstance(version, str):
        errors.append("version: must be a string")
    elif version != "1":
        errors.append("unsupported version '%s'" % version)

    if "schema" not in data:
        errors.append("schema: is required")
        return errors
    schema = data["schema"]
    if not isinstance(schema, str):
        errors.append("schema: must be a string")
        return errors
    if schema not in SCHEMAS:
        errors.append("schema: unrecognized schema '%s'" % schema)
        return errors

    if schema == "manifest":
        errors.extend(_validate_manifest(data))
        return errors
    errors.extend(_validate_depends_on(data))
    if schema == "preferences":
        errors.extend(_validate_preferences(data))
        return errors
    if schema == "dock":
        errors.extend(_validate_dock(data))
        return errors
    if schema == "environments":
        errors.extend(_validate_environments(data))
        return errors

    # os
    if "os" in data:
        osv = data["os"]
        if not isinstance(osv, dict):
            errors.append("os: must be an object")
        else:
            if "name" not in osv:
                errors.append("os.name: is required")
            elif not isinstance(osv["name"], str):
                errors.append("os.name: must be a string")
            elif osv["name"] not in OS_NAMES:
                errors.append("os.name: invalid value '%s'; must be one of: macos, linux" % osv["name"])

            needs_pm = "packages" in osv or "applications" in osv
            if "package_manager" in osv:
                pm = osv["package_manager"]
                if not isinstance(pm, str):
                    errors.append("os.package_manager: must be a string")
                elif pm not in PACKAGE_MANAGERS:
                    errors.append("os.package_manager: invalid value '%s'; must be one of: brew, apt, yum" % pm)
            elif needs_pm:
                errors.append("os.package_manager: is required when packages or applications are present")

            for field in ("packages", "applications"):
                if field not in osv:
                    continue
                items = osv[field]
                if not isinstance(items, list):
                    errors.append("os.%s: must be a list" % field)
                    continue
                for idx, item in enumerate(items):
                    if not isinstance(item, str):
                        errors.append("os.%s[%d]: must be a string" % (field, idx))
                    elif item == "":
                        errors.append("os.%s[%d]: must be a non-empty string" % (field, idx))

    # actions
    if "actions" in data:
        actions = data["actions"]
        if not isinstance(actions, list):
            errors.append("actions: must be a list")
        else:
            for idx, act in enumerate(actions):
                errors.extend(_validate_action(idx, act))
    return errors


def _validate_manifest(data):
    errors = []
    if "profiles" not in data:
        errors.append("profiles: is required")
        return errors
    profiles = data["profiles"]
    if not isinstance(profiles, dict) or not profiles:
        errors.append("profiles: must be a non-empty object")
        return errors
    for name, prof in profiles.items():
        pre = "profiles.%s" % name
        if not isinstance(prof, dict):
            errors.append("%s: must be an object" % pre)
            continue
        if "modules" not in prof:
            errors.append("%s.modules: is required" % pre)
        else:
            mods = prof["modules"]
            if not isinstance(mods, list) or not mods:
                errors.append("%s.modules: must be a non-empty list of module names" % pre)
            else:
                for idx, m in enumerate(mods):
                    if not _non_empty_str(m):
                        errors.append("%s.modules[%d]: must be a non-empty string" % (pre, idx))
        if "extends" in prof:
            ext = prof["extends"]
            if not _non_empty_str(ext):
                errors.append("%s.extends: must be a non-empty string" % pre)
            elif ext not in profiles:
                errors.append("%s.extends: unknown profile '%s'" % (pre, ext))
    return errors


def _validate_depends_on(data):
    if "depends_on" not in data:
        return []
    deps = data["depends_on"]
    if not isinstance(deps, list):
        return ["depends_on: must be a list of non-empty strings"]
    errors = []
    for idx, d in enumerate(deps):
        if not _non_empty_str(d):
            errors.append("depends_on[%d]: must be a non-empty string" % idx)
    return errors


def _validate_environments(data):
    if "environments" not in data:
        return ["environments: is required"]
    envs = data["environments"]
    if not isinstance(envs, list) or not envs:
        return ["environments: must be a non-empty list"]
    errors = []
    for i, env in enumerate(envs):
        pre = "environments[%d]" % i
        if not isinstance(env, dict):
            errors.append("%s: must be an object" % pre)
            continue
        if "language" not in env:
            errors.append("%s.language: is required" % pre)
        elif not _non_empty_str(env["language"]):
            errors.append("%s.language: must be a non-empty string" % pre)
        versions = []
        if "versions" not in env:
            errors.append("%s.versions: is required" % pre)
        elif not isinstance(env["versions"], list) or not env["versions"]:
            errors.append("%s.versions: must be a non-empty list of non-empty strings" % pre)
        else:
            for j, v in enumerate(env["versions"]):
                if not _non_empty_str(v):
                    errors.append("%s.versions[%d]: must be a non-empty string" % (pre, j))
                else:
                    versions.append(v)
        if "manager" not in env:
            errors.append("%s.manager: is required" % pre)
            continue
        mgr = env["manager"]
        mpre = pre + ".manager"
        if not isinstance(mgr, dict):
            errors.append("%s: must be an object" % mpre)
            continue
        if "name" not in mgr:
            errors.append("%s.name: is required" % mpre)
        elif not _non_empty_str(mgr["name"]):
            errors.append("%s.name: must be a non-empty string" % mpre)
        if "plugins" not in mgr:
            continue
        plugins = mgr["plugins"]
        if not isinstance(plugins, list):
            errors.append("%s.plugins: must be a list" % mpre)
            continue
        for k, plug in enumerate(plugins):
            ppre = "%s.plugins[%d]" % (mpre, k)
            if not isinstance(plug, dict):
                errors.append("%s: must be an object" % ppre)
                continue
            if "name" not in plug:
                errors.append("%s.name: is required" % ppre)
            elif not _non_empty_str(plug["name"]):
                errors.append("%s.name: must be a non-empty string" % ppre)
            if "virtual_environments" not in plug:
                continue
            venvs = plug["virtual_environments"]
            if not isinstance(venvs, list):
                errors.append("%s.virtual_environments: must be a list" % ppre)
                continue
            for m, ve in enumerate(venvs):
                vpre = "%s.virtual_environments[%d]" % (ppre, m)
                if not isinstance(ve, dict):
                    errors.append("%s: must be an object" % vpre)
                    continue
                if "version" not in ve:
                    errors.append("%s.version: is required" % vpre)
                elif not _non_empty_str(ve["version"]):
                    errors.append("%s.version: must be a non-empty string" % vpre)
                elif ve["version"] not in versions:
                    errors.append("%s.version: '%s' is not in the environment's versions list"
                                  % (vpre, ve["version"]))
                if "name" not in ve:
                    errors.append("%s.name: is required" % vpre)
                elif not _non_empty_str(ve["name"]):
                    errors.append("%s.name: must be a non-empty string" % vpre)
    return errors


def plan_environments(data):
    actions = []
    for env in data["environments"]:
        lang = env["language"]
        mgr = env["manager"]
        mname = mgr["name"]
        plugins = mgr.get("plugins") or []
        for v in env["versions"]:
            actions.append({"type": "install_runtime", "language": lang, "version": v, "manager": mname})
        for plug in plugins:
            actions.append({"type": "install_plugin", "manager": mname, "plugin": plug["name"]})
        for plug in plugins:
            for ve in plug.get("virtual_environments") or []:
                actions.append({
                    "type": "create_virtual_env", "language": lang, "manager": mname,
                    "plugin": plug["name"], "version": ve["version"], "name": ve["name"],
                })
    return actions


def _validate_preferences(data):
    if "preferences" not in data:
        return ["preferences: is required"]
    entries = data["preferences"]
    if not isinstance(entries, list):
        return ["preferences: must be a list"]
    errors = []
    for idx, p in enumerate(entries):
        pre = "preferences[%d]" % idx
        if not isinstance(p, dict):
            errors.append("%s: must be an object" % pre)
            continue
        for field in ("name", "domain", "key", "apply_command"):
            if field not in p:
                errors.append("%s.%s: is required" % (pre, field))
            elif not isinstance(p[field], str):
                errors.append("%s.%s: must be a string" % (pre, field))
            elif p[field] == "":
                errors.append("%s.%s: must be a non-empty string" % (pre, field))
        if "value" not in p:
            errors.append("%s.value: is required" % pre)
        if "value_type" not in p:
            errors.append("%s.value_type: is required" % pre)
        elif p["value_type"] not in VALUE_TYPES or not isinstance(p["value_type"], str):
            errors.append(
                "%s.value_type: must be 'bool', 'int', 'string', or 'float', got '%s'"
                % (pre, _fmt(p["value_type"]))
            )
        for field in ("check_command", "expected_state"):
            if field in p and not isinstance(p[field], str):
                errors.append("%s.%s: must be a string" % (pre, field))
        if "enabled" in p and not isinstance(p["enabled"], bool):
            errors.append("%s.enabled: must be a boolean" % pre)
        good = {}
        for field in ("min_version", "max_version"):
            if field not in p:
                continue
            v = p[field]
            if not isinstance(v, str) or v not in OS_VERSIONS:
                errors.append("%s.%s: unknown version '%s'" % (pre, field, _fmt(v)))
            else:
                good[field] = v
        if len(good) == 2 and OS_VERSIONS.index(good["min_version"]) > OS_VERSIONS.index(good["max_version"]):
            errors.append(
                "%s: min_version '%s' is later than max_version '%s'"
                % (pre, good["min_version"], good["max_version"])
            )
    return errors


def _validate_dock(data):
    errors = []
    if data.get("os") != "macos":
        errors.append("dock: 'os' is required and must be 'macos'")
    if "items" not in data:
        errors.append("items: is required")
    else:
        items = data["items"]
        if not isinstance(items, list):
            errors.append("items: must be a non-empty list of strings")
        elif not items:
            errors.append("items: must be a non-empty list of strings")
        else:
            for idx, item in enumerate(items):
                if not isinstance(item, str):
                    errors.append("items[%d]: must be a string" % idx)
    return errors


def _validate_action(idx, act):
    p = "actions[%d]" % idx
    if not isinstance(act, dict):
        return ["%s: must be an object" % p]
    errors = []
    atype = act.get("type")
    if "type" not in act:
        errors.append("%s.type: is required" % p)
    elif not isinstance(atype, str):
        errors.append("%s.type: must be a string" % p)
        atype = None
    elif atype not in ACTION_TYPES:
        errors.append("%s.type: unknown action type '%s'" % (p, atype))
        atype = None

    source = act.get("source")
    if "source" not in act:
        errors.append("%s.source: is required" % p)
    elif not isinstance(source, str):
        errors.append("%s.source: must be a string" % p)
    elif source == "":
        errors.append("%s.source: must be a non-empty string" % p)
    elif source != "*" and source.startswith("/"):
        errors.append("%s.source: must be module-relative, not absolute (must not start with '/')" % p)

    wildcard = source == "*"
    if "destination" in act:
        dest = act["destination"]
        if not isinstance(dest, str):
            errors.append("%s.destination: must be a string" % p)
        elif not (dest.startswith("/") or dest.startswith("~")):
            errors.append("%s.destination: must start with '/' or '~'" % p)
        elif wildcard and atype != "run" and not dest.endswith("/"):
            errors.append("%s.destination: must end with '/' for wildcard source" % p)
    elif atype in ("link", "copy"):
        errors.append("%s.destination: is required for '%s' actions" % (p, atype))

    for flag in ("hidden", "elevated"):
        if flag in act and not isinstance(act[flag], bool):
            errors.append("%s.%s: must be a boolean" % (p, flag))
    return errors


def validate_tree(root):
    configs = discover(root)
    for cfg in configs:
        cfg.errors = validate_config(cfg)

    # duplicate module schema check
    by_dir = {}
    for cfg in configs:
        if cfg.data is not None and cfg.data.get("schema") == "module":
            by_dir.setdefault(cfg.module_dir, []).append(cfg)
    for d, group in by_dir.items():
        if d and len(group) > 1:
            for cfg in group:
                cfg.errors.append("duplicate 'module' schema in '%s'" % d)

    docks = [c for c in configs if c.data is not None and c.data.get("schema") == "dock"]
    if len(docks) > 1:
        for cfg in docks:
            cfg.errors.append(MULTI_DOCK_ERROR)

    manifests = [c for c in configs if c.data is not None and c.data.get("schema") == "manifest"]
    root_manifests = []
    for cfg in manifests:
        if cfg.module_dir:
            cfg.errors.append("manifest schema must be in the root directory, found in '%s'" % cfg.module_dir)
        else:
            root_manifests.append(cfg)
    if len(root_manifests) > 1:
        for cfg in root_manifests:
            cfg.errors.append(MULTI_MANIFEST_ERROR)

    files = []
    for cfg in configs:
        entry = {"path": cfg.rel, "valid": not cfg.errors}
        if cfg.errors:
            entry["errors"] = list(cfg.errors)
        files.append(entry)
    payload = {"valid": all(f["valid"] for f in files), "files": files}
    return configs, payload


# --------------------------------------------------------------------------
# Planning
# --------------------------------------------------------------------------


class PlanError(Exception):
    def __init__(self, kind, details):
        super().__init__(kind)
        self.kind = kind
        self.details = details


def _expand_home(path):
    if path.startswith("~"):
        home = os.environ.get("HOME") or os.path.expanduser("~")
        path = home + path[1:]
    return path


def _hide(name):
    return name if name.startswith(".") else "." + name


def _resolve_dest(dest, hidden):
    dest = _expand_home(dest)
    if hidden:
        head, tail = os.path.split(dest.rstrip("/") or dest)
        if tail:
            dest = os.path.join(head, _hide(tail))
    return os.path.normpath(dest).replace("//", "/") if dest != "/" else dest


def _wildcard_files(module_abs):
    try:
        names = os.listdir(module_abs)
    except OSError:
        return []
    out = []
    for n in names:
        if n.startswith("."):
            continue
        if n.endswith(CONFIG_EXTS):
            continue
        if os.path.isdir(os.path.join(module_abs, n)):
            continue
        out.append(n)
    return sorted(out)


def plan_module(name, module_abs, data):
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
        if source == "*":
            for fn in _wildcard_files(module_abs):
                entry = {"type": atype, "source": os.path.join(module_abs, fn)}
                if atype != "run":
                    entry["destination"] = _resolve_dest(act["destination"] + fn, hidden)
                entry["elevated"] = elevated
                actions.append(entry)
            continue
        src = os.path.normpath(os.path.join(module_abs, source))
        if not os.path.exists(src):
            raise PlanError(
                "file_not_found",
                "module '%s': missing source file '%s'" % (name, source),
            )
        entry = {"type": atype, "source": src}
        if atype != "run":
            entry["destination"] = _resolve_dest(act["destination"], hidden)
        entry["elevated"] = elevated
        actions.append(entry)
    return {"name": name, "actions": actions}


def _pref_in_range(p, os_version):
    if os_version is None:
        return True
    idx = OS_VERSIONS.index(os_version)
    lo = OS_VERSIONS.index(p["min_version"]) if "min_version" in p else 0
    hi = OS_VERSIONS.index(p["max_version"]) if "max_version" in p else len(OS_VERSIONS) - 1
    return lo <= idx <= hi


def plan_preferences(data, os_version):
    actions = []
    for p in data.get("preferences") or []:
        if p.get("enabled", True) is False:
            continue
        if not _pref_in_range(p, os_version):
            continue
        a = {
            "type": "set_preference",
            "name": p["name"],
            "domain": p["domain"],
            "key": p["key"],
            "value": p["value"],
            "value_type": p["value_type"],
            "apply_command": p["apply_command"],
        }
        if "check_command" in p:
            a["check_command"] = p["check_command"]
            if "expected_state" in p:
                a["expected_state"] = p["expected_state"]
        actions.append(a)
    return actions


def find_conflicts(modules):
    by_dest = {}
    for mod in modules:
        for a in mod["actions"]:
            if a["type"] in ("link", "copy"):
                by_dest.setdefault(a["destination"], []).append(
                    {"module": mod["name"], "type": a["type"], "source": a["source"]}
                )
    conflicts = []
    for dest in sorted(by_dest):
        srcs = by_dest[dest]
        if len(srcs) > 1:
            srcs.sort(key=lambda s: (s["module"], s["source"], s["type"]))
            conflicts.append({"destination": dest, "sources": srcs})
    return conflicts


class ProfileError(Exception):
    def __init__(self, payload):
        super().__init__(payload["error"])
        self.payload = payload


def _root_manifest(configs):
    for cfg in configs:
        if not cfg.module_dir and cfg.data is not None and cfg.data.get("schema") == "manifest":
            return cfg
    return None


def _resolve_profile(profiles, name):
    """Return the resolved ordered module list, raising on circular inheritance."""
    chain = []
    seen = {}
    node = name
    while node is not None:
        if node in seen:
            raise ProfileError({"error": "circular_inheritance", "cycle": chain[seen[node]:] + [node]})
        seen[node] = len(chain)
        chain.append(node)
        node = profiles[node].get("extends")
    out = []
    for prof in reversed(chain):
        for m in profiles[prof]["modules"]:
            if m not in out:
                out.append(m)
    return out


def resolve_all_profiles(profiles, known_modules):
    resolved = {}
    for name in sorted(profiles):
        resolved[name] = _resolve_profile(profiles, name)
    for name in sorted(profiles):
        missing = sorted(m for m in resolved[name] if m not in known_modules)
        if missing:
            raise ProfileError({"error": "invalid_profile", "profile": name, "missing_modules": missing})
    return resolved


def resolve_profile_checked(profiles, name, known_modules):
    resolved = _resolve_profile(profiles, name)
    missing = sorted(m for m in resolved if m not in known_modules)
    if missing:
        raise ProfileError({"error": "invalid_profile", "profile": name, "missing_modules": missing})
    return resolved


def _module_names(configs):
    return {cfg.module_dir for cfg in configs
            if cfg.module_dir and cfg.data is not None and cfg.data.get("schema") != "manifest"}


def list_profiles(root):
    configs, payload = validate_tree(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    man = _root_manifest(configs)
    if man is None:
        return {"profiles": []}
    resolved = resolve_all_profiles(man.data["profiles"], _module_names(configs))
    return {"profiles": [{"name": n, "modules": sorted(resolved[n])} for n in sorted(resolved)]}


def build_plan(root, os_filter, module_filter, os_version=None, profile=None, validate_all=True):
    if os_version is not None and os_version not in OS_VERSIONS:
        raise PlanError("unknown_os_version", "unknown version '%s'" % os_version)
    configs, payload = validate_tree(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    if not configs:
        raise PlanError("no_configs", "no rig config files found in '%s'" % root)

    profile_list = None
    if profile is not None:
        man = _root_manifest(configs)
        if man is None:
            raise PlanError("no_manifest", "no manifest found but --profile was specified")
        profiles = man.data["profiles"]
        if profile not in profiles:
            raise PlanError("unknown_profile", "unknown profile '%s'" % profile)
        if validate_all:
            profile_list = resolve_all_profiles(profiles, _module_names(configs))[profile]
        else:
            profile_list = resolve_profile_checked(profiles, profile, _module_names(configs))
        if module_filter is not None:
            profile_list = [m for m in profile_list if m in module_filter]

    root_abs = os.path.abspath(root)
    groups = {}
    for cfg in configs:
        if not cfg.module_dir or cfg.data.get("schema") == "manifest":
            continue
        g = groups.setdefault(cfg.module_dir, {"module": None, "preferences": [], "dock": None,
                                               "environments": [], "deps": set()})
        g["deps"].update(cfg.data.get("depends_on") or [])
        schema = cfg.data.get("schema")
        if schema == "module":
            g["module"] = cfg
        elif schema == "preferences":
            g["preferences"].append(cfg)
        elif schema == "dock":
            g["dock"] = cfg
        elif schema == "environments":
            g["environments"].append(cfg)

    def build_entry(name):
        g = groups[name]
        mod_cfg = g["module"]
        if mod_cfg is not None:
            osv = mod_cfg.data.get("os")
            if os_filter is not None and isinstance(osv, dict) and osv.get("name") != os_filter:
                return None
        include_dock = g["dock"] is not None and (os_filter is None or os_filter == g["dock"].data.get("os"))
        if mod_cfg is None and not g["preferences"] and not include_dock and not g["environments"]:
            return None
        module_abs = os.path.join(root_abs, *name.split("/"))
        if mod_cfg is not None:
            entry = plan_module(name, module_abs, mod_cfg.data)
        else:
            entry = {"name": name, "actions": []}
        for pcfg in g["preferences"]:
            entry["actions"].extend(plan_preferences(pcfg.data, os_version))
        if include_dock:
            entry["actions"].append({"type": "configure_dock", "items": list(g["dock"].data["items"])})
        for ecfg in g["environments"]:
            entry["actions"].extend(plan_environments(ecfg.data))
        return entry

    out = []
    priority = None
    if profile_list is None:
        for name in sorted(groups):
            if module_filter is not None and name not in module_filter:
                continue
            entry = build_entry(name)
            if entry is not None:
                out.append(entry)
    else:
        candidates = [n for n in profile_list if n in groups]
        included = set()
        idx = 0
        while idx < len(candidates):
            name = candidates[idx]
            idx += 1
            entry = build_entry(name)
            if entry is None:
                continue
            out.append(entry)
            included.add(name)
            for d in sorted(groups[name]["deps"]):
                if d in groups and d not in candidates:
                    candidates.append(d)
        priority = {n: i for i, n in enumerate(candidates)}

    deps = {m["name"]: groups[m["name"]]["deps"] for m in out}
    order = order_modules(deps, priority)
    by_name = {m["name"]: m for m in out}
    out = [by_name[n] for n in order]

    conflicts = find_conflicts(out)
    if conflicts:
        raise ConflictError(conflicts)
    return {"modules": out}


class DependencyError(Exception):
    def __init__(self, payload):
        super().__init__(payload["error"])
        self.payload = payload


def order_modules(deps, priority=None):
    """Topologically order modules; ties broken alphabetically or by priority."""
    for name in sorted(deps):
        for d in sorted(deps[name]):
            if d not in deps:
                raise DependencyError({"error": "missing_dependency", "module": name, "missing": d})
    remaining = {n: set(ds) for n, ds in deps.items()}
    order = []
    while remaining:
        ready = [n for n, ds in remaining.items() if not (ds & set(remaining))]
        if priority is not None:
            ready.sort(key=lambda n: (priority.get(n, len(priority)), n))
        else:
            ready.sort()
        if not ready:
            raise DependencyError({"error": "circular_dependency", "cycle": _find_cycle(remaining)})
        nxt = ready[0]
        order.append(nxt)
        del remaining[nxt]
    return order


def _find_cycle(graph):
    state = {}
    for start in sorted(graph):
        if state.get(start):
            continue
        path = []
        stack = [(start, iter(sorted(graph[start])))]
        state[start] = 1
        path.append(start)
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                stack.pop()
                path.pop()
                state[node] = 2
                continue
            if nxt not in graph:
                continue
            if state.get(nxt) == 1:
                return path[path.index(nxt):] + [nxt]
            if not state.get(nxt):
                state[nxt] = 1
                path.append(nxt)
                stack.append((nxt, iter(sorted(graph[nxt]))))
    return []


class ConflictError(Exception):
    def __init__(self, conflicts):
        super().__init__("conflict")
        self.conflicts = conflicts


# --------------------------------------------------------------------------
# Build: standalone installer packages
# --------------------------------------------------------------------------

INSTALLER_NAME = "install.sh"

INSTALLER_PRELUDE = r'''#!/usr/bin/env bash
# Generated by rig. Standalone installer for profile '@PROFILE@' (os: @OS@).
# Usage: ./install.sh [--dry-run]
set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR" || exit 1

RIG_OS=@OS_Q@
DRY_RUN=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    -h|--help) echo "usage: $0 [--dry-run]"; exit 0 ;;
    *) echo "unknown argument: $arg" >&2; exit 2 ;;
  esac
done

RIG_FAILED=0

rig_priv() {
  # rig_priv <elevated 0|1> <command...>
  local elevated="$1"; shift
  if [ "$elevated" = "1" ] && [ "$(id -u)" != "0" ]; then
    sudo "$@"
  else
    "$@"
  fi
}

rig_root_cmd() {
  # run a command as root when needed (system package managers)
  if [ "$(id -u)" != "0" ] && command -v sudo >/dev/null 2>&1; then
    sudo "$@"
  else
    "$@"
  fi
}

rig_step() {
  # rig_step <description> <function> <args...>
  local desc="$1"; shift
  echo "[rig] $desc"
  if [ "$DRY_RUN" = "1" ]; then
    return 0
  fi
  if ! "$@"; then
    echo "[rig] failed: $desc" >&2
    RIG_FAILED=1
  fi
}

rig_install_package() {
  local manager="$1" pkg="$2"
  case "$manager" in
    brew) brew list --formula "$pkg" >/dev/null 2>&1 || brew install "$pkg" ;;
    apt) rig_root_cmd apt-get install -y "$pkg" ;;
    yum) rig_root_cmd yum install -y "$pkg" ;;
    *) echo "unsupported package manager: $manager" >&2; return 1 ;;
  esac
}

rig_install_application() {
  local manager="$1" app="$2"
  case "$manager" in
    brew) brew list --cask "$app" >/dev/null 2>&1 || brew install --cask "$app" ;;
    apt) rig_root_cmd apt-get install -y "$app" ;;
    yum) rig_root_cmd yum install -y "$app" ;;
    *) echo "unsupported package manager: $manager" >&2; return 1 ;;
  esac
}

rig_link() {
  local src="$SCRIPT_DIR/$1" dest="$2" elevated="$3"
  rig_priv "$elevated" mkdir -p "$(dirname "$dest")" || return 1
  if [ -L "$dest" ] || [ -f "$dest" ]; then
    rig_priv "$elevated" rm -f "$dest" || return 1
  fi
  rig_priv "$elevated" ln -s "$src" "$dest"
}

rig_copy() {
  local src="$SCRIPT_DIR/$1" dest="$2" elevated="$3"
  rig_priv "$elevated" mkdir -p "$(dirname "$dest")" || return 1
  if [ -L "$dest" ]; then
    rig_priv "$elevated" rm -f "$dest" || return 1
  fi
  rig_priv "$elevated" cp -f "$src" "$dest"
}

rig_run() {
  local src="$SCRIPT_DIR/$1" elevated="$2"
  if [ -x "$src" ]; then
    rig_priv "$elevated" "$src"
  else
    rig_priv "$elevated" bash "$src"
  fi
}

rig_set_preference() {
  # rig_set_preference <apply_command> [<check_command> <expected_state>]
  local apply="$1"
  if [ "$#" -ge 3 ]; then
    local current
    current="$(bash -c "$2" 2>/dev/null)"
    if [ "$current" = "$3" ]; then
      return 0
    fi
  fi
  bash -c "$apply"
}

rig_configure_dock() {
  if [ "$RIG_OS" != "macos" ]; then
    echo "dock configuration requires macos" >&2; return 1
  fi
  if ! command -v dockutil >/dev/null 2>&1; then
    echo "dockutil is required to configure the Dock" >&2; return 1
  fi
  dockutil --remove all --no-restart >/dev/null || return 1
  local item
  for item in "$@"; do
    dockutil --add "$item" --no-restart >/dev/null || return 1
  done
  killall Dock >/dev/null 2>&1 || true
}

rig_install_runtime() {
  local manager="$1" language="$2" version="$3"
  case "$manager" in
    pyenv|rbenv|nodenv|goenv|plenv|phpenv)
      "$manager" install -s "$version" ;;
    asdf)
      asdf plugin add "$language" >/dev/null 2>&1 || true
      asdf install "$language" "$version" ;;
    jenv)
      if jenv versions --bare 2>/dev/null | grep -qx "$version"; then
        return 0
      fi
      local home=""
      if [ "$RIG_OS" = "macos" ] && [ -x /usr/libexec/java_home ]; then
        home="$(/usr/libexec/java_home -v "$version" 2>/dev/null)"
      fi
      if [ -z "$home" ]; then
        echo "java $version not found; install a JDK and run 'jenv add <path>'" >&2
        return 1
      fi
      jenv add "$home" ;;
    *)
      "$manager" install "$version" ;;
  esac
}

rig_install_plugin() {
  local manager="$1" plugin="$2"
  case "$manager" in
    pyenv|rbenv|nodenv|goenv)
      local root="" dir org envvar
      envvar="$(printf '%s' "$manager" | tr '[:lower:]' '[:upper:]')_ROOT"
      root="${!envvar:-}"
      if [ -z "$root" ]; then
        root="$("$manager" root 2>/dev/null)" || root=""
      fi
      if [ -z "$root" ]; then
        root="$HOME/.$manager"
      fi
      dir="$root/plugins/$plugin"
      [ -d "$dir" ] && return 0
      mkdir -p "$root/plugins" || return 1
      org="$manager"
      git clone "https://github.com/$org/$plugin.git" "$dir" ;;
    asdf)
      asdf plugin list 2>/dev/null | grep -qx "$plugin" || asdf plugin add "$plugin" ;;
    jenv)
      jenv enable-plugin "$plugin" ;;
    *)
      "$manager" plugin install "$plugin" ;;
  esac
}

rig_create_virtual_env() {
  local manager="$1" plugin="$2" version="$3" name="$4"
  case "$manager" in
    pyenv)
      if pyenv versions --bare 2>/dev/null | grep -qx "$name"; then
        return 0
      fi
      pyenv virtualenv "$version" "$name" ;;
    asdf)
      asdf "${plugin#asdf-}" create "$version" "$name" ;;
    *)
      "$manager" "${plugin#$manager-}" "$version" "$name" ;;
  esac
}

'''

INSTALLER_EPILOGUE = '''
if [ "$RIG_FAILED" != "0" ]; then
  exit 1
fi
exit 0
'''


def _q(value):
    return shlex.quote(str(value))


def _pkg_rel(root_abs, source):
    return os.path.relpath(source, root_abs).replace(os.sep, "/")


def _installer_step(action, root_abs):
    t = action["type"]
    el = "1" if action.get("elevated") else "0"
    if t == "install_package":
        desc = "install_package %s %s" % (action["manager"], action["package"])
        call = ["rig_install_package", action["manager"], action["package"]]
    elif t == "install_application":
        desc = "install_application %s %s" % (action["manager"], action["application"])
        call = ["rig_install_application", action["manager"], action["application"]]
    elif t in ("link", "copy"):
        rel = _pkg_rel(root_abs, action["source"])
        desc = "%s %s %s" % (t, rel, action["destination"])
        call = ["rig_" + t, rel, action["destination"], el]
    elif t == "run":
        rel = _pkg_rel(root_abs, action["source"])
        desc = "run %s" % rel
        call = ["rig_run", rel, el]
    elif t == "set_preference":
        desc = "set_preference %s" % action["name"]
        call = ["rig_set_preference", action["apply_command"]]
        if "check_command" in action and "expected_state" in action:
            call += [action["check_command"], action["expected_state"]]
    elif t == "configure_dock":
        desc = "configure_dock %d items" % len(action["items"])
        call = ["rig_configure_dock"] + list(action["items"])
    elif t == "install_runtime":
        desc = "install_runtime %s %s %s" % (action["manager"], action["language"], action["version"])
        call = ["rig_install_runtime", action["manager"], action["language"], action["version"]]
    elif t == "install_plugin":
        desc = "install_plugin %s %s" % (action["manager"], action["plugin"])
        call = ["rig_install_plugin", action["manager"], action["plugin"]]
    elif t == "create_virtual_env":
        desc = "create_virtual_env %s %s %s" % (action["manager"], action["plugin"], action["name"])
        call = ["rig_create_virtual_env", action["manager"], action["plugin"],
                action["version"], action["name"]]
    else:  # pragma: no cover - plan only emits known types
        raise ValueError("unknown action type %s" % t)
    return "rig_step " + " ".join(_q(x) for x in [desc] + call)


def render_installer(plan, root_abs, profile, os_name):
    head = (INSTALLER_PRELUDE
            .replace("@PROFILE@", profile.replace("\n", " "))
            .replace("@OS@", os_name.replace("\n", " "))
            .replace("@OS_Q@", _q(os_name)))
    lines = [head]
    for mod in plan["modules"]:
        lines.append("# module: %s" % mod["name"].replace("\n", " "))
        for action in mod["actions"]:
            lines.append(_installer_step(action, root_abs))
    return "\n".join(lines) + "\n" + INSTALLER_EPILOGUE


def _package_sources(plan, root_abs):
    out = []
    for mod in plan["modules"]:
        for action in mod["actions"]:
            if action["type"] in ("link", "copy", "run"):
                rel = _pkg_rel(root_abs, action["source"])
                if (action["source"], rel) not in out:
                    out.append((action["source"], rel))
    return out


def _safe_name(text):
    # Injective, filesystem-safe encoding (also safe on case-insensitive
    # filesystems): keep [a-z0-9.-], escape every other byte as _XX.
    out = []
    for byte in text.encode("utf-8"):
        ch = chr(byte)
        if ch in "abcdefghijklmnopqrstuvwxyz0123456789-" or (ch == "." and out):
            out.append(ch)
        else:
            out.append("_%02x" % byte)
    return "".join(out) or "_"


def _remove_path(path):
    if os.path.islink(path) or os.path.isfile(path):
        os.remove(path)
    elif os.path.isdir(path):
        shutil.rmtree(path)


def write_package(plan, root_abs, profile, os_name, out_dir, release):
    name = "%s-%s-package" % (_safe_name(profile), _safe_name(os_name))
    pkg = os.path.join(out_dir, name)
    _remove_path(pkg)
    os.makedirs(pkg)
    for src, rel in _package_sources(plan, root_abs):
        dest = os.path.join(pkg, *rel.split("/"))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copy2(src, dest)
    inst = os.path.join(pkg, INSTALLER_NAME)
    with open(inst, "w", newline="\n") as fh:
        fh.write(render_installer(plan, root_abs, profile, os_name))
    os.chmod(inst, 0o755)
    entry = {
        "profile": profile,
        "os": os_name,
        "directory": pkg,
        "modules": [m["name"] for m in plan["modules"]],
    }
    if release:
        archive = pkg + ".tar.gz"
        _remove_path(archive)
        with tarfile.open(archive, "w:gz") as tf:
            # Package contents live at the archive root (no wrapper directory),
            # so extracting reproduces the package contents directly.
            for child in sorted(os.listdir(pkg)):
                tf.add(os.path.join(pkg, child), arcname=child)
        entry["archive"] = archive
    return entry


def build_packages(root, os_name, os_version, profile, output, release):
    if os_name is None:
        raise PlanError("missing_flag", "--os is required for build")
    if os_version is not None and os_version not in OS_VERSIONS:
        raise PlanError("unknown_os_version", "unknown version '%s'" % os_version)
    configs, payload = validate_tree(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    if not configs:
        raise PlanError("no_configs", "no rig config files found in '%s'" % root)

    targets = []
    if profile is not None:
        targets.append((profile, profile))
        validate_all = True
    else:
        validate_all = False
        man = _root_manifest(configs)
        if man is None:
            targets.append(("default", None))
        else:
            profiles = man.data["profiles"]
            for name in sorted(profiles):
                _resolve_profile(profiles, name)  # detect circular inheritance
            extended = {p.get("extends") for p in profiles.values()}
            known = _module_names(configs)
            for name in sorted(n for n in profiles if n not in extended):
                resolve_profile_checked(profiles, name, known)
                targets.append((name, name))

    # Plan everything before writing any artifact.
    plans = []
    for label, prof in targets:
        plans.append((label, build_plan(root, os_name, None, os_version, prof, validate_all)))

    root_abs = os.path.abspath(root)
    out_dir = output if output is not None else "rig-build"
    os.makedirs(out_dir, exist_ok=True)
    packages = [write_package(plan, root_abs, label, os_name, out_dir, release)
                for label, plan in plans]
    packages.sort(key=lambda p: p["profile"])
    return {"packages": packages}


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def _emit(obj, stream):
    stream.write(json.dumps(obj) + "\n")
    stream.flush()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig", description="Dry-run provisioning planner")
    sub = parser.add_subparsers(dest="command", required=True)
    pv = sub.add_parser("validate")
    pv.add_argument("dir")
    pp = sub.add_parser("plan")
    pp.add_argument("dir")
    pp.add_argument("--os", dest="os_name", default=None)
    pp.add_argument("--module", dest="modules", nargs="+", action="extend", default=None)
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

    if args.command == "list-profiles":
        try:
            result = list_profiles(args.dir)
        except ProfileError as exc:
            _emit(exc.payload, sys.stderr)
            return 1
        except PlanError as exc:
            _emit({"error": exc.kind, "details": exc.details}, sys.stderr)
            return 1
        _emit(result, sys.stdout)
        return 0

    if args.command == "build":
        try:
            result = build_packages(args.dir, args.os_name, args.os_version, args.profile,
                                    args.output, args.release)
        except (DependencyError, ProfileError) as exc:
            _emit(exc.payload, sys.stderr)
            return 1
        except ConflictError as exc:
            _emit({"error": "conflict", "conflicts": exc.conflicts}, sys.stderr)
            return 1
        except PlanError as exc:
            _emit({"error": exc.kind, "details": exc.details}, sys.stderr)
            return 1
        except OSError as exc:
            _emit({"error": "build_failed", "details": str(exc)}, sys.stderr)
            return 1
        _emit(result, sys.stdout)
        return 0

    if args.command == "validate":
        _, payload = validate_tree(args.dir)
        _emit(payload, sys.stdout)
        return 0 if payload["valid"] else 1

    try:
        plan = build_plan(
            args.dir,
            args.os_name,
            set(args.modules) if args.modules is not None else None,
            args.os_version,
            args.profile,
        )
    except (DependencyError, ProfileError) as exc:
        _emit(exc.payload, sys.stderr)
        return 1
    except ConflictError as exc:
        _emit({"error": "conflict", "conflicts": exc.conflicts}, sys.stderr)
        return 1
    except PlanError as exc:
        _emit({"error": exc.kind, "details": exc.details}, sys.stderr)
        return 1
    _emit(plan, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
