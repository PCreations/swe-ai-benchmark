#!/usr/bin/env python3
"""Apply transformation rules from a rules.json file to a tree of config files."""

from __future__ import annotations

import configparser
import io
import json
import os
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


def find_pattern_matches(data, pattern: str):
    """Return list of (parent, key, captures) for every path matching ``pattern``."""
    parts = split_key(pattern)
    results = []

    def walk(node, idx, captures):
        part = parts[idx]
        last = idx == len(parts) - 1
        if part == "*" or (part.startswith("$") and len(part) > 1):
            candidates = []
            for comp, k in _children(node):
                caps = captures
                if part != "*":
                    name = part[1:]
                    if name in captures and captures[name] != comp:
                        continue
                    caps = dict(captures)
                    caps[name] = comp
                candidates.append((k, caps))
        else:
            found, k = _lookup_child(node, part)
            candidates = [(k, captures)] if found else []
        for k, caps in candidates:
            if last:
                results.append((node, k, caps))
            else:
                child = node[k]
                if isinstance(child, (dict, list)):
                    walk(child, idx + 1, caps)

    if isinstance(data, (dict, list)) and parts:
        walk(data, 0, {})
    return results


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
    parent, k = get_parent_and_key(data, key)
    if parent is None:
        return
    if not isinstance(to_plain(parent[k]), str):
        return
    values = {}
    for name, path in variables.items():
        found, val = get_path(data, path)
        if not found:
            return
        values[name] = stringify(val)
    parent[k] = substitute(template, values)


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
    parent, k = get_parent_and_key(data, key)
    if parent is None:
        return
    if not condition_holds(condition, parent[k]):
        return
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


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("Usage: python migrate.py RULES_FILE TARGET_DIR", file=sys.stderr)
        return 1
    rules_arg, target_arg = argv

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
        if error:
            fail(f"invalid rule '{name}': {error}")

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
        parsed.append((rel, path, fmt, handler, data))

    ordered_rules = sorted(rules.items(), key=lambda kv: kv[0])

    for rel, path, fmt, handler, data in parsed:
        if not isinstance(data, dict):
            continue
        applied = []
        for name, rule in ordered_rules:
            if not isinstance(rule, dict):
                continue
            func = RULE_HANDLERS.get(rule.get("type"))
            if func is None:
                continue
            if rule.get("type") == "merge_data":
                pattern = rule.get("glob")
                if pattern is not None and (
                    not isinstance(pattern, str) or not glob_match(rel, pattern)
                ):
                    continue
            before = snapshot(data)
            func(data, rule, fmt)
            if snapshot(data) != before:
                applied.append(name)
        if applied:
            path.write_text(handler.dump(data), encoding="utf-8")
            print(
                json.dumps({"event": "file_updated", "file": rel, "rules_applied": applied}),
                flush=True,
            )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
