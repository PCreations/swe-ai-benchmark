#!/usr/bin/env python3
"""Apply transformation rules from a rules.json file to a tree of config files."""

from __future__ import annotations

import configparser
import io
import json
import os
import posixpath
import re
import sys
from pathlib import Path

SUPPORTED_EXTENSIONS = {
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".ini": "ini",
}


class ParseError(Exception):
    pass


# --------------------------------------------------------------------------- glob


def glob_to_regex(pattern: str) -> re.Pattern:
    """Translate a Unix shell-style glob (with ``**`` support) to a regex.

    ``*`` and ``?`` never cross ``/``; ``**/`` matches zero or more directories.
    """
    i, n = 0, len(pattern)
    out = []
    while i < n:
        ch = pattern[i]
        if ch == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                # '**'
                j = i + 2
                if j < n and pattern[j] == "/":
                    out.append("(?:.*/)?")
                    i = j + 1
                else:
                    out.append(".*")
                    i = j
                continue
            out.append("[^/]*")
        elif ch == "?":
            out.append("[^/]")
        elif ch == "[":
            j = i + 1
            if j < n and pattern[j] in "!^":
                j += 1
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                j += 1
            if j >= n:
                out.append(re.escape(ch))
            else:
                body = pattern[i + 1 : j]
                if body and body[0] in "!^":
                    body = "^" + body[1:]
                body = body.replace("\\", "\\\\")
                out.append("[" + body + "]")
                i = j
        else:
            out.append(re.escape(ch))
        i += 1
    return re.compile("^" + "".join(out) + r"\Z")


def glob_match(rel_path: str, pattern: str) -> bool:
    if pattern.startswith("./"):
        pattern = pattern[2:]
    return bool(glob_to_regex(pattern).match(rel_path))


# --------------------------------------------------------------------------- helpers


def to_plain(obj):
    """Convert library-specific containers into plain python for comparison."""
    if hasattr(obj, "unwrap"):  # tomlkit items
        try:
            obj = obj.unwrap()
        except Exception:
            pass
    if isinstance(obj, dict):
        return {str(k): to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_plain(v) for v in obj]
    return obj


def snapshot(data) -> str:
    return json.dumps(to_plain(data), default=str, sort_keys=False)


def split_key(key: str) -> list[str]:
    return key.split(".")


def resolve_parent(data, parts, create=False):
    """Return the mapping containing the final key of ``parts`` or None."""
    cur = data
    for part in parts[:-1]:
        if not isinstance(cur, dict):
            return None
        if part not in cur:
            if not create:
                return None
            cur[part] = {}
        cur = cur[part]
    if not isinstance(cur, dict):
        return None
    return cur


def contains_none(value) -> bool:
    if value is None:
        return True
    if isinstance(value, dict):
        return any(contains_none(v) for v in value.values())
    if isinstance(value, list):
        return any(contains_none(v) for v in value)
    return False


# --------------------------------------------------------------------------- rules


def apply_replace_value(data, rule, fmt):
    key = rule.get("key")
    if not isinstance(key, str):
        return
    value = rule.get("value")
    if fmt == "toml" and contains_none(value):
        return  # TOML cannot represent null
    if has_brackets(key):
        for parent, k in find_key_matches(data, key):
            parent[k] = value
        return
    parts = split_key(key)
    parent = resolve_parent(data, parts)
    if parent is None or parts[-1] not in parent:
        return
    parent[parts[-1]] = value


def _rename_in_place(mapping, old, new):
    """Rename key ``old`` to ``new`` within one mapping, keeping its position."""
    value = mapping[old]
    if hasattr(mapping, "insert") and not hasattr(mapping, "unwrap"):
        # ruamel CommentedMap supports positional insert
        pos = list(mapping.keys()).index(old)
        del mapping[old]
        if new in mapping:
            del mapping[new]
            pos = min(pos, len(mapping))
        mapping.insert(pos, new, value)
        return
    if type(mapping) is dict:
        items = [(new if k == old else k, v) for k, v in mapping.items() if k != new]
        mapping.clear()
        mapping.update(items)
        return
    # tomlkit containers & others: pop and re-add
    del mapping[old]
    mapping[new] = value


def apply_rename_key(data, rule, fmt):
    old_key, new_key = rule.get("old_key"), rule.get("new_key")
    if not isinstance(old_key, str) or not isinstance(new_key, str):
        return
    if old_key == new_key:
        return
    if has_brackets(old_key) or has_brackets(new_key):
        old_segs = _split_outside_brackets(old_key)
        new_segs = _split_outside_brackets(new_key)
        if (
            old_segs[:-1] != new_segs[:-1]
            or has_brackets(new_segs[-1])
            or has_brackets(old_segs[-1])
        ):
            return
        old_name, new_name = old_segs[-1], new_segs[-1]
        parent_path = ".".join(old_segs[:-1])
        for parent, k in find_key_matches(data, parent_path):
            mapping = parent[k]
            if isinstance(mapping, dict) and old_name in mapping:
                _rename_in_place(mapping, old_name, new_name)
        return
    old_parts, new_parts = split_key(old_key), split_key(new_key)
    old_parent = resolve_parent(data, old_parts)
    if old_parent is None or old_parts[-1] not in old_parent:
        return
    # Renaming a key to a path inside itself is not meaningful.
    if new_parts[: len(old_parts)] == old_parts:
        return
    if old_parts[:-1] == new_parts[:-1]:
        _rename_in_place(old_parent, old_parts[-1], new_parts[-1])
        return
    # Verify the destination is reachable before mutating anything.
    cur = data
    for part in new_parts[:-1]:
        if not isinstance(cur, dict):
            return
        if part not in cur:
            break
        cur = cur[part]
    else:
        if not isinstance(cur, dict):
            return
    value = old_parent[old_parts[-1]]
    if hasattr(value, "unwrap"):
        value = value.unwrap()
    del old_parent[old_parts[-1]]
    new_parent = resolve_parent(data, new_parts, create=True)
    new_parent[new_parts[-1]] = value


def deep_merge(target, source):
    for key, value in source.items():
        if isinstance(value, dict) and key in target and isinstance(target[key], dict):
            deep_merge(target[key], value)
        else:
            target[key] = value


def apply_merge_data(data, rule, fmt):
    payload = rule.get("data")
    if not isinstance(payload, dict):
        return
    if fmt == "toml" and contains_none(payload):
        return
    deep_merge(data, payload)


# --------------------------------------------------------------------------- checkpoint 2 rules

VAR_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def stringify(value) -> str:
    value = to_plain(value)
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def substitute(text: str, variables: dict) -> str:
    def repl(m):
        name = m.group(1)
        if name in variables:
            return variables[name]
        return m.group(0)

    return VAR_REF.sub(repl, text)


def substitute_value(value, variables):
    if isinstance(value, str):
        return substitute(value, variables)
    if isinstance(value, dict):
        return {k: substitute_value(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute_value(v, variables) for v in value]
    return value


def _children(node):
    """Yield (component_string, key) pairs for a container node."""
    if isinstance(node, dict):
        for k in list(node.keys()):
            yield str(k), k
    elif isinstance(node, list):
        for i in range(len(node)):
            yield str(i), i


def _lookup_child(node, part):
    """Return (found, key) for a literal path component."""
    if isinstance(node, dict):
        if part in node:
            return True, part
        return False, None
    if isinstance(node, list):
        if part.isdigit():
            idx = int(part)
            if idx < len(node):
                return True, idx
        return False, None
    return False, None


def get_path(data, key: str):
    """Return (found, value) for a dotted path (supports list indices)."""
    if has_brackets(key):
        matches = find_key_matches(data, key)
        if not matches:
            return False, None
        parent, k = matches[0]
        return True, parent[k]
    cur = data
    for part in split_key(key):
        found, k = _lookup_child(cur, part)
        if not found:
            return False, None
        cur = cur[k]
    return True, cur


def get_parent_and_key(data, key: str):
    parts = split_key(key)
    cur = data
    for part in parts[:-1]:
        found, k = _lookup_child(cur, part)
        if not found:
            return None, None
        cur = cur[k]
    found, k = _lookup_child(cur, parts[-1])
    if not found:
        return None, None
    return cur, k


def _split_outside_brackets(pattern: str) -> list[str]:
    parts, buf, depth = [], [], 0
    for ch in pattern:
        if ch == "[":
            depth += 1
        elif ch == "]" and depth:
            depth -= 1
        if ch == "." and depth == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))
    return parts


_PART_RE = re.compile(r"^(.*?)((?:\[[^\[\]]*\])+)$")
_INT_RE = re.compile(r"^-?\d+$")
_FLOAT_RE = re.compile(r"^-?(\d+\.\d*|\.\d+|\d+)([eE][-+]?\d+)?$")


def _parse_filter_value(raw: str):
    if raw == "true":
        return True
    if raw == "false":
        return False
    if raw == "null":
        return None
    if _INT_RE.match(raw):
        return int(raw)
    if _FLOAT_RE.match(raw):
        try:
            return float(raw)
        except ValueError:
            pass
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        return raw[1:-1]
    return raw


def _parse_bracket(content: str):
    content = content.strip()
    if content == "*":
        return ("all",)
    if content.isdigit():
        return ("idx", int(content))
    if content.startswith("?"):
        conds = []
        for cond in content[1:].split("&"):
            if "=" not in cond:
                return ("never",)
            k, v = cond.split("=", 1)
            conds.append((k.strip(), v.strip(), _parse_filter_value(v.strip())))
        if not conds:
            return ("never",)
        return ("filter", conds)
    return ("never",)


def parse_path(pattern: str, literal: bool = False) -> list[tuple]:
    """Parse a dotted path with optional bracket selectors into segments.

    Segment kinds: lit (dict key / list digit), star, cap (``$name``),
    all (``[*]``), idx (``[n]``), filter (``[?k=v&...]``), never.
    """
    segs = []
    for part in _split_outside_brackets(pattern):
        m = _PART_RE.match(part)
        if m:
            name, brackets = m.group(1), m.group(2)
        else:
            name, brackets = part, ""
        if name or not brackets:
            if not literal and name == "*":
                segs.append(("star",))
            elif not literal and name.startswith("$") and len(name) > 1:
                segs.append(("cap", name[1:]))
            else:
                segs.append(("lit", name))
        for content in re.findall(r"\[([^\[\]]*)\]", brackets):
            segs.append(_parse_bracket(content))
    return segs


def has_brackets(path: str) -> bool:
    return "[" in path


def _filter_matches(element, conds) -> bool:
    if not isinstance(element, dict):
        return False
    for key, raw, typed in conds:
        if key not in element:
            return False
        actual = element[key]
        if _strict_equal(actual, typed):
            continue
        plain = to_plain(actual)
        if isinstance(plain, str) and plain == raw:
            continue
        return False
    return True


def walk_path(data, segs):
    """Return list of (parent, key, captures) for every location matching ``segs``."""
    results = []

    def walk(node, idx, captures):
        seg = segs[idx]
        kind = seg[0]
        last = idx == len(segs) - 1
        candidates = []
        if kind in ("star", "cap"):
            for comp, k in _children(node):
                caps = captures
                if kind == "cap":
                    name = seg[1]
                    if name in captures and captures[name] != comp:
                        continue
                    caps = dict(captures)
                    caps[name] = comp
                candidates.append((k, caps))
        elif kind == "lit":
            found, k = _lookup_child(node, seg[1])
            if found:
                candidates.append((k, captures))
        elif kind == "all":
            if isinstance(node, list):
                candidates = [(i, captures) for i in range(len(node))]
        elif kind == "idx":
            if isinstance(node, list) and seg[1] < len(node):
                candidates.append((seg[1], captures))
        elif kind == "filter":
            if isinstance(node, list):
                candidates = [
                    (i, captures) for i, el in enumerate(node) if _filter_matches(el, seg[1])
                ]
        for k, caps in candidates:
            if last:
                results.append((node, k, caps))
            else:
                child = node[k]
                if isinstance(child, (dict, list)):
                    walk(child, idx + 1, caps)

    if isinstance(data, (dict, list)) and segs:
        walk(data, 0, {})
    return results


def find_pattern_matches(data, pattern: str):
    """Return list of (parent, key, captures) for every path matching ``pattern``."""
    return walk_path(data, parse_path(pattern))


def find_key_matches(data, key: str):
    """Literal key path (no wildcards) with optional bracket selectors."""
    return [(p, k) for p, k, _ in walk_path(data, parse_path(key, literal=True))]


def apply_pattern_replace(data, rule, fmt):
    pattern = rule.get("key_pattern")
    if not isinstance(pattern, str) or not pattern:
        return
    raw = rule.get("value")
    for parent, key, caps in find_pattern_matches(data, pattern):
        value = substitute_value(raw, caps)
        if fmt == "toml" and contains_none(value):
            continue
        parent[key] = value


def apply_template_string(data, rule, fmt):
    key = rule.get("key")
    template = rule.get("template")
    variables = rule.get("variables")
    if not isinstance(key, str) or not isinstance(template, str) or not isinstance(variables, dict):
        return
    if has_brackets(key):
        targets = find_key_matches(data, key)
    else:
        parent, k = get_parent_and_key(data, key)
        targets = [] if parent is None else [(parent, k)]
    targets = [(p, k) for p, k in targets if isinstance(to_plain(p[k]), str)]
    if not targets:
        return
    values = {}
    for name, path in variables.items():
        found, val = get_path(data, path)
        if not found:
            return
        values[name] = stringify(val)
    result = substitute(template, values)
    for parent, k in targets:
        parent[k] = result


def _strict_equal(a, b) -> bool:
    a, b = to_plain(a), to_plain(b)
    if type(a) is bool or type(b) is bool:
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_strict_equal(a[x], b[x]) for x in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_strict_equal(x, y) for x, y in zip(a, b))
    return a == b


def condition_holds(condition: dict, current) -> bool:
    if "current_value_equals" in condition:
        if not _strict_equal(current, condition["current_value_equals"]):
            return False
    if "current_value_not_equals" in condition:
        if _strict_equal(current, condition["current_value_not_equals"]):
            return False
    if "current_value_matches" in condition:
        if not re.search(condition["current_value_matches"], stringify(current)):
            return False
    return True


def apply_conditional_replace(data, rule, fmt):
    key = rule.get("key")
    condition = rule.get("condition")
    if not isinstance(key, str) or not isinstance(condition, dict):
        return
    value = rule.get("value")
    if fmt == "toml" and contains_none(value):
        return
    if has_brackets(key):
        targets = find_key_matches(data, key)
    else:
        parent, k = get_parent_and_key(data, key)
        targets = [] if parent is None else [(parent, k)]
    for parent, k in targets:
        if condition_holds(condition, parent[k]):
            parent[k] = value


CONDITION_TYPES = ("current_value_equals", "current_value_not_equals", "current_value_matches")


def validate_rule(name: str, rule) -> str | None:
    """Return an error message if ``rule`` is invalid, else None."""
    if not isinstance(rule, dict):
        return None
    rtype = rule.get("type")
    if rtype == "pattern_replace":
        if "key_pattern" not in rule:
            return "missing required field 'key_pattern'"
        if not isinstance(rule["key_pattern"], str) or not rule["key_pattern"]:
            return "'key_pattern' must be a non-empty string"
    elif rtype == "template_string":
        if "template" not in rule:
            return "missing required field 'template'"
        if not isinstance(rule["template"], str):
            return "'template' must be a string"
        if "variables" not in rule:
            return "missing required field 'variables'"
        variables = rule["variables"]
        if not isinstance(variables, dict):
            return "'variables' must be an object mapping names to key paths"
        for var, path in variables.items():
            if not isinstance(path, str):
                return f"variable '{var}' must be a string key path"
    elif rtype == "conditional_replace":
        if "condition" not in rule:
            return "missing required field 'condition'"
        condition = rule["condition"]
        if not isinstance(condition, dict):
            return "'condition' must be an object"
        if not any(c in condition for c in CONDITION_TYPES):
            return "'condition' must contain at least one of " + ", ".join(CONDITION_TYPES)
        if "current_value_matches" in condition:
            pattern = condition["current_value_matches"]
            if not isinstance(pattern, str):
                return "'current_value_matches' must be a regex string"
            try:
                re.compile(pattern)
            except re.error as exc:
                return f"invalid regex in 'current_value_matches': {exc}"
    return None


RULE_HANDLERS = {
    "replace_value": apply_replace_value,
    "rename_key": apply_rename_key,
    "merge_data": apply_merge_data,
    "pattern_replace": apply_pattern_replace,
    "template_string": apply_template_string,
    "conditional_replace": apply_conditional_replace,
}


# --------------------------------------------------------------------------- formats


class JsonHandler:
    def load(self, text):
        try:
            data = json.loads(text)
        except (ValueError, RecursionError) as exc:
            raise ParseError(str(exc)) from exc
        indent = None
        m = re.search(r"\n([ \t]+)\S", text)
        if m:
            ws = m.group(1)
            indent = ws if "\t" in ws else len(ws)
        elif "\n" in text.strip():
            indent = 0
        self.indent = indent
        self.trailing_newline = text.endswith("\n")
        return data

    def dump(self, data):
        if self.indent is None:
            out = json.dumps(data, ensure_ascii=False)
        else:
            out = json.dumps(data, indent=self.indent, ensure_ascii=False)
        if self.trailing_newline:
            out += "\n"
        return out


class YamlHandler:
    def __init__(self):
        from ruamel.yaml import YAML

        self.yaml = YAML(typ="rt")
        self.yaml.preserve_quotes = True
        self.yaml.width = 4096

    def load(self, text):
        try:
            data = self.yaml.load(text)
        except Exception as exc:  # ruamel raises a variety of errors
            raise ParseError(str(exc)) from exc
        self._detect_indent(text)
        if data is None:
            from ruamel.yaml.comments import CommentedMap

            data = CommentedMap()
        return data

    def _detect_indent(self, text):
        mapping_indent = None
        seq_indent = None
        offset = None
        lines = text.splitlines()
        for idx, line in enumerate(lines):
            stripped = line.lstrip(" ")
            if not stripped or stripped.startswith("#"):
                continue
            ind = len(line) - len(stripped)
            if not stripped.endswith(":") or stripped.startswith("- "):
                continue
            # look at the next significant line
            for nxt in lines[idx + 1 :]:
                s = nxt.lstrip(" ")
                if not s or s.startswith("#"):
                    continue
                nind = len(nxt) - len(s)
                if nind < ind:
                    break
                if s.startswith("- ") or s == "-":
                    if seq_indent is None:
                        off = nind - ind
                        offset = off
                        seq_indent = off + 2
                elif nind > ind and mapping_indent is None:
                    mapping_indent = nind - ind
                break
            if mapping_indent is not None and seq_indent is not None:
                break
        mapping_indent = mapping_indent or 2
        if seq_indent is None:
            seq_indent, offset = 2, 0
        if seq_indent < offset + 2:
            seq_indent = offset + 2
        self.yaml.indent(mapping=mapping_indent, sequence=seq_indent, offset=offset)

    def dump(self, data):
        buf = io.StringIO()
        self.yaml.dump(data, buf)
        return buf.getvalue()


class TomlHandler:
    def load(self, text):
        import tomlkit

        try:
            return tomlkit.parse(text)
        except Exception as exc:
            raise ParseError(str(exc)) from exc

    def dump(self, data):
        import tomlkit

        return tomlkit.dumps(data)


class IniHandler:
    """INI handled as {section: {key: value}}; top-level scalars live in DEFAULT."""

    def load(self, text):
        parser = self._parser()
        try:
            parser.read_string(text)
        except configparser.Error as exc:
            raise ParseError(str(exc)) from exc
        self.trailing_newline = text.endswith("\n")
        data = {}
        for key, value in parser.defaults().items():
            data[key] = value
        for section in parser.sections():
            # Only keys declared in the section itself (not inherited defaults).
            data[section] = dict(parser._sections[section])  # noqa: SLF001
        return data

    @staticmethod
    def _parser():
        parser = configparser.ConfigParser(interpolation=None)
        parser.optionxform = str  # preserve key case
        return parser

    @staticmethod
    def _to_str(value):
        if value is None:
            return ""
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False)
        return str(value)

    def dump(self, data):
        parser = self._parser()
        for key, value in data.items():
            if not isinstance(value, dict):
                parser.defaults()[key] = self._to_str(value)
        for key, value in data.items():
            if isinstance(value, dict):
                parser.add_section(key)
                for k, v in value.items():
                    parser.set(key, k, self._to_str(v))
        buf = io.StringIO()
        parser.write(buf)
        out = buf.getvalue().rstrip("\n")
        if self.trailing_newline or not out:
            out += "\n"
        return out


def make_handler(fmt):
    return {
        "json": JsonHandler,
        "yaml": YamlHandler,
        "toml": TomlHandler,
        "ini": IniHandler,
    }[fmt]()


# --------------------------------------------------------------------------- main


def fail(message: str) -> None:
    print(f"Error: {message}", file=sys.stderr)
    sys.exit(1)


def collect_files(target: Path) -> list[tuple[str, Path, str]]:
    found = []
    for root, dirs, files in os.walk(target):
        dirs.sort()
        for name in files:
            fmt = SUPPORTED_EXTENSIONS.get(os.path.splitext(name)[1].lower())
            if fmt is None:
                continue
            path = Path(root) / name
            if not path.is_file():
                continue
            rel = path.relative_to(target).as_posix()
            found.append((rel, path, fmt))
    found.sort(key=lambda t: t[0])
    return found


# --------------------------------------------------------------------------- inheritance


def load_inheritance_config(arg: str) -> dict[str, list[str]]:
    """Return {extension: directive key parts}; exit on invalid config."""
    try:
        config = json.loads(Path(arg).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        fail(f"invalid inheritance config: {arg}")
    if not isinstance(config, dict):
        fail(f"invalid inheritance config: {arg}")
    result = {}
    for ext, spec in config.items():
        if not isinstance(spec, dict):
            fail(f"invalid inheritance config: {arg}")
        pattern = spec.get("pattern")
        if not isinstance(pattern, str) or not pattern or "" in split_key(pattern):
            fail(f"invalid inheritance config: {arg}")
        result[str(ext).lower().lstrip(".")] = split_key(pattern)
    return result


def _directive_parts(path: Path, fmt: str, inheritance: dict):
    ext = path.suffix.lower().lstrip(".")
    if ext in inheritance:
        return inheritance[ext]
    return inheritance.get(fmt)


def _get_directive(data, parts):
    cur = data
    for part in parts:
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    value = to_plain(cur)
    return value if isinstance(value, str) and value else None


def _remove_directive(data, parts):
    chain = [data]
    cur = data
    for part in parts[:-1]:
        cur = cur[part]
        chain.append(cur)
    del cur[parts[-1]]
    # Drop parent mappings that became empty.
    for depth in range(len(parts) - 1, 0, -1):
        container = chain[depth]
        if isinstance(container, dict) and len(container) == 0:
            del chain[depth - 1][parts[depth - 1]]
        else:
            break


def _merge_parent(child, parent):
    """Deep-merge ``parent`` into ``child`` in place; child values win."""
    for key, value in parent.items():
        if key in child:
            existing = child[key]
            if isinstance(existing, dict) and isinstance(value, dict):
                _merge_parent(existing, value)
        else:
            child[key] = value


def _node_name(path: Path) -> str:
    return path.name


def resolve_inheritance(data, path: Path, fmt: str, inheritance: dict, chain: list[Path], keep=False):
    """Resolve the inheritance directive of ``data`` (loaded from ``path``) in place."""
    parts = _directive_parts(path, fmt, inheritance)
    if not parts or not isinstance(data, dict):
        return
    ref = _get_directive(data, parts)
    if ref is None:
        return
    parent_path = Path(os.path.normpath(path.parent / ref))
    key = os.path.realpath(parent_path)
    seen = [os.path.realpath(p) for p in chain]
    if key in seen:
        names = [_node_name(p) for p in chain[seen.index(key):]] + [_node_name(parent_path)]
        fail("circular dependency detected: " + " -> ".join(names))
    if not parent_path.is_file():
        return  # leave directive in place
    parent_fmt = SUPPORTED_EXTENSIONS.get(parent_path.suffix.lower(), fmt)
    handler = make_handler(parent_fmt)
    try:
        parent_data = handler.load(parent_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ParseError):
        fail(f"failed to parse parent config: {ref}")
    if not isinstance(parent_data, dict):
        fail(f"failed to parse parent config: {ref}")
    resolve_inheritance(parent_data, parent_path, parent_fmt, inheritance, chain + [parent_path])
    parent_plain = to_plain(parent_data)
    if fmt == "toml" and contains_none(parent_plain):
        parent_plain = _strip_none(parent_plain)
    if not keep:
        _remove_directive(data, parts)
    _merge_parent(data, parent_plain)


def _strip_none(value):
    if isinstance(value, dict):
        return {k: _strip_none(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_strip_none(v) for v in value if v is not None]
    return value


# --------------------------------------------------------------------------- file relocation

FILE_RULE_TYPES = ("path_rename", "content_rename", "relocate_files")


class RelocationError(Exception):
    pass


def is_file_rule(rule) -> bool:
    return isinstance(rule, dict) and rule.get("scope") == "file"


def compile_file_glob(pattern: str) -> re.Pattern:
    """Compile a file glob (``*``, ``**``, ``?``, ``[...]``, ``{a,b}``); raise ValueError."""
    if pattern.startswith("./"):
        pattern = pattern[2:]
    n = len(pattern)

    def parse(i, depth):
        out = []
        alts = []
        while i < n:
            ch = pattern[i]
            if ch == "*":
                if i + 1 < n and pattern[i + 1] == "*":
                    j = i + 2
                    if j < n and pattern[j] == "/":
                        out.append("(?:[^/]*/)*")
                        i = j + 1
                    else:
                        out.append(".*")
                        i = j
                    continue
                out.append("[^/]*")
            elif ch == "?":
                out.append("[^/]")
            elif ch == "[":
                j = i + 1
                if j < n and pattern[j] in "!^":
                    j += 1
                if j < n and pattern[j] == "]":
                    j += 1
                while j < n and pattern[j] != "]":
                    j += 1
                if j >= n:
                    raise ValueError("unterminated character class")
                body = pattern[i + 1 : j]
                if body and body[0] in "!^":
                    body = "^" + body[1:]
                body = body.replace("\\", "\\\\")
                out.append("[" + body + "]")
                i = j
            elif ch == "{":
                sub, i = parse(i + 1, depth + 1)
                out.append(sub)
                continue
            elif ch == "}":
                if depth == 0:
                    raise ValueError("unbalanced '}'")
                alts.append("".join(out))
                return "(?:" + "|".join(alts) + ")", i + 1
            elif ch == "," and depth > 0:
                alts.append("".join(out))
                out = []
            elif ch == "\\" and i + 1 < n:
                out.append(re.escape(pattern[i + 1]))
                i += 1
            else:
                out.append(re.escape(ch))
            i += 1
        if depth > 0:
            raise ValueError("unbalanced '{'")
        return "".join(out), i

    body, _ = parse(0, 0)
    try:
        return re.compile("^" + body + r"\Z")
    except re.error as exc:
        raise ValueError(str(exc)) from exc


_PATH_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)|(\*)")


def compile_path_pattern(pattern: str):
    """Compile a checkpoint-2 style path pattern into (regex, star_group_names)."""
    if pattern.startswith("./"):
        pattern = pattern[2:]
    out = []
    seen = set()
    stars = []
    pos = 0
    for m in _PATH_VAR.finditer(pattern):
        out.append(re.escape(pattern[pos : m.start()]))
        pos = m.end()
        if m.group(3):
            gname = f"_star{len(stars)}"
            stars.append(gname)
            out.append(f"(?P<{gname}>[^/]*)")
            continue
        name = m.group(1) or m.group(2)
        if name in seen:
            out.append(f"(?P={name})")
        else:
            seen.add(name)
            out.append(f"(?P<{name}>[^/]+)")
    out.append(re.escape(pattern[pos:]))
    return re.compile("^" + "".join(out) + r"\Z"), stars


def match_path_pattern(compiled, rel: str):
    regex, stars = compiled
    m = regex.match(rel)
    if not m:
        return None
    groups = m.groupdict()
    variables = {k: v for k, v in groups.items() if not k.startswith("_star")}
    star_values = [groups[s] for s in stars]
    return variables, star_values


def fill_template(template: str, variables: dict, stars: list | None = None) -> str | None:
    """Substitute ``${var}``/``$var`` (and ``*`` sequentially); None if a var is unknown."""
    star_iter = iter(stars or [])
    missing = []

    def repl(m):
        if m.group(3):
            if stars is None:
                return "*"
            return next(star_iter, "*")
        name = m.group(1) or m.group(2)
        if name in variables:
            return variables[name]
        missing.append(name)
        return m.group(0)

    result = _PATH_VAR.sub(repl, template)
    return None if missing else result


def _norm_rel(path: str) -> str | None:
    """Normalise a target-relative posix path; None if it escapes the root."""
    norm = posixpath.normpath(path.replace("\\", "/"))
    if norm in (".", "") or norm == ".." or norm.startswith("../") or norm.startswith("/"):
        return None
    return norm


def validate_file_rule(name: str, rule: dict) -> str | None:
    rtype = rule.get("type")

    def need_str(field):
        if field not in rule:
            return f"missing required field '{field}'"
        if not isinstance(rule[field], str) or not rule[field]:
            return f"'{field}' must be a non-empty string"
        return None

    if rtype == "path_rename":
        return need_str("path_pattern") or need_str("new_path")
    if rtype == "relocate_files":
        return need_str("source_pattern") or need_str("destination")
    if rtype == "content_rename":
        if "file_pattern" not in rule:
            return "missing required field 'file_pattern'"
        pattern = rule["file_pattern"]
        if not isinstance(pattern, str) or not pattern:
            return "'file_pattern' must be a non-empty string"
        try:
            compile_file_glob(pattern)
        except ValueError:
            fail(f"invalid file pattern in rule '{name}': {pattern}")
        if "variables" not in rule:
            return "missing required field 'variables'"
        variables = rule["variables"]
        if not isinstance(variables, dict):
            return "'variables' must be an object mapping names to key paths"
        for var, path in variables.items():
            if not isinstance(path, str):
                return f"variable '{var}' must be a string key path"
        return need_str("new_path")
    return None


class FileRecord:
    def __init__(self, rel, path, fmt, handler, data, text):
        self.orig = rel
        self.cur = rel
        self.path = path
        self.fmt = fmt
        self.handler = handler
        self.data = data
        self.text = text  # current text to be written (or original)
        self.changed = False


def _plan_rule(name, rule, records, occupied):
    """Return list of (record, dest) for one file rule."""
    rtype = rule.get("type")
    moves = []
    if rtype == "path_rename":
        compiled = compile_path_pattern(rule["path_pattern"])
        for rec in records:
            m = match_path_pattern(compiled, rec.cur)
            if m is None:
                continue
            dest = fill_template(rule["new_path"], m[0], m[1])
            if dest is None:
                continue
            moves.append((rec, dest))
    elif rtype == "relocate_files":
        compiled = compile_path_pattern(rule["source_pattern"])
        destination = rule["destination"]
        for rec in records:
            m = match_path_pattern(compiled, rec.cur)
            if m is None:
                continue
            filled = fill_template(destination, m[0], m[1])
            if filled is None:
                continue
            last = filled.rstrip("/").rsplit("/", 1)[-1]
            if not filled.endswith("/") and os.path.splitext(last)[1].lower() in SUPPORTED_EXTENSIONS:
                dest = filled
            else:
                dest = filled.rstrip("/") + "/" + posixpath.basename(rec.cur)
            moves.append((rec, dest))
    elif rtype == "content_rename":
        regex = compile_file_glob(rule["file_pattern"])
        for rec in records:
            if not regex.match(rec.cur) or not isinstance(rec.data, dict):
                continue
            values = {}
            for var, key in rule["variables"].items():
                found, val = get_path(rec.data, key)
                plain = to_plain(val)
                if not found or plain is None or isinstance(plain, (dict, list)):
                    values = None
                    break
                values[var] = stringify(plain)
            if values is None:
                continue
            filled = fill_template(rule["new_path"], values)
            if filled is None:
                continue
            moves.append((rec, posixpath.join(posixpath.dirname(rec.cur), filled)))
    else:
        return []

    result = []
    for rec, dest in moves:
        norm = _norm_rel(dest)
        if norm is None or norm == rec.cur:
            continue
        result.append((rec, norm))

    sources = {rec.cur for rec, _ in result}
    taken = set()
    for rec, dest in sorted(result, key=lambda t: t[0].cur):
        if dest in taken or (dest in occupied and dest not in sources):
            raise RelocationError(dest)
        # A path cannot be both a file and a directory.
        prefix = dest + "/"
        if any(p.startswith(prefix) for p in occupied - sources) or any(
            p.startswith(prefix) for p in taken
        ):
            raise RelocationError(dest)
        parts = dest.split("/")
        for k in range(1, len(parts)):
            anc = "/".join(parts[:k])
            if (anc in occupied and anc not in sources) or anc in taken:
                raise RelocationError(dest)
        taken.add(dest)
    return sorted(result, key=lambda t: t[0].cur)


def _existing_paths(target: Path) -> set[str]:
    found = set()
    for root, dirs, files in os.walk(target):
        for name in files:
            found.add((Path(root) / name).relative_to(target).as_posix())
    return found


def _inheritance_updates(records, moved_map, inheritance, target: Path):
    """Return list of records whose directive must be rewritten (updated in place)."""
    updates = []
    for rec in records:
        if not isinstance(rec.data, dict):
            continue
        parts = _directive_parts(Path(rec.orig), rec.fmt, inheritance)
        if not parts:
            continue
        ref = _get_directive(rec.data, parts)
        if ref is None or os.path.isabs(ref):
            continue
        ref_target = posixpath.normpath(posixpath.join(posixpath.dirname(rec.orig), ref))
        target_moved = ref_target in moved_map
        if rec.cur == rec.orig and not target_moved:
            continue
        if target_moved:
            new_target = moved_map[ref_target]
        else:
            new_target = ref_target
        start = posixpath.dirname(rec.cur) or "."
        new_ref = posixpath.relpath(new_target, start)
        if new_ref == ref:
            continue
        cur = rec.data
        for part in parts[:-1]:
            cur = cur[part]
        cur[parts[-1]] = new_ref
        updates.append(rec)
    return updates


def _remove_empty_dirs(target: Path, rel_dir: str):
    while rel_dir and rel_dir != ".":
        d = target / rel_dir
        try:
            if d.is_dir() and not any(d.iterdir()):
                d.rmdir()
            else:
                return
        except OSError:
            return
        rel_dir = posixpath.dirname(rel_dir)


def emit(event: dict):
    print(json.dumps(event), flush=True)


# --------------------------------------------------------------------------- validation

VALIDATION_TYPES = ("require_keys", "validate_type", "validate_value", "unique_array_values")
VALUE_TYPES = ("string", "number", "boolean", "array", "object", "null")
CONSTRAINT_KEYS = ("enum", "min", "max", "pattern", "length_min", "length_max")


def is_validation_rule(rule) -> bool:
    return isinstance(rule, dict) and rule.get("scope") == "validation"


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def type_name(value) -> str:
    value = to_plain(value)
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    return "string"


def validate_validation_rule(name: str, rule: dict) -> str | None:
    rtype = rule.get("type")

    def need_str(field):
        if field not in rule:
            return f"missing required field '{field}'"
        if not isinstance(rule[field], str) or not rule[field]:
            return f"'{field}' must be a non-empty string"
        return None

    if rtype == "require_keys":
        keys = rule.get("keys")
        if "keys" not in rule:
            return "missing required field 'keys'"
        if not isinstance(keys, list) or not all(isinstance(k, str) and k for k in keys):
            return "'keys' must be a list of non-empty strings"
    elif rtype == "validate_type":
        err = need_str("key")
        if err:
            return err
        if "expected_type" not in rule:
            return "missing required field 'expected_type'"
        if rule["expected_type"] not in VALUE_TYPES:
            return "'expected_type' must be one of " + ", ".join(VALUE_TYPES)
    elif rtype == "validate_value":
        err = need_str("key")
        if err:
            return err
        if "constraint" not in rule:
            return "missing required field 'constraint'"
        c = rule["constraint"]
        if not isinstance(c, dict):
            return "'constraint' must be an object"
        if "enum" in c and not isinstance(c["enum"], list):
            return "'enum' must be a list"
        for f in ("min", "max"):
            if f in c and not _is_number(c[f]):
                return f"'{f}' must be a number"
        for f in ("length_min", "length_max"):
            if f in c and not (_is_number(c[f])):
                return f"'{f}' must be a number"
        if "pattern" in c:
            if not isinstance(c["pattern"], str):
                return "'pattern' must be a regex string"
            try:
                re.compile(c["pattern"])
            except re.error as exc:
                return f"invalid regex in 'pattern': {exc}"
    elif rtype == "unique_array_values":
        return need_str("array_path") or need_str("field")
    return None


def _display_value(value) -> str:
    value = to_plain(value)
    if isinstance(value, str):
        return f"'{value}'"
    return stringify(value)


def _display_list(values) -> str:
    return "[" + ", ".join(stringify(v) for v in values) + "]"


def concrete_matches(data, key: str):
    """Return list of (display_path, value) for every location matching ``key``."""
    if not has_brackets(key):
        found, value = get_path(data, key)
        return [(key, value)] if found else []
    segs = parse_path(key, literal=True)
    results = []

    def walk(node, idx, path):
        seg = segs[idx]
        kind = seg[0]
        cands = []
        if kind == "lit":
            found, k = _lookup_child(node, seg[1])
            if found:
                cands.append((k, (path + "." if path else "") + seg[1]))
        elif kind == "all":
            if isinstance(node, list):
                cands = [(i, f"{path}[{i}]") for i in range(len(node))]
        elif kind == "idx":
            if isinstance(node, list) and seg[1] < len(node):
                cands.append((seg[1], f"{path}[{seg[1]}]"))
        elif kind == "filter":
            if isinstance(node, list):
                cands = [
                    (i, f"{path}[{i}]") for i, el in enumerate(node) if _filter_matches(el, seg[1])
                ]
        for k, p in cands:
            if idx == len(segs) - 1:
                results.append((p, node[k]))
            elif isinstance(node[k], (dict, list)):
                walk(node[k], idx + 1, p)

    if isinstance(data, (dict, list)) and segs:
        walk(data, 0, "")
    return results


def _hash_key(value):
    value = to_plain(value)
    return (type_name(value), json.dumps(value, sort_keys=True, default=str))


def check_validation_rule(data, rule) -> list[str]:
    """Return the list of error messages for ``rule`` against ``data``."""
    rtype = rule.get("type")
    errors = []
    if rtype == "require_keys":
        for key in rule.get("keys", []):
            if not concrete_matches(data, key):
                errors.append(f"missing required key: {key}")
    elif rtype == "validate_type":
        expected = rule["expected_type"]
        for path, value in concrete_matches(data, rule["key"]):
            actual = type_name(value)
            if actual != expected:
                errors.append(f"expected type {expected} at key '{path}', got {actual}")
    elif rtype == "validate_value":
        c = rule["constraint"]
        for path, value in concrete_matches(data, rule["key"]):
            value = to_plain(value)
            shown = _display_value(value)
            if "enum" in c and not any(_strict_equal(value, e) for e in c["enum"]):
                errors.append(
                    f"value {shown} at key '{path}' not in allowed values: {_display_list(c['enum'])}"
                )
            if _is_number(value):
                if "min" in c and value < c["min"]:
                    errors.append(
                        f"value {shown} at key '{path}' is less than min: {stringify(c['min'])}"
                    )
                if "max" in c and value > c["max"]:
                    errors.append(f"value {shown} at key '{path}' exceeds max: {stringify(c['max'])}")
            if "pattern" in c and not re.search(c["pattern"], stringify(value)):
                errors.append(
                    f"value {shown} at key '{path}' does not match pattern: {c['pattern']}"
                )
            if isinstance(value, (str, list)):
                n = len(value)
                if "length_min" in c and n < c["length_min"]:
                    errors.append(
                        f"value at key '{path}' length {n} is less than min length: "
                        f"{stringify(c['length_min'])}"
                    )
                if "length_max" in c and n > c["length_max"]:
                    errors.append(
                        f"value at key '{path}' length {n} exceeds max length: "
                        f"{stringify(c['length_max'])}"
                    )
    elif rtype == "unique_array_values":
        field = rule["field"]
        for path, arr in concrete_matches(data, rule["array_path"]):
            if not isinstance(arr, list):
                continue
            seen = set()
            dups = []
            dup_keys = set()
            for el in arr:
                found, val = get_path(el, field) if isinstance(el, (dict, list)) else (False, None)
                if not found:
                    continue
                hk = _hash_key(val)
                if hk in seen and hk not in dup_keys:
                    dup_keys.add(hk)
                    dups.append(stringify(val))
                seen.add(hk)
            if dups:
                errors.append(
                    f"duplicate values for field '{field}' in array at '{path}': " + ", ".join(dups)
                )
    return errors


def run_validation(records, validation_rules) -> int:
    failures = []
    for rec in sorted(records, key=lambda r: r.orig):
        for name, rule in validation_rules:
            for error in check_validation_rule(rec.data, rule):
                failures.append({"event": "validation_failed", "file": rec.orig, "rule": name, "error": error})
    for ev in failures:
        emit(ev)
    return len(failures)


def run_migration(target: Path, rules: dict, parsed, inheritance) -> int:
    ordered_rules = sorted(rules.items(), key=lambda kv: kv[0])
    file_rules = [(n, r) for n, r in ordered_rules if is_file_rule(r)]
    validation_rules = [(n, r) for n, r in ordered_rules if is_validation_rule(r)]
    content_rules = [
        (n, r) for n, r in ordered_rules if not is_file_rule(r) and not is_validation_rule(r)
    ]
    keep_directive = bool(file_rules)

    records = []
    originals = {}
    for rel, path, fmt, handler, data, text in parsed:
        originals[rel] = snapshot(data)
        if inheritance and isinstance(data, dict):
            resolve_inheritance(data, path, fmt, inheritance, [path], keep=keep_directive)
        records.append(FileRecord(rel, path, fmt, handler, data, text))

    # Phase 1b: validation against the merged configs.
    if validation_rules and run_validation(records, validation_rules):
        return 1

    # Phase 2: content transformations (in memory).
    content_events = []
    for rec in records:
        data = rec.data
        if not isinstance(data, dict):
            continue
        applied = []
        for name, rule in content_rules:
            if not isinstance(rule, dict):
                continue
            func = RULE_HANDLERS.get(rule.get("type"))
            if func is None:
                continue
            if rule.get("type") == "merge_data":
                pattern = rule.get("glob")
                if pattern is not None and (
                    not isinstance(pattern, str) or not glob_match(rec.orig, pattern)
                ):
                    continue
            before = snapshot(data)
            func(data, rule, rec.fmt)
            if snapshot(data) != before:
                applied.append(name)
        if applied or snapshot(data) != originals[rec.orig]:
            rec.changed = True
            rec.text = rec.handler.dump(data)
            content_events.append((rec, applied))

    # Phase 3: plan relocations (validated before touching the disk).
    occupied = _existing_paths(target)
    moves = []  # (rule_name, record, from, to)
    try:
        for name, rule in file_rules:
            plan = _plan_rule(name, rule, records, occupied)
            for rec, dest in plan:
                occupied.discard(rec.cur)
            for rec, dest in plan:
                occupied.add(dest)
                moves.append((rec, rec.cur, dest))
                rec.cur = dest
    except RelocationError as exc:
        fail(f"destination already exists: {exc.args[0]}")

    moved_map = {rec.orig: rec.cur for rec in records if rec.cur != rec.orig}
    inh_updates = []
    if inheritance and moved_map:
        inh_updates = _inheritance_updates(records, moved_map, inheritance, target)
        for rec in inh_updates:
            rec.changed = True
            rec.text = rec.handler.dump(rec.data)
    inh_set = set(id(r) for r in inh_updates)

    # Execute: write contents, then move, then emit.
    for rec in records:
        if rec.changed and rec.cur == rec.orig:
            rec.path.write_text(rec.text, encoding="utf-8")
    for rec, applied in content_events:
        if not applied and id(rec) in inh_set:
            continue  # reported through the inheritance reference update
        emit({"event": "file_updated", "file": rec.orig, "rules_applied": applied})

    relocated = [rec for rec in records if rec.cur != rec.orig]
    payloads = {}
    for rec in relocated:
        if rec.changed:
            payloads[id(rec)] = rec.text.encode("utf-8")
        else:
            payloads[id(rec)] = rec.path.read_bytes()
    for rec in relocated:
        rec.path.unlink()
    for rec in relocated:
        dest = target / rec.cur
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(payloads[id(rec)])
    for rec in relocated:
        _remove_empty_dirs(target, posixpath.dirname(rec.orig))
    for rec, src, dst in moves:
        emit({"event": "file_relocated", "from": src, "to": dst})

    for rec in sorted(inh_updates, key=lambda r: r.cur):
        emit(
            {
                "event": "file_updated",
                "file": rec.cur,
                "rules_applied": [],
                "reason": "inheritance_reference_update",
            }
        )
    return 0


USAGE = "Usage: python migrate.py RULES_FILE TARGET_DIR [--inheritance INHERITANCE_FILE]"


def parse_args(argv: list[str]):
    positional = []
    inheritance = None
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--inheritance":
            if i + 1 >= len(argv):
                return None
            inheritance = argv[i + 1]
            i += 2
            continue
        if arg.startswith("--inheritance="):
            inheritance = arg.split("=", 1)[1]
        else:
            positional.append(arg)
        i += 1
    if len(positional) != 2:
        return None
    return positional[0], positional[1], inheritance


def main(argv: list[str]) -> int:
    parsed_args = parse_args(argv)
    if parsed_args is None:
        print(USAGE, file=sys.stderr)
        return 1
    rules_arg, target_arg, inheritance_arg = parsed_args

    rules_path = Path(rules_arg)
    if not rules_path.is_file():
        fail(f"rules file not found: {rules_arg}")
    try:
        rules = json.loads(rules_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        fail(f"invalid rules file: {rules_arg}")
    if not isinstance(rules, dict):
        fail(f"invalid rules file: {rules_arg}")

    for name, rule in sorted(rules.items(), key=lambda kv: kv[0]):
        error = validate_rule(name, rule)
        if error is None and is_file_rule(rule):
            error = validate_file_rule(name, rule)
        if error is None and is_validation_rule(rule):
            error = validate_validation_rule(name, rule)
        if error:
            fail(f"invalid rule '{name}': {error}")

    inheritance = None
    if inheritance_arg is not None:
        inheritance = load_inheritance_config(inheritance_arg)

    target = Path(target_arg)
    if not target.is_dir():
        fail(f"target directory not found: {target_arg}")

    # Parse everything first so a broken file aborts before any modification.
    parsed = []
    for rel, path, fmt in collect_files(target):
        display = os.path.join(target_arg, rel)
        handler = make_handler(fmt)
        try:
            text = path.read_text(encoding="utf-8")
            data = handler.load(text)
        except (OSError, UnicodeDecodeError, ParseError):
            fail(f"failed to parse {display}")
        parsed.append((rel, path, fmt, handler, data, text))

    return run_migration(target, rules, parsed, inheritance)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
