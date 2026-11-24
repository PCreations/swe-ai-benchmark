#!/usr/bin/env python3
"""rig: dry-run system provisioning planner."""

import argparse
import json
import os
import re
import sys

CONFIG_EXTS = (".yaml", ".yml", ".json")
OS_NAMES = ("macos", "linux")
PACKAGE_MANAGERS = ("brew", "apt", "yum")
ACTION_TYPES = ("link", "copy", "run")
SCHEMAS = ("module",)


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
        errors.append("schema: unknown schema '%s'" % schema)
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


def build_plan(root, os_filter, module_filter):
    configs, payload = validate_tree(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    if not configs:
        raise PlanError("no_configs", "no rig config files found in '%s'" % root)

    root_abs = os.path.abspath(root)
    modules = []
    for cfg in configs:
        if cfg.data.get("schema") != "module" or not cfg.module_dir:
            continue
        name = cfg.module_dir
        osv = cfg.data.get("os")
        if os_filter is not None and isinstance(osv, dict) and osv.get("name") != os_filter:
            continue
        if module_filter is not None and name not in module_filter:
            continue
        modules.append((name, cfg))
    modules.sort(key=lambda m: m[0])

    out = []
    for name, cfg in modules:
        module_abs = os.path.join(root_abs, *name.split("/"))
        out.append(plan_module(name, module_abs, cfg.data))
    return {"modules": out}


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
    args = parser.parse_args(argv)

    if args.command == "validate":
        _, payload = validate_tree(args.dir)
        _emit(payload, sys.stdout)
        return 0 if payload["valid"] else 1

    try:
        plan = build_plan(args.dir, args.os_name, set(args.modules) if args.modules is not None else None)
    except PlanError as exc:
        _emit({"error": exc.kind, "details": exc.details}, sys.stderr)
        return 1
    _emit(plan, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
