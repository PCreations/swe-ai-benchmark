#!/usr/bin/env python3
"""Apply transformation rules from a rules.json file to a tree of config files.

Usage: python migrate.py rules.json /path/to/configs
"""
import configparser
import io
import json
import os
import re
import sys
from collections.abc import MutableMapping

try:  # format-preserving YAML
    from ruamel.yaml import YAML as _RuamelYAML
except ImportError:  # pragma: no cover
    _RuamelYAML = None

try:  # format-preserving TOML
    import tomlkit
except ImportError:  # pragma: no cover
    tomlkit = None


class ParseError(Exception):
    pass


SUPPORTED_EXTENSIONS = {
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".ini": "ini",
}


# --------------------------------------------------------------------------- glob


def glob_to_regex(pattern):
    """Translate a Unix shell-style glob (with ``**`` support) into a regex.

    ``*`` and ``?`` do not cross ``/``; ``**`` matches across directories and
    ``**/`` may match zero directories.
    """
    i, n = 0, len(pattern)
    out = []
    while i < n:
        c = pattern[i]
        if c == "*":
            if pattern.startswith("**", i):
                i += 2
                if i < n and pattern[i] == "/":
                    i += 1
                    out.append("(?:.*/)?")
                else:
                    out.append(".*")
                continue
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "[":
            j = i + 1
            if j < n and pattern[j] in "!^":
                j += 1
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                j += 1
            if j >= n:
                out.append(re.escape(c))
            else:
                body = pattern[i + 1:j]
                if body and body[0] in "!^":
                    body = "^" + body[1:]
                body = body.replace("\\", "\\\\")
                out.append("[" + body + "]")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("^" + "".join(out) + r"\Z", re.S)


def glob_match(pattern, rel_path):
    return glob_to_regex(pattern).match(rel_path) is not None


# --------------------------------------------------------------------------- data ops


def _is_map(obj):
    return isinstance(obj, MutableMapping)


def _canon(value):
    """Canonical representation used to detect real changes."""
    try:
        return json.dumps(_to_plain(value), sort_keys=True, default=str)
    except Exception:  # pragma: no cover
        return repr(value)


def _to_plain(value):
    if _is_map(value):
        return {str(k): _to_plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_plain(v) for v in value]
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return float(value)
    if isinstance(value, str):
        return str(value)
    return value


def _resolve_parent(data, path):
    """Return (parent_mapping, last_key) for a dotted path, or (None, None)."""
    parts = path.split(".")
    node = data
    for part in parts[:-1]:
        if not _is_map(node) or part not in node:
            return None, None
        node = node[part]
    if not _is_map(node):
        return None, None
    return node, parts[-1]


def replace_value(data, key, value, convert):
    parent, last = _resolve_parent(data, key)
    if parent is None or last not in parent:
        return False
    new = convert(value)
    if _canon(parent[last]) == _canon(new):
        return False
    parent[last] = new
    return True


def _rename_in_place(mapping, old, new):
    """Rename a key keeping its position where possible."""
    if hasattr(mapping, "insert") and not _is_tomlkit(mapping):
        # ruamel CommentedMap
        keys = list(mapping.keys())
        pos = keys.index(old)
        value = mapping.pop(old)
        if new in mapping:
            del mapping[new]
            keys = list(mapping.keys())
            pos = min(pos, len(keys))
        mapping.insert(pos, new, value)
        return
    if _is_tomlkit(mapping):
        value = mapping[old]
        items = list(mapping.items())
        # Only scalars can safely be re-ordered in tomlkit without moving tables.
        try:
            for k, _ in items:
                del mapping[k]
            for k, v in items:
                if k == old:
                    mapping[new] = v
                elif k != new:
                    mapping[k] = v
        except Exception:  # pragma: no cover - fall back to append
            mapping[new] = value
        return
    items = list(mapping.items())
    mapping.clear()
    for k, v in items:
        if k == old:
            mapping[new] = v
        elif k != new:
            mapping[k] = v


def _is_tomlkit(obj):
    return type(obj).__module__.startswith("tomlkit")


def rename_key(data, old_key, new_key, convert):
    parent, last = _resolve_parent(data, old_key)
    if parent is None or last not in parent:
        return False
    if old_key == new_key:
        return False
    new_parts = new_key.split(".")
    old_parts = old_key.split(".")
    if new_parts[:-1] == old_parts[:-1]:
        _rename_in_place(parent, last, new_parts[-1])
        return True
    # Different parent: make sure the destination parent is reachable/creatable.
    node = data
    for part in new_parts[:-1]:
        if part in node:
            if not _is_map(node[part]):
                return False
        node = node[part] if part in node else None
        if node is None:
            break
    value = parent.pop(last)
    node = data
    for part in new_parts[:-1]:
        if part not in node:
            node[part] = convert({})
        node = node[part]
    node[new_parts[-1]] = value
    return True


def deep_merge(target, source, convert):
    changed = False
    for k, v in source.items():
        if k in target and _is_map(target[k]) and isinstance(v, dict):
            if deep_merge(target[k], v, convert):
                changed = True
        else:
            new = convert(v)
            if k in target and _canon(target[k]) == _canon(new):
                continue
            target[k] = new
            changed = True
    return changed


# --------------------------------------------------------------------------- cp2 ops

_PLACEHOLDER = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_MISSING = object()


def _is_seq(obj):
    return isinstance(obj, list)


def _get_path(data, path):
    """Return the value at a dotted path (array indices allowed) or _MISSING."""
    node = data
    for part in path.split("."):
        if _is_map(node):
            if part not in node:
                return _MISSING
            node = node[part]
        elif _is_seq(node) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        else:
            return _MISSING
    return node


def _set_path(data, path, new):
    """Set an existing value at a dotted path. Returns True if it changed."""
    parts = path.split(".")
    parent = _get_path(data, ".".join(parts[:-1])) if len(parts) > 1 else data
    last = parts[-1]
    if _is_map(parent):
        if last not in parent:
            return False
        if _canon(parent[last]) == _canon(new):
            return False
        parent[last] = new
        return True
    if _is_seq(parent) and last.isdigit() and int(last) < len(parent):
        idx = int(last)
        if _canon(parent[idx]) == _canon(new):
            return False
        parent[idx] = new
        return True
    return False


def _stringify(value):
    value = _to_plain(value)
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def substitute(template, variables):
    def repl(m):
        name = m.group(1)
        if name in variables:
            return _stringify(variables[name])
        return m.group(0)

    return _PLACEHOLDER.sub(repl, template)


def _substitute_deep(value, variables):
    if isinstance(value, str):
        return substitute(value, variables)
    if isinstance(value, dict):
        return {k: _substitute_deep(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [_substitute_deep(v, variables) for v in value]
    return value


def find_pattern_matches(data, pattern):
    """Yield (container, key, captures) for every path matching ``pattern``."""
    parts = pattern.split(".")
    results = []

    def children(node):
        if _is_map(node):
            return [(k, str(k), v) for k, v in node.items()]
        if _is_seq(node):
            return [(i, str(i), v) for i, v in enumerate(node)]
        return []

    def walk(node, idx, captures):
        part = parts[idx]
        last = idx == len(parts) - 1
        for key, key_str, child in children(node):
            if part == "*":
                caps = captures
            elif part.startswith("$") and len(part) > 1:
                caps = dict(captures)
                caps[part[1:]] = key_str
            elif part == key_str:
                caps = captures
            else:
                continue
            if last:
                results.append((node, key, caps))
            else:
                walk(child, idx + 1, caps)

    walk(data, 0, {})
    return results


def pattern_replace(data, pattern, value, convert):
    changed = False
    for container, key, caps in find_pattern_matches(data, pattern):
        new = convert(_substitute_deep(value, caps))
        if _canon(container[key]) == _canon(new):
            continue
        container[key] = new
        changed = True
    return changed


def template_string(data, key, variables, template):
    if not isinstance(key, str):
        return False
    current = _get_path(data, key)
    if current is _MISSING or not isinstance(current, str):
        return False
    values = {}
    for name, path in variables.items():
        v = _get_path(data, path)
        if v is _MISSING:
            return False
        values[name] = v
    return _set_path(data, key, substitute(template, values))


CONDITION_TYPES = ("current_value_equals", "current_value_not_equals", "current_value_matches")


def _condition_holds(current, condition):
    for ctype in CONDITION_TYPES:
        if ctype not in condition:
            continue
        expected = condition[ctype]
        if ctype == "current_value_equals":
            if _canon(current) != _canon(expected):
                return False
        elif ctype == "current_value_not_equals":
            if _canon(current) == _canon(expected):
                return False
        elif ctype == "current_value_matches":
            if re.search(expected, _stringify(current)) is None:
                return False
    return True


def conditional_replace(data, key, value, condition, convert):
    if not isinstance(key, str):
        return False
    current = _get_path(data, key)
    if current is _MISSING or not _condition_holds(current, condition):
        return False
    return _set_path(data, key, convert(value))


def validate_rule(name, rule):
    """Return an error message for an invalid rule, or None."""
    if not isinstance(rule, dict):
        return "rule '%s' must be an object" % name
    rtype = rule.get("type")
    if rtype == "pattern_replace":
        kp = rule.get("key_pattern")
        if "key_pattern" not in rule:
            return "rule '%s' (pattern_replace) is missing required field 'key_pattern'" % name
        if not isinstance(kp, str) or not kp:
            return "rule '%s' (pattern_replace) field 'key_pattern' must be a non-empty string" % name
    elif rtype == "template_string":
        if "template" not in rule:
            return "rule '%s' (template_string) is missing required field 'template'" % name
        if not isinstance(rule["template"], str):
            return "rule '%s' (template_string) field 'template' must be a string" % name
        if "variables" not in rule:
            return "rule '%s' (template_string) is missing required field 'variables'" % name
        variables = rule["variables"]
        if not isinstance(variables, dict):
            return "rule '%s' (template_string) field 'variables' must be an object" % name
        for var, path in variables.items():
            if not isinstance(path, str):
                return (
                    "rule '%s' (template_string) variable '%s' must be a string key path"
                    % (name, var)
                )
    elif rtype == "conditional_replace":
        if "condition" not in rule:
            return "rule '%s' (conditional_replace) is missing required field 'condition'" % name
        cond = rule["condition"]
        if not isinstance(cond, dict):
            return "rule '%s' (conditional_replace) field 'condition' must be an object" % name
        if not any(c in cond for c in CONDITION_TYPES):
            return (
                "rule '%s' (conditional_replace) condition must contain at least one of: %s"
                % (name, ", ".join(CONDITION_TYPES))
            )
        if "current_value_matches" in cond:
            pat = cond["current_value_matches"]
            if not isinstance(pat, str):
                return (
                    "rule '%s' (conditional_replace) 'current_value_matches' must be a string"
                    % name
                )
            try:
                re.compile(pat)
            except re.error as exc:
                return (
                    "rule '%s' (conditional_replace) has invalid regex %r: %s"
                    % (name, pat, exc)
                )
    return None


# --------------------------------------------------------------------------- formats


class Handler:
    def load(self, text):
        raise NotImplementedError

    def dump(self, data):
        raise NotImplementedError

    def convert(self, value):
        return value

    def merge(self, data, source):
        return deep_merge(data, source, self.convert)


class JsonHandler(Handler):
    def load(self, text):
        self.text = text
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise ParseError(str(exc))
        if not isinstance(data, dict):
            raise ParseError("top-level value is not an object")
        return data

    def _indent(self):
        m = re.search(r"\n([ \t]+)\S", self.text)
        if m:
            ws = m.group(1)
            return "\t" if ws.startswith("\t") else len(ws)
        if "\n" in self.text.strip():
            return 2
        return None

    def dump(self, data):
        indent = self._indent()
        if indent is None:
            out = json.dumps(data, ensure_ascii=False)
        else:
            out = json.dumps(data, indent=indent, ensure_ascii=False)
        if self.text.endswith("\n"):
            out += "\n"
        return out


class RuamelYamlHandler(Handler):
    def __init__(self):
        self.yaml = _RuamelYAML()
        self.yaml.preserve_quotes = True
        self.yaml.width = 4096

    def _detect_indent(self, text):
        mapping, seq, offset = 2, 2, 0
        lines = text.splitlines()
        for idx, line in enumerate(lines):
            stripped = line.lstrip(" ")
            if not stripped or stripped.startswith("#"):
                continue
            if stripped.endswith(":") and idx + 1 < len(lines):
                cur = len(line) - len(stripped)
                nxt_line = lines[idx + 1]
                nxt_stripped = nxt_line.lstrip(" ")
                nxt = len(nxt_line) - len(nxt_stripped)
                if nxt_stripped.startswith("- "):
                    offset = nxt - cur
                    seq = offset + 2
                elif nxt > cur and nxt_stripped:
                    mapping = nxt - cur
        return mapping, max(seq, offset + 2), offset

    def load(self, text):
        try:
            data = self.yaml.load(text)
        except Exception as exc:
            raise ParseError(str(exc))
        if data is None:
            data = self.convert({})
        if not _is_map(data):
            raise ParseError("top-level value is not a mapping")
        mapping, seq, offset = self._detect_indent(text)
        self.yaml.indent(mapping=mapping, sequence=seq, offset=offset)
        return data

    def convert(self, value):
        from ruamel.yaml.comments import CommentedMap, CommentedSeq

        if isinstance(value, dict) and not isinstance(value, CommentedMap):
            m = CommentedMap()
            for k, v in value.items():
                m[k] = self.convert(v)
            return m
        if isinstance(value, list) and not isinstance(value, CommentedSeq):
            s = CommentedSeq()
            for v in value:
                s.append(self.convert(v))
            return s
        return value

    def dump(self, data):
        buf = io.StringIO()
        self.yaml.dump(data, buf)
        return buf.getvalue()


class PyYamlHandler(Handler):  # pragma: no cover - fallback only
    def load(self, text):
        import yaml

        try:
            data = yaml.safe_load(text)
        except Exception as exc:
            raise ParseError(str(exc))
        if data is None:
            data = {}
        if not isinstance(data, dict):
            raise ParseError("top-level value is not a mapping")
        return data

    def dump(self, data):
        import yaml

        return yaml.safe_dump(data, sort_keys=False, default_flow_style=False, allow_unicode=True)


class TomlkitHandler(Handler):
    def load(self, text):
        try:
            return tomlkit.parse(text)
        except Exception as exc:
            raise ParseError(str(exc))

    def convert(self, value):
        if value is None:
            # TOML has no null; represent it as an empty string.
            return ""
        if isinstance(value, dict):
            return {k: self.convert(v) for k, v in value.items() if v is not None}
        if isinstance(value, list):
            return [self.convert(v) for v in value]
        return value

    def dump(self, data):
        return tomlkit.dumps(data)


class TomlFallbackHandler(Handler):  # pragma: no cover - fallback only
    def load(self, text):
        try:
            import tomllib
        except ImportError:
            import tomli as tomllib
        try:
            return tomllib.loads(text)
        except Exception as exc:
            raise ParseError(str(exc))

    def convert(self, value):
        return TomlkitHandler.convert(self, value)

    @staticmethod
    def _val(v):
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, (int, float)):
            return repr(v)
        if isinstance(v, list):
            return "[" + ", ".join(TomlFallbackHandler._val(x) for x in v) + "]"
        if isinstance(v, dict):
            return "{" + ", ".join(
                "%s = %s" % (json.dumps(k), TomlFallbackHandler._val(x)) for k, x in v.items()
            ) + "}"
        return json.dumps(str(v), ensure_ascii=False)

    def dump(self, data):
        lines = []

        def emit(table, prefix):
            scalars = [(k, v) for k, v in table.items() if not isinstance(v, dict)]
            tables = [(k, v) for k, v in table.items() if isinstance(v, dict)]
            if prefix and (scalars or not tables):
                if lines:
                    lines.append("")
                lines.append("[%s]" % ".".join(prefix))
            for k, v in scalars:
                lines.append("%s = %s" % (k, self._val(v)))
            for k, v in tables:
                emit(v, prefix + [k])

        emit(data, [])
        return "\n".join(lines) + "\n"


class IniHandler(Handler):
    def load(self, text):
        cp = configparser.ConfigParser(interpolation=None)
        cp.optionxform = str
        try:
            cp.read_string(text)
        except configparser.Error as exc:
            raise ParseError(str(exc))
        self.cp = cp
        self.defaults_name = cp.default_section
        data = {}
        if cp.defaults():
            data[self.defaults_name] = dict(cp.defaults())
        for section in cp.sections():
            # Only the section's own options (exclude inherited DEFAULT values).
            data[section] = dict(cp._sections[section])
        return data

    def convert(self, value):
        if isinstance(value, dict):
            return {k: self.convert(v) for k, v in value.items()}
        if isinstance(value, bool):
            return "true" if value else "false"
        if value is None:
            return ""
        if isinstance(value, (list,)):
            return json.dumps(value)
        return str(value)

    def dump(self, data):
        cp = configparser.ConfigParser(interpolation=None)
        cp.optionxform = str
        top_scalars = {k: v for k, v in data.items() if not _is_map(v)}
        for name, section in data.items():
            if not _is_map(section):
                continue
            if name == self.defaults_name:
                for k, v in section.items():
                    cp[self.defaults_name][k] = self._scalar(v)
                continue
            cp.add_section(name)
            for k, v in section.items():
                cp[name][k] = self._scalar(v)
        for k, v in top_scalars.items():
            cp[self.defaults_name][k] = self._scalar(v)
        buf = io.StringIO()
        cp.write(buf)
        out = buf.getvalue().rstrip("\n") + "\n"
        return out

    def _scalar(self, v):
        if _is_map(v):
            return json.dumps(_to_plain(v))
        return v if isinstance(v, str) else self.convert(v)


def make_handler(fmt):
    if fmt == "json":
        return JsonHandler()
    if fmt == "yaml":
        return RuamelYamlHandler() if _RuamelYAML is not None else PyYamlHandler()
    if fmt == "toml":
        return TomlkitHandler() if tomlkit is not None else TomlFallbackHandler()
    if fmt == "ini":
        return IniHandler()
    raise ValueError(fmt)


# --------------------------------------------------------------------------- main


def apply_rules(handler, data, rules, rel_path):
    applied = []
    for name, rule in rules:
        rtype = rule.get("type")
        changed = False
        if rtype == "replace_value":
            changed = replace_value(data, rule["key"], rule.get("value"), handler.convert)
        elif rtype == "rename_key":
            changed = rename_key(data, rule["old_key"], rule["new_key"], handler.convert)
        elif rtype == "merge_data":
            pattern = rule.get("glob", "**/*")
            source = rule.get("data") or {}
            if glob_match(pattern, rel_path) and isinstance(source, dict):
                changed = handler.merge(data, source)
        elif rtype == "pattern_replace":
            changed = pattern_replace(
                data, rule["key_pattern"], rule.get("value"), handler.convert
            )
        elif rtype == "template_string":
            changed = template_string(
                data, rule.get("key"), rule["variables"], rule["template"]
            )
        elif rtype == "conditional_replace":
            changed = conditional_replace(
                data, rule.get("key"), rule.get("value"), rule["condition"], handler.convert
            )
        if changed:
            applied.append(name)
    return applied


def iter_config_files(root):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for fname in sorted(filenames):
            ext = os.path.splitext(fname)[1].lower()
            if ext in SUPPORTED_EXTENSIONS:
                full = os.path.join(dirpath, fname)
                rel = os.path.relpath(full, root).replace(os.sep, "/")
                yield full, rel, SUPPORTED_EXTENSIONS[ext]


def fail(msg):
    sys.stderr.write("Error: %s\n" % msg)
    sys.exit(1)


def main(argv):
    if len(argv) != 2:
        fail("usage: migrate.py RULES_FILE TARGET_DIR")
    rules_path, target = argv
    if not os.path.isfile(rules_path):
        fail("rules file not found: %s" % rules_path)
    try:
        with open(rules_path, encoding="utf-8") as fh:
            rules = json.load(fh)
    except (ValueError, OSError) as exc:
        fail("invalid rules file: %s (%s)" % (rules_path, exc))
    if not isinstance(rules, dict):
        fail("invalid rules file: %s (expected a JSON object)" % rules_path)
    if not os.path.isdir(target):
        fail("target directory not found: %s" % target)

    ordered = sorted(rules.items(), key=lambda kv: kv[0])
    for name, rule in ordered:
        err = validate_rule(name, rule)
        if err:
            fail("invalid rule: %s" % err)

    # Parse everything first so a broken file aborts before any modification.
    jobs = []
    for full, rel, fmt in iter_config_files(target):
        handler = make_handler(fmt)
        try:
            with open(full, encoding="utf-8") as fh:
                text = fh.read()
            data = handler.load(text)
        except (ParseError, UnicodeDecodeError, OSError):
            fail("failed to parse %s" % os.path.join(target, rel))
        jobs.append((full, rel, handler, data))

    for full, rel, handler, data in jobs:
        applied = apply_rules(handler, data, ordered, rel)
        if not applied:
            continue
        out = handler.dump(data)
        with open(full, "w", encoding="utf-8", newline="") as fh:
            fh.write(out)
        sys.stdout.write(
            json.dumps({"event": "file_updated", "file": rel, "rules_applied": applied}) + "\n"
        )
        sys.stdout.flush()


if __name__ == "__main__":
    main(sys.argv[1:])
