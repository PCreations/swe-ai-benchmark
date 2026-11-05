#!/usr/bin/env python3
"""Apply transformation rules from a rules.json file to a tree of config files."""

import configparser
import copy
import io
import json
import os
import posixpath
import re
import sys
from collections.abc import Mapping, MutableMapping

from ruamel.yaml import YAML
import tomlkit


class MigrateError(Exception):
    pass


_MISSING = object()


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
        self.seq_detected = seq_offset is not None
        self.map_detected = map_indent is not None
        self.style = None
        if seq_offset is None:
            seq_offset = 0
            seq_indent = map_indent
        seq_indent = max(seq_indent, seq_offset + 2)
        self.style = (map_indent, seq_indent, seq_offset)
        self.yaml.indent(mapping=map_indent, sequence=seq_indent, offset=seq_offset)

    def adopt_style(self, other):
        """Take indentation detected in ``other`` where none was found here."""
        if not isinstance(other, YamlHandler) or other.style is None or self.style is None:
            return
        m, s, o = self.style
        om, os_, oo = other.style
        if not self.map_detected and other.map_detected:
            m = om
            self.map_detected = True
        if not self.seq_detected and other.seq_detected:
            s, o = os_, oo
            self.seq_detected = True
        self.style = (m, s, o)
        self.yaml.indent(mapping=m, sequence=s, offset=o)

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


# Path tokens: ("key", name) | ("all",) | ("index", n) | ("filter", [(k, raw)])


def _parse_selector(body):
    body = body.strip()
    if body == "*":
        return ("all",)
    if re.fullmatch(r"-?\d+", body):
        return ("index", int(body))
    if body.startswith("?"):
        conds = []
        for part in body[1:].split("&"):
            if "=" not in part:
                return ("filter", None)
            k, v = part.split("=", 1)
            conds.append((k.strip(), v.strip()))
        return ("filter", conds)
    return ("key", body)


def parse_path(path):
    """Tokenize a dot/bracket path such as ``a.b[*].c[?x=1].d``."""
    path = str(path)
    tokens = []
    cur = []
    i, n = 0, len(path)
    after_bracket = False
    while i < n:
        c = path[i]
        if c == ".":
            if cur or not after_bracket:
                tokens.append(("key", "".join(cur)))
            cur = []
            after_bracket = False
            i += 1
        elif c == "[":
            j = path.find("]", i + 1)
            if j < 0:
                cur.append(path[i:])
                break
            if cur:
                tokens.append(("key", "".join(cur)))
                cur = []
            tokens.append(_parse_selector(path[i + 1:j]))
            after_bracket = True
            i = j + 1
        else:
            cur.append(c)
            after_bracket = False
            i += 1
    if cur or not after_bracket:
        tokens.append(("key", "".join(cur)))
    return tokens


def _parse_literal(raw):
    if raw == "true":
        return True
    if raw == "false":
        return False
    if raw == "null":
        return None
    if re.fullmatch(r"-?\d+", raw):
        return int(raw)
    if re.fullmatch(r"-?(\d+\.\d*|\.\d+)([eE][-+]?\d+)?|-?\d+[eE][-+]?\d+", raw):
        return float(raw)
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "'\"":
        return raw[1:-1]
    return raw


def _filter_match(element, conds):
    if not isinstance(element, Mapping) or conds is None:
        return False
    for key, raw in conds:
        found = _MISSING
        for k in element.keys():
            if str(k) == key:
                found = element[k]
                break
        if found is _MISSING:
            return False
        expected = _parse_literal(raw)
        plain = to_plain(found)
        if isinstance(expected, (int, float)) and not isinstance(expected, bool) \
                and isinstance(plain, (int, float)) and not isinstance(plain, bool):
            if plain == expected:
                continue
            return False
        if strict_equal(plain, expected):
            continue
        return False
    return True


def resolve_path(data, path, wildcards=False):
    """Return (container, key, captures) for every existing node matching ``path``.

    With ``wildcards`` dotted components ``*`` and ``$name`` match any child.
    """
    tokens = parse_path(path)
    results = []

    def walk(node, idx, captures):
        tok = tokens[idx]
        last = idx == len(tokens) - 1
        matches = []
        kind = tok[0]
        if kind == "key":
            comp = tok[1]
            is_var = wildcards and comp.startswith("$") and len(comp) > 1
            for label, key in _children(node):
                if wildcards and comp == "*":
                    matches.append((key, captures))
                elif is_var:
                    caps = dict(captures)
                    caps[comp[1:]] = label
                    matches.append((key, caps))
                elif comp == label:
                    matches.append((key, captures))
                    break
        elif isinstance(node, list):
            if kind == "all":
                matches = [(i, captures) for i in range(len(node))]
            elif kind == "index":
                i = tok[1]
                if i < 0:
                    i += len(node)
                if 0 <= i < len(node):
                    matches = [(i, captures)]
            elif kind == "filter":
                matches = [
                    (i, captures) for i, el in enumerate(node) if _filter_match(el, tok[1])
                ]
        for key, caps in matches:
            if last:
                results.append((node, key, caps))
            else:
                walk(node[key], idx + 1, caps)

    walk(data, 0, {})
    return results


def _resolve_parent(data, parts):
    node = data
    for part in parts[:-1]:
        if not isinstance(node, Mapping) or part not in node:
            return None
        node = node[part]
    if not isinstance(node, MutableMapping):
        return None
    return node


def _set_value(container, key, new_value, handler):
    if isinstance(handler, TomlHandler) and new_value is None:
        return False
    if strict_equal(container[key], new_value):
        return False
    container[key] = new_value
    return True


def apply_replace_value(data, rule, handler):
    changed = False
    for container, key, _ in resolve_path(data, rule["key"]):
        if _set_value(container, key, handler.convert(rule.get("value")), handler):
            changed = True
    return changed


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


def _rename_key_arrays(data, rule):
    old_tokens = parse_path(rule["old_key"])
    new_tokens = parse_path(rule["new_key"])
    if old_tokens[:-1] != new_tokens[:-1]:
        return False
    if old_tokens[-1][0] != "key" or new_tokens[-1][0] != "key":
        return False
    new_name = new_tokens[-1][1]
    changed = False
    for container, key, _ in resolve_path(data, rule["old_key"]):
        if not isinstance(container, MutableMapping) or key == new_name:
            continue
        _rename_in_place(container, key, new_name)
        changed = True
    return changed


def apply_rename_key(data, rule, handler):
    if "[" in str(rule["old_key"]) or "[" in str(rule["new_key"]):
        return _rename_key_arrays(data, rule)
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


def apply_pattern_replace(data, rule, handler):
    changed = False
    for container, key, caps in resolve_path(data, rule["key_pattern"], wildcards=True):
        new_value = handler.convert(_substitute_deep(rule.get("value"), caps))
        if _set_value(container, key, new_value, handler):
            changed = True
    return changed


def _get_path(data, path):
    matches = resolve_path(data, path)
    if not matches:
        return _MISSING
    container, key, _ = matches[0]
    return container[key]


def apply_template_string(data, rule, handler):
    targets = [
        (c, k) for c, k, _ in resolve_path(data, rule["key"]) if isinstance(c[k], str)
    ]
    if not targets:
        return False
    values = {}
    for name, path in rule["variables"].items():
        v = _get_path(data, path)
        if v is _MISSING:
            return False
        values[name] = v
    new_value = substitute(rule["template"], values)
    changed = False
    for container, key in targets:
        if str(container[key]) != new_value:
            container[key] = new_value
            changed = True
    return changed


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
    changed = False
    for container, key, _ in resolve_path(data, rule["key"]):
        if not check_condition(container[key], rule["condition"]):
            continue
        if _set_value(container, key, handler.convert(rule.get("value")), handler):
            changed = True
    return changed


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


# ------------------------------------------------------------- inheritance

INHERITANCE_EXTS = {
    "json": (".json",),
    "yaml": (".yaml", ".yml"),
    "yml": (".yml",),
    "toml": (".toml",),
    "ini": (".ini",),
}


def load_inheritance_config(path):
    """Return {file extension: [directive key parts]}."""
    err = MigrateError("invalid inheritance config: %s" % path)
    try:
        with open(path, encoding="utf-8") as fh:
            cfg = json.load(fh)
    except (ValueError, UnicodeDecodeError, OSError):
        raise err
    if not isinstance(cfg, dict):
        raise err
    patterns = {}
    for ftype, entry in cfg.items():
        if not isinstance(entry, Mapping):
            raise err
        pattern = entry.get("pattern")
        if not isinstance(pattern, str) or not pattern or "" in _split(pattern):
            raise err
        exts = INHERITANCE_EXTS.get(str(ftype).lower().lstrip("."))
        if exts is None:
            raise err
        for ext in exts:
            # an explicit "yml" entry wins over the "yaml" fallback
            if ext not in patterns or ftype.lower().lstrip(".") == ext[1:]:
                patterns[ext] = _split(pattern)
    return patterns


def _get_directive(data, parts):
    node = data
    for part in parts:
        if not isinstance(node, Mapping):
            return _MISSING
        found = _MISSING
        for k in node.keys():
            if str(k) == part:
                found = node[k]
                break
        if found is _MISSING:
            return _MISSING
        node = found
    return node


def _remove_directive(data, parts):
    """Delete the directive key and any mapping left empty by its removal."""
    chain = [data]
    node = data
    for part in parts[:-1]:
        node = node[part]
        chain.append(node)
    del chain[-1][parts[-1]]
    for depth in range(len(parts) - 1, 0, -1):
        if len(chain[depth]) == 0:
            del chain[depth - 1][parts[depth - 1]]
        else:
            break


def inherit_merge(child, parent, handler):
    """Merge ``parent`` into ``child`` in place; child values win."""
    for key, value in parent.items():
        if key in child:
            if isinstance(child[key], MutableMapping) and isinstance(value, Mapping):
                inherit_merge(child[key], value, handler)
            continue
        new_value = handler.convert(to_plain(value))
        if isinstance(handler, TomlHandler) and new_value is None:
            continue
        child[key] = new_value


class InheritanceResolver:
    def __init__(self, patterns, root, keep_directive=False):
        self.patterns = patterns
        self.root = root
        self.keep_directive = keep_directive

    def _display(self, path):
        return os.path.relpath(path, self.root).replace(os.sep, "/")

    def resolve(self, full, handler, data, stack=()):
        """Resolve inheritance for ``data`` (loaded from ``full``) in place.

        Returns True when the data was modified.
        """
        ext = os.path.splitext(full)[1].lower()
        parts = self.patterns.get(ext)
        if parts is None or not isinstance(data, MutableMapping):
            return False
        directive = _get_directive(data, parts)
        if not isinstance(directive, str) or not directive:
            return False
        me = os.path.normcase(os.path.realpath(full))
        stack = stack + ((me, full),)
        parent_full = os.path.normpath(os.path.join(os.path.dirname(full), directive))
        parent_key = os.path.normcase(os.path.realpath(parent_full))
        seen = [k for k, _ in stack]
        if parent_key in seen:
            start = seen.index(parent_key)
            names = [self._display(f) for _, f in stack[start:]]
            names.append(self._display(parent_full))
            raise MigrateError("circular dependency detected: %s" % " -> ".join(names))
        if not os.path.isfile(parent_full):
            return False
        parent_ext = os.path.splitext(parent_full)[1].lower()
        parent_handler = HANDLERS.get(parent_ext, type(handler))()
        try:
            with open(parent_full, encoding="utf-8") as fh:
                parent_data = parent_handler.load(fh.read())
        except Exception:
            raise MigrateError(
                "failed to parse parent config: %s" % self._display(parent_full)
            )
        if not isinstance(parent_data, Mapping):
            raise MigrateError(
                "failed to parse parent config: %s" % self._display(parent_full)
            )
        self.resolve(parent_full, parent_handler, parent_data, stack)
        if hasattr(handler, "adopt_style"):
            handler.adopt_style(parent_handler)
        inherit_merge(data, parent_data, handler)
        if not self.keep_directive and _get_directive(data, parts) is not _MISSING:
            _remove_directive(data, parts)
        return True


# ---------------------------------------------------------- file relocation

FILE_RULE_TYPES = ("path_rename", "content_rename", "relocate_files")


def is_file_rule(rule):
    return (
        isinstance(rule, Mapping)
        and rule.get("scope") == "file"
        and rule.get("type") in FILE_RULE_TYPES
    )


def expand_braces(pattern):
    """Expand ``{a,b}`` alternatives; raise ValueError on unbalanced braces."""
    depth = 0
    start = None
    for i, c in enumerate(pattern):
        if c == "{":
            if depth == 0:
                start = i
            depth += 1
        elif c == "}":
            if depth == 0:
                raise ValueError("unbalanced brace")
            depth -= 1
            if depth == 0:
                body = pattern[start + 1:i]
                alts, cur, d = [], [], 0
                for ch in body:
                    if ch == "," and d == 0:
                        alts.append("".join(cur))
                        cur = []
                        continue
                    if ch == "{":
                        d += 1
                    elif ch == "}":
                        d -= 1
                    cur.append(ch)
                alts.append("".join(cur))
                head, tail = pattern[:start], pattern[i + 1:]
                out = []
                for alt in alts:
                    out.extend(expand_braces(head + alt + tail))
                return out
    if depth:
        raise ValueError("unbalanced brace")
    return [pattern]


def compile_file_glob(pattern):
    """Return a list of compiled regexes; raise ValueError when invalid."""
    if not isinstance(pattern, str) or not pattern:
        raise ValueError("empty pattern")
    regexes = []
    for alt in expand_braces(pattern):
        alt = alt.replace("\\", "/")
        while alt.startswith("./"):
            alt = alt[2:]
        # reject unterminated character classes
        i = 0
        while i < len(alt):
            if alt[i] == "[":
                j = i + 1
                if j < len(alt) and alt[j] in "!^":
                    j += 1
                if j < len(alt) and alt[j] == "]":
                    j += 1
                k = alt.find("]", j)
                if k < 0:
                    raise ValueError("unterminated character class")
                i = k
            i += 1
        try:
            regexes.append(glob_to_regex(alt))
        except re.error:
            raise ValueError("bad pattern")
    return regexes


_PATH_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")


def compile_path_pattern(pattern):
    """Compile a checkpoint-2 style path pattern.

    ``$var`` / ``${var}`` capture text within a path component, ``*`` matches
    within a component without naming it (captures are positional) and ``**``
    matches any number of components.
    """
    pattern = pattern.replace("\\", "/").strip("/")
    while pattern.startswith("./"):
        pattern = pattern[2:]
    out = []
    seen = set()
    stars = 0
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "$":
            m = _PATH_VAR.match(pattern, i)
            if m:
                name = m.group(1) or m.group(2)
                if name in seen:
                    out.append("(?P=v_%s)" % name)
                else:
                    seen.add(name)
                    out.append("(?P<v_%s>[^/]+)" % name)
                i = m.end()
                continue
        if c == "*":
            if pattern.startswith("**", i):
                j = i
                while j < n and pattern[j] == "*":
                    j += 1
                if (i == 0 or pattern[i - 1] == "/") and j < n and pattern[j] == "/":
                    out.append("(?P<s_%d>(?:[^/]+/)*)" % stars)
                    j += 1
                else:
                    out.append("(?P<s_%d>.*)" % stars)
                stars += 1
                i = j
                continue
            out.append("(?P<s_%d>[^/]*)" % stars)
            stars += 1
            i += 1
            continue
        if c == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("^" + "".join(out) + "$", re.DOTALL)


def match_path_pattern(regex, rel):
    m = regex.match(rel)
    if m is None:
        return None
    variables, stars = {}, []
    for key, value in m.groupdict().items():
        if key.startswith("v_"):
            variables[key[2:]] = value
    idx = 0
    while "s_%d" % idx in m.groupdict():
        stars.append(m.group("s_%d" % idx))
        idx += 1
    return variables, stars


def fill_template(template, variables, stars=()):
    """Substitute ``${var}``, ``$var`` and positional ``*`` in a path template."""
    star_iter = iter(stars)
    out = []
    i, n = 0, len(template)
    while i < n:
        c = template[i]
        if c == "$":
            m = _PATH_VAR.match(template, i)
            if m:
                name = m.group(1) or m.group(2)
                if name in variables:
                    out.append(_stringify(variables[name]))
                else:
                    out.append(m.group(0))
                i = m.end()
                continue
        if c == "*":
            j = i
            while j < n and template[j] == "*":
                j += 1
            value = next(star_iter, None)
            out.append(template[i:j] if value is None else value)
            i = j
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _uses_placeholders(template):
    return bool(_PATH_VAR.search(template)) or "*" in template


def normalize_rel(path):
    path = path.replace("\\", "/")
    norm = posixpath.normpath(path)
    if norm in ("", ".") or norm.startswith("../") or norm == ".." or norm.startswith("/"):
        raise MigrateError("destination outside target directory: %s" % path)
    return norm


def validate_file_rule(name, rule):
    rtype = rule["type"]

    def fail(msg):
        raise MigrateError("invalid rule '%s' (type %s): %s" % (name, rtype, msg))

    if rtype == "path_rename":
        for field in ("path_pattern", "new_path"):
            if not isinstance(rule.get(field), str) or not rule[field]:
                fail("missing required field '%s'" % field)
    elif rtype == "content_rename":
        if not isinstance(rule.get("file_pattern"), str):
            fail("missing required field 'file_pattern'")
        try:
            compile_file_glob(rule["file_pattern"])
        except ValueError:
            raise MigrateError(
                "invalid file pattern in rule '%s': %s" % (name, rule["file_pattern"])
            )
        variables = rule.get("variables", {})
        if not isinstance(variables, Mapping):
            fail("'variables' must be an object")
        for var, path in variables.items():
            if not isinstance(path, str):
                fail("variable '%s' must be a string key path" % var)
        if not isinstance(rule.get("new_path"), str) or not rule["new_path"]:
            fail("missing required field 'new_path'")
    elif rtype == "relocate_files":
        if not isinstance(rule.get("source_pattern"), str) or not rule["source_pattern"]:
            fail("missing required field 'source_pattern'")
        if not isinstance(rule.get("destination"), str):
            fail("missing required field 'destination'")


def _plan_rule(rule, state):
    """Return [(src, dst)] for one file rule given the current virtual state."""
    rtype = rule["type"]
    moves = []
    if rtype == "path_rename":
        regex = compile_path_pattern(rule["path_pattern"])
        for cur in sorted(state):
            m = match_path_pattern(regex, cur)
            if m is None:
                continue
            dst = fill_template(rule["new_path"], m[0], m[1])
            moves.append((cur, normalize_rel(dst)))
    elif rtype == "relocate_files":
        regex = compile_path_pattern(rule["source_pattern"])
        dest = rule["destination"].replace("\\", "/")
        last = dest.rsplit("/", 1)[-1]
        as_file = (
            not dest.endswith("/")
            and _uses_placeholders(last)
            and os.path.splitext(last)[1].lower() in HANDLERS
        )
        for cur in sorted(state):
            m = match_path_pattern(regex, cur)
            if m is None:
                continue
            filled = fill_template(dest, m[0], m[1])
            if as_file:
                dst = filled
            else:
                dst = posixpath.join(filled.rstrip("/"), posixpath.basename(cur)) \
                    if filled.strip("/") else posixpath.basename(cur)
            moves.append((cur, normalize_rel(dst)))
    elif rtype == "content_rename":
        regexes = compile_file_glob(rule["file_pattern"])
        variables = rule.get("variables", {})
        for cur in sorted(state):
            if not any(r.match(cur) for r in regexes):
                continue
            data = state[cur]["data"]
            values = {}
            ok = True
            for var, path in variables.items():
                try:
                    v = _get_path(data, path)
                except (KeyError, TypeError, ValueError, IndexError):
                    v = _MISSING
                if v is _MISSING or v is None or isinstance(to_plain(v), (dict, list)):
                    ok = False
                    break
                values[var] = v
            if not ok:
                continue
            dst = substitute(rule["new_path"], values)
            moves.append((cur, normalize_rel(posixpath.join(posixpath.dirname(cur), dst))))
    return [(s, d) for s, d in moves if s != d]


def plan_relocations(ordered_file_rules, state, target, originals):
    """Apply file rules to the virtual ``state`` ({path: record}).

    Returns the list of (src, dst) moves in execution order.  Raises
    MigrateError on any destination collision before anything is touched.
    """
    vacated = set()
    all_moves = []
    for _name, rule in ordered_file_rules:
        moves = _plan_rule(rule, state)
        seen = set()
        for src, dst in moves:
            occupied = dst in state or (
                dst not in vacated
                and dst not in originals
                and os.path.lexists(os.path.join(target, dst))
            )
            if dst in seen or occupied:
                raise MigrateError("destination already exists: %s" % dst)
            seen.add(dst)
        for src, dst in moves:
            state[dst] = state.pop(src)
            vacated.add(src)
            vacated.discard(dst)
        all_moves.extend(moves)
    return all_moves


def _remove_empty_dirs(target, rel_dir):
    while rel_dir and rel_dir != ".":
        full = os.path.join(target, rel_dir)
        try:
            os.rmdir(full)
        except OSError:
            return
        rel_dir = posixpath.dirname(rel_dir)


def update_inheritance_references(state, patterns, moved_map):
    """Rewrite directives whose relative target changed. Returns updated paths."""
    updated = []
    for cur in sorted(state):
        record = state[cur]
        orig = record["rel"]
        ext = os.path.splitext(orig)[1].lower()
        parts = patterns.get(ext)
        data = record["data"]
        if parts is None or not isinstance(data, MutableMapping):
            continue
        directive = _get_directive(data, parts)
        if not isinstance(directive, str) or not directive:
            continue
        ref_old = posixpath.normpath(
            posixpath.join(posixpath.dirname(orig), directive.replace("\\", "/"))
        )
        if ref_old == ".." or ref_old.startswith("../") or ref_old.startswith("/"):
            continue  # outside the target directory
        ref_new = moved_map.get(ref_old, ref_old)
        if ref_new == ref_old and cur == orig:
            continue
        new_ref = posixpath.relpath(ref_new, posixpath.dirname(cur) or ".")
        if posixpath.normpath(directive.replace("\\", "/")) == new_ref:
            continue
        node = data
        for part in parts[:-1]:
            node = next(node[k] for k in node.keys() if str(k) == part)
        key = next(k for k in node.keys() if str(k) == parts[-1])
        node[key] = new_ref
        updated.append(cur)
    return updated


# -------------------------------------------------------------- validation

def is_validation_rule(rule):
    return isinstance(rule, Mapping) and rule.get("scope") == "validation"


def resolve_concrete(data, path):
    """Return [(value, concrete_path)] for every node matching ``path``.

    The concrete path spells out the actual array indices that matched, e.g.
    ``services[*].port`` -> ``services[1].port``.
    """
    tokens = parse_path(path)
    results = []

    def walk(node, idx, shown):
        tok = tokens[idx]
        last = idx == len(tokens) - 1
        matches = []
        kind = tok[0]
        if kind == "key":
            for label, key in _children(node):
                if label == tok[1]:
                    matches.append((key, (shown + "." if shown else "") + label))
                    break
        elif isinstance(node, list):
            if kind == "all":
                idxs = range(len(node))
            elif kind == "index":
                i = tok[1] + len(node) if tok[1] < 0 else tok[1]
                idxs = [i] if 0 <= i < len(node) else []
            elif kind == "filter":
                idxs = [i for i, el in enumerate(node) if _filter_match(el, tok[1])]
            else:
                idxs = []
            matches = [(i, "%s[%d]" % (shown, i)) for i in idxs]
        for key, label in matches:
            if last:
                results.append((node[key], label))
            else:
                walk(node[key], idx + 1, label)

    walk(data, 0, "")
    return results


def type_name(value):
    value = to_plain(value)
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "string"


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _show_value(value):
    value = to_plain(value)
    if isinstance(value, str):
        return "'%s'" % value
    return _stringify(value)


def _check_require_keys(data, rule):
    errors = []
    for key in rule.get("keys") or []:
        if not resolve_concrete(data, key):
            errors.append("missing required key: %s" % key)
    return errors


def _check_validate_type(data, rule):
    expected = rule.get("expected_type")
    errors = []
    for value, shown in resolve_concrete(data, rule["key"]):
        got = type_name(value)
        if got != expected:
            errors.append("expected type %s at key '%s', got %s" % (expected, shown, got))
    return errors


def _check_constraint(value, shown, constraint):
    errors = []
    plain = to_plain(value)
    if "enum" in constraint:
        allowed = constraint["enum"] or []
        if not any(strict_equal(plain, a) or (_is_number(plain) and _is_number(a)
                                             and plain == a) for a in allowed):
            errors.append("value %s at key '%s' not in allowed values: [%s]" % (
                _show_value(plain), shown, ", ".join(_stringify(a) for a in allowed)))
    if _is_number(plain):
        if "min" in constraint and _is_number(constraint["min"]) \
                and plain < constraint["min"]:
            errors.append("value %s at key '%s' is less than min: %s" % (
                _stringify(plain), shown, _stringify(constraint["min"])))
        if "max" in constraint and _is_number(constraint["max"]) \
                and plain > constraint["max"]:
            errors.append("value %s at key '%s' exceeds max: %s" % (
                _stringify(plain), shown, _stringify(constraint["max"])))
    if "pattern" in constraint:
        text = _stringify(plain)
        if re.search(constraint["pattern"], text) is None:
            errors.append("value '%s' at key '%s' does not match pattern: %s" % (
                text, shown, constraint["pattern"]))
    if isinstance(plain, (str, list)):
        length = len(plain)
        lmin, lmax = constraint.get("length_min"), constraint.get("length_max")
        if _is_number(lmin) and length < lmin:
            errors.append("value at key '%s' length %d is less than min length: %s" % (
                shown, length, _stringify(lmin)))
        if _is_number(lmax) and length > lmax:
            errors.append("value at key '%s' length %d exceeds max length: %s" % (
                shown, length, _stringify(lmax)))
    return errors


def _check_validate_value(data, rule):
    constraint = rule.get("constraint") or {}
    errors = []
    for value, shown in resolve_concrete(data, rule["key"]):
        errors.extend(_check_constraint(value, shown, constraint))
    return errors


def _check_unique_array_values(data, rule):
    field = rule["field"]
    errors = []
    for array, shown in resolve_concrete(data, rule["array_path"]):
        if not isinstance(array, list):
            continue
        seen, dupes = set(), []
        for element in array:
            matches = resolve_concrete(element, field)
            if not matches:
                continue
            plain = to_plain(matches[0][0])
            ident = json.dumps([type_name(plain), plain], sort_keys=True, default=str)
            if ident in seen:
                if ident not in {d[0] for d in dupes}:
                    dupes.append((ident, plain))
            else:
                seen.add(ident)
        if dupes:
            errors.append("duplicate values for field '%s' in array at '%s': %s" % (
                field, shown, ", ".join(_stringify(v) for _, v in dupes)))
    return errors


VALIDATORS = {
    "require_keys": _check_require_keys,
    "validate_type": _check_validate_type,
    "validate_value": _check_validate_value,
    "unique_array_values": _check_unique_array_values,
}


def validate_validation_rule(name, rule):
    rtype = rule.get("type")

    def fail(msg):
        raise MigrateError("invalid rule '%s' (type %s): %s" % (name, rtype, msg))

    if rtype not in VALIDATORS:
        fail("unknown validation rule type")
    if rtype == "require_keys":
        keys = rule.get("keys")
        if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
            fail("'keys' must be a list of strings")
    elif rtype in ("validate_type", "validate_value"):
        if not isinstance(rule.get("key"), str) or not rule["key"]:
            fail("missing required field 'key'")
        if rtype == "validate_type":
            if rule.get("expected_type") not in (
                    "string", "number", "boolean", "array", "object", "null"):
                fail("invalid 'expected_type'")
        else:
            constraint = rule.get("constraint")
            if not isinstance(constraint, Mapping):
                fail("'constraint' must be an object")
            if "pattern" in constraint:
                try:
                    re.compile(constraint["pattern"])
                except (re.error, TypeError) as exc:
                    fail("invalid regex in 'pattern': %s" % exc)
    elif rtype == "unique_array_values":
        for field in ("array_path", "field"):
            if not isinstance(rule.get(field), str) or not rule[field]:
                fail("missing required field '%s'" % field)


def run_validation(validation_rules, parsed):
    """Return a list of validation_failed events (empty when all pass)."""
    events = []
    for rel, _full, _handler, data in parsed:
        for name, rule in validation_rules:
            try:
                errors = VALIDATORS[rule["type"]](data, rule)
            except (KeyError, TypeError, ValueError):
                errors = []
            for error in errors:
                events.append({"event": "validation_failed", "file": rel,
                               "rule": name, "error": error})
    return events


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


USAGE = "Usage: python migrate.py RULES_FILE TARGET_DIR [--inheritance INHERITANCE_FILE]\n"


def parse_args(argv):
    positional = []
    inheritance = None
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--inheritance":
            if i + 1 >= len(argv) or inheritance is not None:
                return None
            inheritance = argv[i + 1]
            i += 2
            continue
        if arg.startswith("--inheritance="):
            if inheritance is not None:
                return None
            inheritance = arg.split("=", 1)[1]
        else:
            positional.append(arg)
        i += 1
    if len(positional) != 2:
        return None
    return positional[0], positional[1], inheritance


def main(argv):
    args = parse_args(argv)
    if args is None:
        sys.stderr.write(USAGE)
        return 1
    rules_path, target, inheritance_path = args
    try:
        rules = load_rules(rules_path)
        file_rules = []
        validation_rules = []
        for name in sorted(rules):
            if is_validation_rule(rules[name]):
                validate_validation_rule(name, rules[name])
                validation_rules.append((name, rules[name]))
            elif is_file_rule(rules[name]):
                validate_file_rule(name, rules[name])
                file_rules.append((name, rules[name]))
            else:
                validate_rule(name, rules[name])
        resolver = None
        patterns = None
        if inheritance_path is not None:
            patterns = load_inheritance_config(inheritance_path)
            # Directives are kept when files may move so references can be fixed.
            resolver = InheritanceResolver(patterns, target, keep_directive=bool(file_rules))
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
        inherited = set()
        if resolver is not None:
            for rel, full, handler, data in parsed:
                if resolver.resolve(full, handler, data):
                    inherited.add(rel)

        failures = run_validation(validation_rules, parsed)
        if failures:
            for event in failures:
                sys.stdout.write(json.dumps(event) + "\n")
            return 1

        for rel, full, handler, data in parsed:
            applied = []
            for name, rule in ordered:
                if not isinstance(rule, Mapping) or is_file_rule(rule) \
                        or is_validation_rule(rule):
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
            if applied or rel in inherited:
                results.append((rel, full, handler, data, applied))

        # Plan (and validate) every relocation before touching the disk.
        state = {
            rel: {"rel": rel, "handler": handler, "data": data}
            for rel, full, handler, data in parsed
        }
        moves = []
        ref_updates = []
        if file_rules:
            originals = set(state)
            moves = plan_relocations(file_rules, state, target, originals)
            if patterns is not None:
                moved_map = {rec["rel"]: cur for cur, rec in state.items()
                             if rec["rel"] != cur}
                ref_updates = update_inheritance_references(state, patterns, moved_map)

        for rel, full, handler, data, applied in results:
            text = handler.dump(data)
            with open(full, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
            sys.stdout.write(
                json.dumps({"event": "file_updated", "file": rel, "rules_applied": applied})
                + "\n"
            )

        for src, dst in moves:
            dst_full = os.path.join(target, *dst.split("/"))
            os.makedirs(os.path.dirname(dst_full), exist_ok=True)
            os.rename(os.path.join(target, *src.split("/")), dst_full)
            _remove_empty_dirs(target, posixpath.dirname(src))
            sys.stdout.write(
                json.dumps({"event": "file_relocated", "from": src, "to": dst}) + "\n"
            )

        for cur in ref_updates:
            record = state[cur]
            text = record["handler"].dump(record["data"])
            with open(os.path.join(target, *cur.split("/")), "w",
                      encoding="utf-8", newline="") as fh:
                fh.write(text)
            sys.stdout.write(
                json.dumps({"event": "file_updated", "file": cur, "rules_applied": [],
                            "reason": "inheritance_reference_update"})
                + "\n"
            )
    except MigrateError as exc:
        sys.stderr.write("Error: %s\n" % exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
