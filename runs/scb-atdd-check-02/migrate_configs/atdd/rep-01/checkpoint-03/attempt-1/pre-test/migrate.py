#!/usr/bin/env python3
"""Apply transformation rules to a directory tree of config files."""

import configparser
import copy
import io
import json
import os
import re
import sys
from collections.abc import Mapping, MutableMapping

import tomlkit
from tomlkit.container import Container as TomlContainer
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap

EXTENSIONS = {
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".ini": "ini",
}


class ParseError(Exception):
    pass


class SkipRule(Exception):
    """Raised when a rule cannot be applied to a given document."""


# --------------------------------------------------------------------- glob


def glob_to_regex(pattern):
    """Translate a Unix shell-style glob (with ``**`` support) to a regex."""
    i, n = 0, len(pattern)
    out = []
    while i < n:
        c = pattern[i]
        if c == "*":
            if pattern.startswith("**", i):
                j = i + 2
                if j < n and pattern[j] == "/":
                    # "**/" -> zero or more directories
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
                out.append("\\[")
            else:
                stuff = pattern[i + 1 : j]
                if stuff and stuff[0] in "!^":
                    stuff = "^" + stuff[1:]
                stuff = stuff.replace("\\", "\\\\")
                out.append("[" + stuff + "]")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("^" + "".join(out) + "$")


def glob_match(pattern, rel_path):
    return bool(glob_to_regex(pattern).match(rel_path))


# ------------------------------------------------------------- generic ops


def to_plain(obj):
    if isinstance(obj, Mapping):
        return {str(k): to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_plain(v) for v in obj]
    if hasattr(obj, "unwrap"):
        try:
            return obj.unwrap()
        except Exception:
            pass
    return obj


def fingerprint(obj):
    return json.dumps(to_plain(obj), default=str, ensure_ascii=False)


def navigate(doc, parts):
    """Return the container holding the last key of ``parts``, or raise SkipRule."""
    cur = doc
    for p in parts[:-1]:
        if not isinstance(cur, Mapping) or p not in cur:
            raise SkipRule()
        cur = cur[p]
    if not isinstance(cur, Mapping) or parts[-1] not in cur:
        raise SkipRule()
    return cur


def rename_in_mapping(mapping, old, new, handler):
    """Rename key ``old`` to ``new`` in ``mapping`` keeping its position."""
    value = mapping[old]
    if isinstance(mapping, CommentedMap):
        keys = list(mapping.keys())
        pos = keys.index(old)
        del mapping[old]
        if new in mapping:
            if list(mapping.keys()).index(new) < pos:
                pos -= 1
            del mapping[new]
        mapping.insert(pos, new, value)
        return
    if isinstance(mapping, dict) and type(mapping) is dict:
        items = list(mapping.items())
        mapping.clear()
        for k, v in items:
            if k == old:
                mapping[new] = value
            elif k == new:
                continue
            else:
                mapping[k] = v
        return
    # tomlkit containers: rename in place to keep position and comments
    container = mapping if isinstance(mapping, TomlContainer) else getattr(mapping, "value", None)
    if isinstance(container, TomlContainer):
        try:
            if new in container:
                del container[new]
            container._replace(old, new, container.item(old))
            return
        except Exception:
            pass
    if new in mapping:
        del mapping[new]
    mapping.pop(old)
    mapping[new] = handler.convert(value)


def apply_replace(doc, rule, handler):
    parts = rule["key"].split(".")
    container = navigate(doc, parts)
    container[parts[-1]] = handler.convert(copy.deepcopy(rule.get("value")))


def apply_rename(doc, rule, handler):
    old_parts = rule["old_key"].split(".")
    new_parts = rule["new_key"].split(".")
    container = navigate(doc, old_parts)
    if old_parts[:-1] == new_parts[:-1]:
        rename_in_mapping(container, old_parts[-1], new_parts[-1], handler)
        return
    # Moving to a different parent: destination parent must exist.
    dest = doc
    for p in new_parts[:-1]:
        if not isinstance(dest, Mapping) or p not in dest:
            raise SkipRule()
        dest = dest[p]
    if not isinstance(dest, MutableMapping):
        raise SkipRule()
    value = container[old_parts[-1]]
    plain = to_plain(value)
    del container[old_parts[-1]]
    dest[new_parts[-1]] = handler.convert(plain)


def deep_merge(target, data, handler):
    for k, v in data.items():
        if isinstance(v, Mapping) and k in target and isinstance(target[k], Mapping):
            deep_merge(target[k], v, handler)
        else:
            target[k] = handler.convert(copy.deepcopy(v))


def apply_merge(doc, rule, handler):
    if not isinstance(doc, MutableMapping):
        raise SkipRule()
    deep_merge(doc, rule.get("data") or {}, handler)


# ----------------------------------------------------------- checkpoint 2

_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def value_to_str(value):
    value = to_plain(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def substitute(text, variables):
    return _VAR_RE.sub(
        lambda m: variables[m.group(1)] if m.group(1) in variables else m.group(0), text
    )


def substitute_deep(value, variables):
    if isinstance(value, str):
        return substitute(value, variables)
    if isinstance(value, Mapping):
        return {k: substitute_deep(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute_deep(v, variables) for v in value]
    return value


def _children(node):
    if isinstance(node, Mapping):
        return [(str(k), k) for k in list(node.keys())]
    if isinstance(node, list):
        return [(str(i), i) for i in range(len(node))]
    return []


def match_pattern(node, parts, captures=None):
    """Yield (container, key, captures) for every path matching ``parts``."""
    captures = captures or {}
    head, rest = parts[0], parts[1:]
    for name, key in _children(node):
        if head == "*" or (head.startswith("$") and len(head) > 1):
            caps = captures
            if head != "*":
                var = head[1:]
                if var in captures and captures[var] != name:
                    continue
                caps = dict(captures, **{var: name})
        elif head == name:
            caps = captures
        else:
            continue
        if rest:
            yield from match_pattern(node[key], rest, caps)
        else:
            yield node, key, caps


def apply_pattern_replace(doc, rule, handler):
    parts = rule["key_pattern"].split(".")
    matches = list(match_pattern(doc, parts))
    if not matches:
        raise SkipRule()
    for container, key, caps in matches:
        value = substitute_deep(copy.deepcopy(rule.get("value")), caps)
        container[key] = handler.convert(value)


def get_path(doc, path):
    cur = doc
    for p in path.split("."):
        if isinstance(cur, Mapping) and p in cur:
            cur = cur[p]
        elif isinstance(cur, list) and p.isdigit() and int(p) < len(cur):
            cur = cur[int(p)]
        else:
            raise SkipRule()
    return cur


def apply_template(doc, rule, handler):
    parts = rule["key"].split(".")
    container = navigate(doc, parts)
    if not isinstance(container[parts[-1]], str):
        raise SkipRule()
    variables = {
        name: value_to_str(get_path(doc, path))
        for name, path in rule["variables"].items()
    }
    container[parts[-1]] = handler.convert(substitute(rule["template"], variables))


def strict_equals(a, b):
    a = to_plain(a)
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    return a == b


def apply_conditional(doc, rule, handler):
    parts = rule["key"].split(".")
    container = navigate(doc, parts)
    current = container[parts[-1]]
    cond = rule["condition"]
    if "current_value_equals" in cond and not strict_equals(current, cond["current_value_equals"]):
        raise SkipRule()
    if "current_value_not_equals" in cond and strict_equals(
        current, cond["current_value_not_equals"]
    ):
        raise SkipRule()
    if "current_value_matches" in cond and not re.search(
        cond["current_value_matches"], value_to_str(current)
    ):
        raise SkipRule()
    container[parts[-1]] = handler.convert(copy.deepcopy(rule.get("value")))


CONDITION_TYPES = ("current_value_equals", "current_value_not_equals", "current_value_matches")


def validate_rule(name, rule):
    """Return an error message for an invalid rule, or None."""
    if not isinstance(rule, dict):
        return None
    rtype = rule.get("type")
    if rtype == "pattern_replace":
        if not isinstance(rule.get("key_pattern"), str) or not rule["key_pattern"]:
            return "rule '%s': pattern_replace requires a 'key_pattern' string" % name
    elif rtype == "template_string":
        if not isinstance(rule.get("template"), str):
            return "rule '%s': template_string requires a 'template' string" % name
        variables = rule.get("variables")
        if not isinstance(variables, dict):
            return "rule '%s': template_string requires a 'variables' object" % name
        for var, path in variables.items():
            if not isinstance(path, str):
                return "rule '%s': variable '%s' must be a string key path" % (name, var)
        if not isinstance(rule.get("key"), str):
            return "rule '%s': template_string requires a 'key' string" % name
    elif rtype == "conditional_replace":
        cond = rule.get("condition")
        if not isinstance(cond, dict) or not any(c in cond for c in CONDITION_TYPES):
            return "rule '%s': conditional_replace requires a 'condition' with one of %s" % (
                name,
                ", ".join(CONDITION_TYPES),
            )
        if "current_value_matches" in cond:
            pat = cond["current_value_matches"]
            if not isinstance(pat, str):
                return "rule '%s': current_value_matches must be a regex string" % name
            try:
                re.compile(pat)
            except re.error as e:
                return "rule '%s': invalid regex %r: %s" % (name, pat, e)
        if not isinstance(rule.get("key"), str):
            return "rule '%s': conditional_replace requires a 'key' string" % name
    return None


RULE_FUNCS = {
    "replace_value": apply_replace,
    "rename_key": apply_rename,
    "merge_data": apply_merge,
    "pattern_replace": apply_pattern_replace,
    "template_string": apply_template,
    "conditional_replace": apply_conditional,
}


# ----------------------------------------------------------------- handlers


class JsonHandler:
    def __init__(self, text):
        self.text = text

    def load(self):
        try:
            return json.loads(self.text)
        except (ValueError, RecursionError) as e:
            raise ParseError(str(e))

    def convert(self, value):
        return value

    def _detect_indent(self):
        for line in self.text.splitlines()[1:]:
            stripped = line.lstrip(" \t")
            if stripped and len(stripped) != len(line):
                return line[: len(line) - len(stripped)]
        return None

    def dump(self, doc):
        if "\n" not in self.text.strip():
            out = json.dumps(doc, ensure_ascii=False)
        else:
            indent = self._detect_indent() or "  "
            out = json.dumps(doc, ensure_ascii=False, indent=indent)
        if self.text.endswith("\n"):
            out += "\n"
        return out


class YamlHandler:
    def __init__(self, text):
        self.text = text
        self.yaml = YAML(typ="rt")
        self.yaml.preserve_quotes = True
        self.yaml.width = 4096
        self._configure_indent()

    def _configure_indent(self):
        mapping_indent = None
        for line in self.text.splitlines():
            stripped = line.lstrip(" ")
            if not stripped or stripped.startswith("#") or stripped.startswith("-"):
                continue
            ind = len(line) - len(stripped)
            if ind > 0:
                mapping_indent = ind
                break
        if mapping_indent:
            self.yaml.indent(mapping=mapping_indent, sequence=mapping_indent, offset=0)
        # Detect indented sequences ("key:\n  - item")
        m = re.search(r"^( *)[^\s#-][^\n]*:\s*\n( *)- ", self.text, re.M)
        if m and len(m.group(2)) > len(m.group(1)):
            off = len(m.group(2)) - len(m.group(1))
            self.yaml.indent(
                mapping=mapping_indent or 2, sequence=off + 2, offset=off
            )

    def load(self):
        try:
            doc = self.yaml.load(self.text)
        except Exception as e:
            raise ParseError(str(e))
        if doc is None:
            doc = CommentedMap()
        return doc

    def convert(self, value):
        return value

    def dump(self, doc):
        buf = io.StringIO()
        self.yaml.dump(doc, buf)
        return buf.getvalue()


class TomlHandler:
    def __init__(self, text):
        self.text = text

    def load(self):
        try:
            return tomlkit.parse(self.text)
        except Exception as e:
            raise ParseError(str(e))

    def convert(self, value):
        if value is None:
            raise SkipRule()
        if isinstance(value, Mapping):
            return {k: self.convert(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.convert(v) for v in value]
        return value

    def dump(self, doc):
        return tomlkit.dumps(doc)


_INI_SECTION_RE = re.compile(r"^\s*\[(?P<name>[^\]]+)\]")
_INI_OPTION_RE = re.compile(r"^(?P<key>[^=:\s][^=:]*?)(?P<sep>\s*[=:]\s*)(?P<value>.*)$")


def ini_str(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


class IniHandler:
    def __init__(self, text):
        self.text = text

    def load(self):
        cp = configparser.ConfigParser(interpolation=None)
        cp.optionxform = str
        try:
            cp.read_string(self.text)
        except configparser.Error as e:
            raise ParseError(str(e))
        doc = {}
        defaults = cp.defaults()
        if defaults:
            doc[cp.default_section] = dict(defaults)
        for sec in cp.sections():
            doc[sec] = dict(cp._sections[sec])
        self.orig = copy.deepcopy(doc)
        self.default_section = cp.default_section
        return doc

    def convert(self, value):
        if isinstance(value, Mapping):
            return {k: ini_str(v) for k, v in value.items()}
        return ini_str(value)

    def _normalize(self, doc):
        """Make the document INI-shaped: top-level scalars go to DEFAULT."""
        result = {}
        for k, v in doc.items():
            if isinstance(v, Mapping):
                result.setdefault(k, {}).update({kk: ini_str(vv) for kk, vv in v.items()})
            else:
                result.setdefault(self.default_section, {})[k] = ini_str(v)
        return result

    def _layout(self):
        """Split the original text into preamble and per-section entries."""
        preamble = []
        sections = {}
        current = None
        last_entry = None
        for line in self.text.splitlines(keepends=True):
            m = _INI_SECTION_RE.match(line)
            if m:
                current = {"header": line, "entries": []}
                sections[m.group("name").strip()] = current
                last_entry = None
                continue
            if current is None:
                preamble.append(line)
                continue
            stripped = line.strip()
            if not stripped or stripped[0] in "#;":
                current["entries"].append([None, [line]])
                last_entry = None
                continue
            if line[0] in " \t" and last_entry is not None:
                last_entry[1].append(line)
                continue
            m = _INI_OPTION_RE.match(line.rstrip("\r\n"))
            if m:
                last_entry = [m.group("key").strip(), [line], m]
                current["entries"].append(last_entry)
            else:
                current["entries"].append([None, [line]])
                last_entry = None
        return preamble, sections

    def dump(self, doc):
        new = self._normalize(doc)
        preamble, layout = self._layout()
        out = list(preamble)
        nl = "\r\n" if "\r\n" in self.text else "\n"

        def ensure_nl():
            if out and not out[-1].endswith("\n"):
                out[-1] += nl

        for sec, values in new.items():
            orig_values = self.orig.get(sec, {})
            sec_layout = layout.get(sec)
            if sec_layout is None:
                ensure_nl()
                if out and out[-1].strip():
                    out.append(nl)
                out.append("[%s]%s" % (sec, nl))
                for k, v in values.items():
                    out.append("%s = %s%s" % (k, v, nl))
                continue
            ensure_nl()
            out.append(sec_layout["header"])
            new_keys = list(values.keys())
            orig_keys = list(orig_values.keys())
            emitted = set()
            body = []
            sep_default = " = "
            for entry in sec_layout["entries"]:
                key = entry[0]
                if key is None:
                    body.append(("raw", entry[1]))
                    continue
                m = entry[2]
                sep_default = m.group("sep")
                target = None
                if key in values and key not in emitted:
                    target = key
                elif key in orig_keys:
                    idx = orig_keys.index(key)
                    if idx < len(new_keys):
                        cand = new_keys[idx]
                        if cand not in orig_values and cand not in emitted:
                            target = cand
                if target is None:
                    continue
                emitted.add(target)
                if target == key and orig_values.get(key) == values[target]:
                    body.append(("raw", entry[1]))
                else:
                    ending = nl if entry[1][-1].endswith("\n") else ""
                    body.append(
                        ("raw", ["%s%s%s%s" % (target, m.group("sep"), values[target], ending)])
                    )
            # Append new keys before trailing blank/comment lines.
            extra = [
                "%s%s%s%s" % (k, sep_default, values[k], nl)
                for k in new_keys
                if k not in emitted
            ]
            if extra:
                insert_at = len(body)
                while insert_at > 0 and all(
                    not l.strip() for l in body[insert_at - 1][1]
                ):
                    insert_at -= 1
                if insert_at > 0:
                    last = body[insert_at - 1][1]
                    if not last[-1].endswith("\n"):
                        last[-1] += nl
                body.insert(insert_at, ("raw", extra))
            for _, lines in body:
                ensure_nl()
                out.extend(lines)
        return "".join(out)


HANDLERS = {
    "json": JsonHandler,
    "yaml": YamlHandler,
    "toml": TomlHandler,
    "ini": IniHandler,
}


# --------------------------------------------------------------------- main


def error(msg):
    print("Error: %s" % msg, file=sys.stderr)
    sys.exit(1)


def collect_files(target):
    files = []
    for root, dirs, names in os.walk(target):
        dirs.sort()
        for name in names:
            ext = os.path.splitext(name)[1].lower()
            if ext not in EXTENSIONS:
                continue
            full = os.path.join(root, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, target).replace(os.sep, "/")
            files.append((rel, full, EXTENSIONS[ext]))
    files.sort(key=lambda f: f[0])
    return files


def main(argv):
    if len(argv) != 2:
        print("Usage: python migrate.py RULES_FILE TARGET_DIR", file=sys.stderr)
        sys.exit(1)
    rules_path, target = argv

    if not os.path.isfile(rules_path):
        error("rules file not found: %s" % rules_path)
    try:
        with open(rules_path, encoding="utf-8") as fh:
            rules = json.load(fh)
    except (ValueError, OSError, UnicodeDecodeError):
        error("invalid rules file: %s" % rules_path)
    if not isinstance(rules, dict):
        error("invalid rules file: %s" % rules_path)

    for name, rule in sorted(rules.items(), key=lambda kv: kv[0]):
        msg = validate_rule(name, rule)
        if msg:
            error("invalid rule: %s" % msg)

    if not os.path.isdir(target):
        error("target directory not found: %s" % target)

    # Parse everything first so a broken file aborts before any modification.
    parsed = []
    for rel, full, fmt in collect_files(target):
        display = os.path.join(target, rel)
        try:
            with open(full, encoding="utf-8") as fh:
                text = fh.read()
            handler = HANDLERS[fmt](text)
            doc = handler.load()
        except (ParseError, UnicodeDecodeError, OSError):
            error("failed to parse %s" % display)
        parsed.append((rel, full, handler, doc))

    ordered = sorted(rules.items(), key=lambda kv: kv[0])

    for rel, full, handler, doc in parsed:
        applied = []
        for name, rule in ordered:
            if not isinstance(rule, dict):
                continue
            func = RULE_FUNCS.get(rule.get("type"))
            if func is None:
                continue
            if rule["type"] == "merge_data" and not glob_match(rule.get("glob", "**/*"), rel):
                continue
            before = fingerprint(doc)
            snapshot = copy.deepcopy(doc)
            try:
                func(doc, rule, handler)
            except SkipRule:
                doc = snapshot
                continue
            if fingerprint(doc) != before:
                applied.append(name)
        if applied:
            new_text = handler.dump(doc)
            with open(full, "w", encoding="utf-8", newline="") as fh:
                fh.write(new_text)
            print(
                json.dumps({"event": "file_updated", "file": rel, "rules_applied": applied}),
                flush=True,
            )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
