#!/usr/bin/env python3
"""Apply transformation rules from a rules.json file to a tree of config files."""

import configparser
import copy
import io
import json
import os
import re
import sys
from collections.abc import Mapping, MutableMapping

from ruamel.yaml import YAML
import tomlkit


class MigrateError(Exception):
    pass


# --------------------------------------------------------------------- utils


def to_plain(value):
    """Convert format-specific containers/scalars into plain Python values."""
    if hasattr(value, "unwrap") and callable(value.unwrap):
        try:
            value = value.unwrap()
        except Exception:
            pass
    if isinstance(value, Mapping):
        return {str(k): to_plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_plain(v) for v in value]
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return float(value)
    if isinstance(value, str):
        return str(value)
    return value


def strict_equal(a, b):
    """Deep equality that distinguishes bool from int, int from float, etc."""
    a, b = to_plain(a), to_plain(b)
    return _strict_eq(a, b)


def _strict_eq(a, b):
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        if list(a.keys()) != list(b.keys()):
            return set(a) == set(b) and all(_strict_eq(a[k], b[k]) for k in a)
        return all(_strict_eq(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_strict_eq(x, y) for x, y in zip(a, b))
    return a == b


def glob_to_regex(pattern):
    """Translate a path-aware shell glob into a regex.

    ``*`` and ``?`` do not cross ``/``; ``**`` matches across directories and
    ``**/`` may match zero directories.
    """
    i, n = 0, len(pattern)
    out = []
    while i < n:
        c = pattern[i]
        if c == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                # collapse runs of '*'
                j = i
                while j < n and pattern[j] == "*":
                    j += 1
                at_seg_start = i == 0 or pattern[i - 1] == "/"
                if at_seg_start and j < n and pattern[j] == "/":
                    out.append("(?:.*/)?")
                    i = j + 1
                else:
                    out.append(".*")
                    i = j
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
    return re.compile("^" + "".join(out) + "$", re.DOTALL)


def glob_match(rel_path, pattern):
    pattern = pattern.replace("\\", "/")
    while pattern.startswith("./"):
        pattern = pattern[2:]
    return glob_to_regex(pattern).match(rel_path) is not None


# --------------------------------------------------------------- formats


class JsonHandler:
    def load(self, text):
        data = json.loads(text)
        self.indent = self._detect_indent(text)
        self.trailing_newline = text.endswith("\n")
        return data

    @staticmethod
    def _detect_indent(text):
        stripped = text.strip()
        if "\n" not in stripped:
            return None
        for line in stripped.splitlines()[1:]:
            m = re.match(r"^([ \t]+)\S", line)
            if m:
                return m.group(1)
        return None

    def dump(self, data):
        if self.indent is None:
            text = json.dumps(data, ensure_ascii=False)
        else:
            text = json.dumps(data, indent=self.indent, ensure_ascii=False)
        if self.trailing_newline:
            text += "\n"
        return text

    def new_mapping(self):
        return {}

    def convert(self, value):
        return copy.deepcopy(value)


# Plain strings that a YAML 1.1 parser (e.g. PyYAML) would read as non-strings.
_YAML11_AMBIGUOUS = re.compile(
    r"^(?:y|Y|yes|Yes|YES|n|N|no|No|NO|true|True|TRUE|false|False|FALSE"
    r"|on|On|ON|off|Off|OFF|~|null|Null|NULL"
    r"|[-+]?0b[0-1_]+|[-+]?0[0-7_]+|[-+]?0x[0-9a-fA-F_]+"
    r"|[-+]?[1-9][0-9_]*(?::[0-5]?[0-9])+(?:\.[0-9_]*)?"
    r"|\d{4}-\d\d?-\d\d?(?:[Tt ].*)?)$"
)


def _represent_str(representer, data):
    if type(data) is str and _YAML11_AMBIGUOUS.match(data):
        return representer.represent_scalar("tag:yaml.org,2002:str", data, style="'")
    return representer.represent_str(data)


class YamlHandler:
    def __init__(self):
        self.yaml = YAML(typ="rt")
        self.yaml.preserve_quotes = True
        self.yaml.representer.add_representer(str, _represent_str)

    def load(self, text):
        self._detect_style(text)
        data = self.yaml.load(text)
        if data is None:
            from ruamel.yaml.comments import CommentedMap

            data = CommentedMap()
        return data

    def _detect_style(self, text):
        # Detect mapping indentation and sequence style from the source.
        map_indent = None
        seq_indent, seq_offset = None, None
        lines = text.splitlines()
        for idx, line in enumerate(lines):
            m = re.match(r"^(\s*)([^\s#-][^:]*):\s*(#.*)?$", line)
            if not m or idx + 1 >= len(lines):
                continue
            # find next non-empty line
            k = idx + 1
            while k < len(lines) and not lines[k].strip():
                k += 1
            if k >= len(lines):
                continue
            nxt = lines[k]
            base = len(m.group(1))
            child = len(nxt) - len(nxt.lstrip(" "))
            if child <= base and not nxt.lstrip().startswith("- "):
                continue
            if nxt.lstrip().startswith("- "):
                if seq_offset is None:
                    seq_offset = child - base
                    dash_rest = nxt.lstrip()[1:]
                    seq_indent = seq_offset + 1 + (len(dash_rest) - len(dash_rest.lstrip(" ")))
            elif map_indent is None and child > base:
                map_indent = child - base
        if map_indent is None:
            map_indent = 2
        if seq_offset is None:
            seq_offset = 0
            seq_indent = map_indent
        seq_indent = max(seq_indent, seq_offset + 2)
        self.yaml.indent(mapping=map_indent, sequence=seq_indent, offset=seq_offset)

    def dump(self, data):
        buf = io.StringIO()
        self.yaml.dump(data, buf)
        return buf.getvalue()

    def new_mapping(self):
        from ruamel.yaml.comments import CommentedMap

        return CommentedMap()

    def convert(self, value):
        return copy.deepcopy(value)


def _strip_none(value):
    if isinstance(value, Mapping):
        return {k: _strip_none(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_strip_none(v) for v in value if v is not None]
    return value


class TomlHandler:
    def load(self, text):
        return tomlkit.parse(text)

    def dump(self, data):
        return tomlkit.dumps(data)

    def new_mapping(self):
        return tomlkit.table()

    def convert(self, value):
        # TOML has no null; drop None values.
        return _strip_none(copy.deepcopy(value))


def _ini_str(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


class IniHandler:
    """INI files are modelled as {section: {key: str}}."""

    def load(self, text):
        cp = configparser.ConfigParser(interpolation=None)
        cp.optionxform = str
        cp.read_string(text)
        data = {}
        defaults = dict(cp.defaults())
        if defaults:
            data[cp.default_section] = defaults
        for section in cp.sections():
            # Only the section's own options (not those inherited from DEFAULT).
            data[section] = dict(cp._sections[section])
        self.default_section = cp.default_section
        self.delimiter = self._detect_delimiter(text)
        return data

    @staticmethod
    def _detect_delimiter(text):
        for line in text.splitlines():
            s = line.strip()
            if not s or s.startswith(("#", ";", "[")):
                continue
            m = re.match(r"^[^=:]*?(\s*[=:]\s*)", line)
            if m:
                return m.group(1)
        return " = "

    def dump(self, data):
        lines = []
        top_level = {k: v for k, v in data.items() if not isinstance(v, Mapping)}
        sections = [(k, v) for k, v in data.items() if isinstance(v, Mapping)]
        default = None
        for name, body in sections:
            if name == self.default_section:
                default = body
        if top_level:
            default = dict(default or {})
            default.update(top_level)
        blocks = []
        if default:
            blocks.append((self.default_section, default))
        for name, body in sections:
            if name != self.default_section:
                blocks.append((name, body))
        for idx, (name, body) in enumerate(blocks):
            if idx:
                lines.append("")
            lines.append("[%s]" % name)
            for k, v in body.items():
                lines.append("%s%s%s" % (k, self.delimiter, _ini_str(v)))
        return "\n".join(lines) + "\n" if lines else ""

    def new_mapping(self):
        return {}

    def convert(self, value):
        return copy.deepcopy(value)


HANDLERS = {
    ".json": JsonHandler,
    ".yaml": YamlHandler,
    ".yml": YamlHandler,
    ".toml": TomlHandler,
    ".ini": IniHandler,
}


# ------------------------------------------------------------------ rules


def _split(path):
    return str(path).split(".")


def _resolve_parent(data, parts):
    node = data
    for part in parts[:-1]:
        if not isinstance(node, Mapping) or part not in node:
            return None
        node = node[part]
    if not isinstance(node, MutableMapping):
        return None
    return node


def apply_replace_value(data, rule, handler):
    parts = _split(rule["key"])
    parent = _resolve_parent(data, parts)
    if parent is None or parts[-1] not in parent:
        return False
    new_value = handler.convert(rule.get("value"))
    if strict_equal(parent[parts[-1]], new_value):
        return False
    parent[parts[-1]] = new_value
    return True


def _rename_in_place(mapping, old, new):
    """Rename a key keeping its position when possible."""
    value = mapping[old]
    if new in mapping:
        del mapping[new]
    try:
        from ruamel.yaml.comments import CommentedMap
    except ImportError:  # pragma: no cover
        CommentedMap = ()
    if isinstance(mapping, CommentedMap):
        pos = list(mapping.keys()).index(old)
        del mapping[old]
        mapping.insert(pos, new, value)
        return
    if type(mapping) is dict:
        items = [(new if k == old else k, v) for k, v in mapping.items() if k != new]
        mapping.clear()
        mapping.update(items)
        return
    del mapping[old]
    mapping[new] = value


def apply_rename_key(data, rule, handler):
    old_parts = _split(rule["old_key"])
    new_parts = _split(rule["new_key"])
    if old_parts == new_parts:
        return False
    old_parent = _resolve_parent(data, old_parts)
    if old_parent is None or old_parts[-1] not in old_parent:
        return False
    if old_parts[:-1] == new_parts[:-1]:
        _rename_in_place(old_parent, old_parts[-1], new_parts[-1])
        return True
    # Moving to a different parent: make sure the destination is reachable.
    node = data
    for part in new_parts[:-1]:
        if not isinstance(node, MutableMapping):
            return False
        if part not in node:
            continue
        node = node[part]
    if new_parts[:len(old_parts)] == old_parts:
        return False  # cannot move a key inside itself
    value = old_parent[old_parts[-1]]
    del old_parent[old_parts[-1]]
    node = data
    for part in new_parts[:-1]:
        if part not in node or not isinstance(node[part], MutableMapping):
            node[part] = handler.new_mapping()
        node = node[part]
    node[new_parts[-1]] = value
    return True


def deep_merge(target, source, handler):
    changed = False
    for key, value in source.items():
        if (
            key in target
            and isinstance(target[key], MutableMapping)
            and isinstance(value, Mapping)
        ):
            if deep_merge(target[key], value, handler):
                changed = True
            continue
        new_value = handler.convert(value)
        if key in target and strict_equal(target[key], new_value):
            continue
        if isinstance(handler, TomlHandler) and value is None:
            continue
        target[key] = new_value
        changed = True
    return changed


def apply_merge_data(data, rule, handler):
    source = rule.get("data")
    if not isinstance(source, Mapping) or not isinstance(data, MutableMapping):
        return False
    return deep_merge(data, source, handler)


_VAR_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _stringify(value):
    value = to_plain(value)
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(value, ensure_ascii=False)


def substitute(text, variables):
    """Replace ``${name}`` references; unknown names are left untouched."""

    def repl(m):
        name = m.group(1)
        if name in variables:
            return _stringify(variables[name])
        return m.group(0)

    return _VAR_REF.sub(repl, text)


def _substitute_deep(value, variables):
    if isinstance(value, str):
        return substitute(value, variables)
    if isinstance(value, Mapping):
        return {k: _substitute_deep(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [_substitute_deep(v, variables) for v in value]
    return value


def _children(node):
    if isinstance(node, Mapping):
        return [(str(k), k) for k in list(node.keys())]
    if isinstance(node, list):
        return [(str(i), i) for i in range(len(node))]
    return []


def match_pattern(data, components):
    """Return (container, key, captures) for every path matching ``components``."""
    results = []

    def walk(node, idx, captures):
        comp = components[idx]
        last = idx == len(components) - 1
        is_var = comp.startswith("$") and len(comp) > 1
        for label, key in _children(node):
            if comp == "*":
                caps = captures
            elif is_var:
                caps = dict(captures)
                caps[comp[1:]] = label
            elif comp == label:
                caps = captures
            else:
                continue
            if last:
                results.append((node, key, caps))
            else:
                walk(node[key], idx + 1, caps)

    walk(data, 0, {})
    return results


def apply_pattern_replace(data, rule, handler):
    components = _split(rule["key_pattern"])
    changed = False
    for container, key, caps in match_pattern(data, components):
        new_value = handler.convert(_substitute_deep(rule.get("value"), caps))
        if isinstance(handler, TomlHandler) and new_value is None:
            continue
        if strict_equal(container[key], new_value):
            continue
        container[key] = new_value
        changed = True
    return changed


_MISSING = object()


def _get_path(data, path):
    node = data
    for part in _split(path):
        if isinstance(node, Mapping):
            if part not in node:
                return _MISSING
            node = node[part]
        elif isinstance(node, list):
            try:
                i = int(part)
            except ValueError:
                return _MISSING
            if not 0 <= i < len(node):
                return _MISSING
            node = node[i]
        else:
            return _MISSING
    return node


def apply_template_string(data, rule, handler):
    parts = _split(rule["key"])
    parent = _resolve_parent(data, parts)
    if parent is None or parts[-1] not in parent:
        return False
    current = parent[parts[-1]]
    if not isinstance(current, str):
        return False
    values = {}
    for name, path in rule["variables"].items():
        v = _get_path(data, path)
        if v is _MISSING:
            return False
        values[name] = v
    new_value = substitute(rule["template"], values)
    if str(current) == new_value:
        return False
    parent[parts[-1]] = new_value
    return True


CONDITION_TYPES = (
    "current_value_equals",
    "current_value_not_equals",
    "current_value_matches",
)


def check_condition(current, condition):
    if "current_value_equals" in condition:
        if not strict_equal(current, condition["current_value_equals"]):
            return False
    if "current_value_not_equals" in condition:
        if strict_equal(current, condition["current_value_not_equals"]):
            return False
    if "current_value_matches" in condition:
        if re.search(condition["current_value_matches"], _stringify(current)) is None:
            return False
    return True


def apply_conditional_replace(data, rule, handler):
    parts = _split(rule["key"])
    parent = _resolve_parent(data, parts)
    if parent is None or parts[-1] not in parent:
        return False
    if not check_condition(parent[parts[-1]], rule["condition"]):
        return False
    new_value = handler.convert(rule.get("value"))
    if isinstance(handler, TomlHandler) and new_value is None:
        return False
    if strict_equal(parent[parts[-1]], new_value):
        return False
    parent[parts[-1]] = new_value
    return True


RULES = {
    "replace_value": apply_replace_value,
    "rename_key": apply_rename_key,
    "merge_data": apply_merge_data,
    "pattern_replace": apply_pattern_replace,
    "template_string": apply_template_string,
    "conditional_replace": apply_conditional_replace,
}


def validate_rule(name, rule):
    """Raise MigrateError if the rule lacks the fields its type requires."""
    if not isinstance(rule, Mapping):
        return
    rtype = rule.get("type")

    def fail(msg):
        raise MigrateError("invalid rule '%s' (type %s): %s" % (name, rtype, msg))

    if rtype == "pattern_replace":
        if "key_pattern" not in rule:
            fail("missing required field 'key_pattern'")
        kp = rule["key_pattern"]
        if not isinstance(kp, str) or not kp:
            fail("'key_pattern' must be a non-empty string")
    elif rtype == "template_string":
        if "template" not in rule:
            fail("missing required field 'template'")
        if not isinstance(rule["template"], str):
            fail("'template' must be a string")
        if "variables" not in rule:
            fail("missing required field 'variables'")
        variables = rule["variables"]
        if not isinstance(variables, Mapping):
            fail("'variables' must be an object")
        for var, path in variables.items():
            if not isinstance(path, str):
                fail("variable '%s' must be a string key path" % var)
        if not isinstance(rule.get("key"), str):
            fail("missing required field 'key'")
    elif rtype == "conditional_replace":
        if "condition" not in rule:
            fail("missing required field 'condition'")
        condition = rule["condition"]
        if not isinstance(condition, Mapping):
            fail("'condition' must be an object")
        if not any(c in condition for c in CONDITION_TYPES):
            fail("'condition' must contain at least one of: %s" % ", ".join(CONDITION_TYPES))
        if "current_value_matches" in condition:
            pattern = condition["current_value_matches"]
            if not isinstance(pattern, str):
                fail("'current_value_matches' must be a regex string")
            try:
                re.compile(pattern)
            except re.error as exc:
                fail("invalid regex in 'current_value_matches': %s" % exc)
        if not isinstance(rule.get("key"), str):
            fail("missing required field 'key'")


# -------------------------------------------------------------------- main


def load_rules(path):
    if not os.path.isfile(path):
        raise MigrateError("rules file not found: %s" % path)
    try:
        with open(path, encoding="utf-8") as fh:
            rules = json.load(fh)
    except (ValueError, UnicodeDecodeError, OSError):
        raise MigrateError("invalid rules file: %s" % path)
    if not isinstance(rules, dict):
        raise MigrateError("invalid rules file: %s" % path)
    return rules


def find_config_files(root):
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in filenames:
            ext = os.path.splitext(name)[1].lower()
            if ext in HANDLERS:
                full = os.path.join(dirpath, name)
                rel = os.path.relpath(full, root).replace(os.sep, "/")
                found.append((rel, full, ext))
    found.sort(key=lambda t: t[0])
    return found


def main(argv):
    if len(argv) != 2:
        sys.stderr.write("Usage: python migrate.py RULES_FILE TARGET_DIR\n")
        return 1
    rules_path, target = argv
    try:
        rules = load_rules(rules_path)
        for name in sorted(rules):
            validate_rule(name, rules[name])
        if not os.path.isdir(target):
            raise MigrateError("target directory not found: %s" % target)

        # Parse everything first so that a broken file aborts before any write.
        parsed = []
        for rel, full, ext in find_config_files(target):
            handler = HANDLERS[ext]()
            try:
                with open(full, encoding="utf-8") as fh:
                    text = fh.read()
                data = handler.load(text)
            except Exception:
                raise MigrateError("failed to parse %s" % os.path.join(target, rel))
            parsed.append((rel, full, handler, data))

        ordered = [(name, rules[name]) for name in sorted(rules)]
        results = []
        for rel, full, handler, data in parsed:
            applied = []
            for name, rule in ordered:
                if not isinstance(rule, Mapping):
                    continue
                fn = RULES.get(rule.get("type"))
                if fn is None:
                    continue
                if rule.get("type") == "merge_data":
                    pattern = rule.get("glob")
                    if pattern is not None and (
                        not isinstance(pattern, str) or not glob_match(rel, pattern)
                    ):
                        continue
                try:
                    changed = fn(data, rule, handler)
                except (KeyError, TypeError, ValueError):
                    changed = False
                if changed:
                    applied.append(name)
            if applied:
                results.append((rel, full, handler, data, applied))

        for rel, full, handler, data, applied in results:
            text = handler.dump(data)
            with open(full, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
            sys.stdout.write(
                json.dumps({"event": "file_updated", "file": rel, "rules_applied": applied})
                + "\n"
            )
    except MigrateError as exc:
        sys.stderr.write("Error: %s\n" % exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
