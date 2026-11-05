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

import tomlkit
from ruamel.yaml import YAML
from ruamel.yaml.nodes import ScalarNode
from ruamel.yaml.resolver import VersionedResolver
from ruamel.yaml.scalarstring import SingleQuotedScalarString

_YAML11_RESOLVER = VersionedResolver(version=(1, 1))


class ParseError(Exception):
    pass


# ---------------------------------------------------------------------------
# Format handlers
# ---------------------------------------------------------------------------


class JsonHandler:
    def load(self, text):
        self.text = text
        try:
            return json.loads(text)
        except ValueError as e:
            raise ParseError(str(e))

    def _detect_indent(self):
        lines = self.text.splitlines()
        if len(lines) <= 1:
            return None
        for line in lines[1:]:
            stripped = line.lstrip(" \t")
            if stripped and len(stripped) != len(line):
                ws = line[: len(line) - len(stripped)]
                return "\t" if ws.startswith("\t") else len(ws)
        return None

    def dump(self, data):
        indent = self._detect_indent()
        if indent is None:
            out = json.dumps(data, ensure_ascii=False)
        else:
            out = json.dumps(data, indent=indent, ensure_ascii=False)
        if self.text.endswith("\n"):
            out += "\n"
        return out


class YamlHandler:
    def __init__(self):
        self.yaml = YAML(typ="rt")
        self.yaml.preserve_quotes = True

    def _configure_indent(self, text):
        lines = [l for l in text.splitlines() if l.strip() and not l.lstrip().startswith("#")]
        mapping = None
        seq_offset = None
        for prev, cur in zip(lines, lines[1:]):
            prev_ind = len(prev) - len(prev.lstrip(" "))
            cur_ind = len(cur) - len(cur.lstrip(" "))
            if not prev.rstrip().endswith(":") or cur_ind < prev_ind:
                continue
            if cur.lstrip().startswith("- "):
                if seq_offset is None:
                    seq_offset = cur_ind - prev_ind
            elif cur_ind > prev_ind and mapping is None:
                mapping = cur_ind - prev_ind
        mapping = mapping or 2
        seq_offset = seq_offset if seq_offset is not None else 0
        self.yaml.indent(mapping=mapping, sequence=seq_offset + 2 if seq_offset else mapping,
                         offset=seq_offset)

    def load(self, text):
        self.text = text
        try:
            data = self.yaml.load(text)
        except Exception as e:
            raise ParseError(str(e))
        self._configure_indent(text)
        return data

    def prepare(self, value):
        """Quote strings that YAML 1.1 readers would resolve to another type."""
        if isinstance(value, str):
            tag = _YAML11_RESOLVER.resolve(ScalarNode, value, (True, False))
            if tag != "tag:yaml.org,2002:str":
                return SingleQuotedScalarString(value)
            return value
        if isinstance(value, Mapping):
            return {k: self.prepare(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.prepare(v) for v in value]
        return value

    def dump(self, data):
        buf = io.StringIO()
        self.yaml.dump(data, buf)
        return buf.getvalue()


class TomlHandler:
    def load(self, text):
        try:
            return tomlkit.parse(text)
        except Exception as e:
            raise ParseError(str(e))

    def dump(self, data):
        return tomlkit.dumps(data)


_INI_SECTION = re.compile(r"^\s*\[(?P<name>[^\]]+)\]")
_INI_ENTRY = re.compile(r"^(?P<key>[^=:\s][^=:]*?)\s*(?P<sep>\s*[=:]\s*)(?P<value>.*)$")


class IniHandler:
    """INI handler that keeps original lines for untouched entries."""

    def load(self, text):
        cp = configparser.ConfigParser(interpolation=None, strict=False)
        cp.optionxform = str
        try:
            cp.read_string(text)
        except configparser.Error as e:
            raise ParseError(str(e))
        self.cp = cp
        self.text = text
        self._index_lines(text)
        data = {}
        if cp.defaults():
            data[cp.default_section] = dict(cp.defaults())
        for s in cp.sections():
            # Only the section's own options (not inherited DEFAULT values).
            data[s] = dict(cp._sections.get(s, {}))
        self.original = copy.deepcopy(data)
        return data

    def _index_lines(self, text):
        # section -> {"header": [lines], "entries": {key: [lines]}, "trailer": [lines]}
        self.sections = {}
        current = None
        pending = []
        last_key = None
        for line in text.splitlines():
            m = _INI_SECTION.match(line)
            if m:
                if current is not None:
                    self.sections[current]["trailer"] = pending
                current = m.group("name").strip()
                self.sections[current] = {"header": [line], "entries": {}, "trailer": []}
                pending = []
                last_key = None
                continue
            if current is None:
                continue
            stripped = line.strip()
            if not stripped or stripped[0] in "#;":
                pending.append(line)
                continue
            if line[0] in " \t" and last_key is not None:
                # continuation line
                self.sections[current]["entries"][last_key].append(line)
                continue
            m = _INI_ENTRY.match(line)
            key = m.group("key").strip() if m else stripped
            self.sections[current]["entries"][key] = pending + [line]
            pending = []
            last_key = key
        if current is not None:
            self.sections[current]["trailer"] = pending
        self.preamble = []
        for line in text.splitlines():
            if _INI_SECTION.match(line):
                break
            self.preamble.append(line)

    @staticmethod
    def _fmt(value):
        if isinstance(value, bool):
            return "true" if value else "false"
        if value is None:
            return ""
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False)
        return str(value)

    def dump(self, data):
        out = list(self.preamble)
        scalars = {k: v for k, v in data.items() if not isinstance(v, Mapping)}
        sections = [(k, v) for k, v in data.items() if isinstance(v, Mapping)]
        if scalars:
            default = dict(data.get("DEFAULT", {})) if isinstance(data.get("DEFAULT"), Mapping) else {}
            default.update(scalars)
            sections = [(k, v) for k, v in sections if k != "DEFAULT"]
            sections.insert(0, ("DEFAULT", default))
        for name, entries in sections:
            orig_sec = self.sections.get(name)
            orig_vals = self.original.get(name, {})
            if orig_sec:
                out.extend(orig_sec["header"])
            else:
                if out and out[-1].strip():
                    out.append("")
                out.append("[%s]" % name)
            for key, value in entries.items():
                text_value = self._fmt(value)
                if orig_sec and key in orig_sec["entries"] and orig_vals.get(key) == text_value:
                    out.extend(orig_sec["entries"][key])
                else:
                    out.append("%s = %s" % (key, text_value))
            if orig_sec:
                out.extend(orig_sec["trailer"])
        result = "\n".join(out)
        if not result.endswith("\n"):
            result += "\n"
        return result


HANDLERS = {
    ".json": JsonHandler,
    ".yaml": YamlHandler,
    ".yml": YamlHandler,
    ".toml": TomlHandler,
    ".ini": IniHandler,
}


# ---------------------------------------------------------------------------
# Data helpers
# ---------------------------------------------------------------------------


def to_plain(obj):
    if isinstance(obj, Mapping):
        return {str(k): to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_plain(v) for v in obj]
    if hasattr(obj, "unwrap"):
        return to_plain(obj.unwrap())
    return obj


def snapshot(data):
    return json.dumps(to_plain(data), sort_keys=False, default=str)


def resolve_parent(data, path):
    """Return (parent_mapping, last_key) for a dotted path, or (None, None)."""
    parts = path.split(".")
    node = data
    for part in parts[:-1]:
        if not isinstance(node, Mapping) or part not in node:
            return None, None
        node = node[part]
    if not isinstance(node, MutableMapping):
        return None, None
    return node, parts[-1]


def rename_in_mapping(mapping, old, new):
    """Rename key old -> new in mapping, preserving position where possible."""
    if old == new:
        return
    if new in mapping:
        del mapping[new]
    # ruamel CommentedMap
    if hasattr(mapping, "insert") and hasattr(mapping, "ca"):
        pos = list(mapping.keys()).index(old)
        comment = mapping.ca.items.pop(old, None)
        value = mapping.pop(old)
        mapping.insert(pos, new, value)
        if comment is not None:
            mapping.ca.items[new] = comment
        return
    # tomlkit Table / Document
    container = None
    if isinstance(mapping, tomlkit.container.Container):
        container = mapping
    elif hasattr(mapping, "value") and isinstance(getattr(mapping, "value"), tomlkit.container.Container):
        container = mapping.value
    if container is not None:
        item = container.item(old)
        if not isinstance(item, (tomlkit.items.Table, tomlkit.items.AoT)):
            try:
                container._replace(old, new, item)
                return
            except Exception:
                pass
        value = mapping.pop(old)
        mapping[new] = value
        return
    # plain dict: rebuild preserving order
    items = list(mapping.items())
    mapping.clear()
    for k, v in items:
        mapping[new if k == old else k] = v


def apply_replace(data, rule, prepare):
    parent, key = resolve_parent(data, rule["key"])
    if parent is None or key not in parent:
        return False
    parent[key] = prepare(copy.deepcopy(rule["value"]))
    return True


def apply_rename(data, rule, prepare):
    old_parent, old_key = resolve_parent(data, rule["old_key"])
    if old_parent is None or old_key not in old_parent:
        return False
    new_path = rule["new_key"]
    new_parts = new_path.split(".")
    old_parts = rule["old_key"].split(".")
    if new_parts[:-1] == old_parts[:-1]:
        rename_in_mapping(old_parent, old_key, new_parts[-1])
        return True
    # Moving across parents: create intermediates as needed.
    node = data
    for part in new_parts[:-1]:
        if part not in node:
            node[part] = {}
        node = node[part]
        if not isinstance(node, MutableMapping):
            return False
    value = old_parent.pop(old_key)
    node[new_parts[-1]] = value
    return True


def deep_merge(target, source, prepare):
    for key, value in source.items():
        if isinstance(value, Mapping) and key in target and isinstance(target[key], MutableMapping):
            deep_merge(target[key], value, prepare)
        else:
            target[key] = prepare(copy.deepcopy(value))


def apply_merge(data, rule, prepare):
    if not isinstance(data, MutableMapping):
        return False
    deep_merge(data, rule.get("data", {}), prepare)
    return True


def _identity(value):
    return value


APPLIERS = {
    "replace_value": apply_replace,
    "rename_key": apply_rename,
    "merge_data": apply_merge,
}


# ---------------------------------------------------------------------------
# Glob matching
# ---------------------------------------------------------------------------


def glob_to_regex(pattern):
    i, n = 0, len(pattern)
    out = []
    while i < n:
        c = pattern[i]
        if c == "*":
            if pattern[i : i + 2] == "**":
                if pattern[i + 2 : i + 3] == "/":
                    out.append("(?:.*/)?")
                    i += 3
                else:
                    out.append(".*")
                    i += 2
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
                out.append("\\[")
            else:
                stuff = pattern[i + 1 : j].replace("\\", "\\\\")
                if stuff and stuff[0] in "!^":
                    stuff = "^" + stuff[1:]
                out.append("[" + stuff + "]")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("^" + "".join(out) + "$")


def glob_matches(pattern, rel_path):
    return bool(glob_to_regex(pattern).match(rel_path))


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def fail(msg):
    sys.stderr.write("Error: %s\n" % msg)
    sys.exit(1)


def find_config_files(root):
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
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
    if not os.path.isfile(rules_path):
        fail("rules file not found: %s" % rules_path)
    try:
        with open(rules_path, encoding="utf-8") as f:
            rules = json.load(f)
    except (ValueError, OSError) as e:
        fail("invalid rules file %s: %s" % (rules_path, e))
    if not isinstance(rules, dict):
        fail("invalid rules file %s: expected a JSON object" % rules_path)
    if not os.path.isdir(target):
        fail("target directory not found: %s" % target)

    # Parse everything first so a broken file aborts before any modification.
    loaded = []
    for rel, full, ext in find_config_files(target):
        handler = HANDLERS[ext]()
        try:
            with open(full, encoding="utf-8") as f:
                text = f.read()
            data = handler.load(text)
        except (ParseError, OSError, UnicodeDecodeError):
            fail("failed to parse %s" % os.path.join(target, rel))
        loaded.append((rel, full, handler, data))

    ordered_rules = sorted(rules.items(), key=lambda kv: kv[0])
    pending_writes = []
    events = []
    for rel, full, handler, data in loaded:
        if data is None and isinstance(handler, YamlHandler):
            continue
        applied = []
        for name, rule in ordered_rules:
            if not isinstance(rule, dict):
                continue
            rtype = rule.get("type")
            applier = APPLIERS.get(rtype)
            if applier is None:
                continue
            if rtype == "merge_data" and not glob_matches(rule.get("glob", "**/*"), rel):
                continue
            before = snapshot(data)
            try:
                ok = applier(data, rule, getattr(handler, "prepare", _identity))
            except Exception:
                ok = False
            if ok and snapshot(data) != before:
                applied.append(name)
        if applied:
            pending_writes.append((full, handler.dump(data)))
            events.append({"event": "file_updated", "file": rel, "rules_applied": applied})

    for full, content in pending_writes:
        with open(full, "w", encoding="utf-8") as f:
            f.write(content)
    for ev in events:
        sys.stdout.write(json.dumps(ev) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
