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


RULE_HANDLERS = {
    "replace_value": apply_replace_value,
    "rename_key": apply_rename_key,
    "merge_data": apply_merge_data,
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
                if not isinstance(pattern, str) or not glob_match(rel, pattern):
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
