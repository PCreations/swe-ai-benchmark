#!/usr/bin/env python3
"""Config migration tool: apply transformation rules to a tree of config files."""

import configparser
import io
import json
import os
import re
import sys
from collections.abc import Mapping, MutableMapping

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
    pass


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def to_plain(obj):
    """Convert format-specific containers/scalars into plain Python values."""
    if hasattr(obj, "unwrap") and callable(obj.unwrap):
        try:
            return to_plain(obj.unwrap())
        except Exception:
            pass
    if isinstance(obj, Mapping):
        return {str(k): to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_plain(v) for v in obj]
    if isinstance(obj, bool):
        return bool(obj)
    if isinstance(obj, int):
        return int(obj)
    if isinstance(obj, float):
        return float(obj)
    if isinstance(obj, str):
        return str(obj)
    if obj is None:
        return None
    return str(obj)


def same(a, b):
    try:
        return json.dumps(to_plain(a), sort_keys=True) == json.dumps(
            to_plain(b), sort_keys=True
        )
    except (TypeError, ValueError):
        return False


def split_path(key):
    return [p for p in str(key).split(".")]


def glob_to_regex(pattern):
    i, n = 0, len(pattern)
    out = []
    while i < n:
        c = pattern[i]
        if c == "*":
            if pattern[i:i + 2] == "**":
                # '**/' matches zero or more directories
                if pattern[i:i + 3] == "**/":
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
                out.append(re.escape(c))
            else:
                stuff = pattern[i + 1:j]
                if stuff and stuff[0] in "!^":
                    stuff = "^" + stuff[1:]
                stuff = stuff.replace("\\", "\\\\")
                out.append("[" + stuff + "]")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("^" + "".join(out) + "$")


def glob_match(pattern, path):
    pattern = pattern.replace("\\", "/")
    while pattern.startswith("./"):
        pattern = pattern[2:]
    return bool(glob_to_regex(pattern).match(path))


# ---------------------------------------------------------------------------
# Format handlers
# ---------------------------------------------------------------------------

class Handler:
    def __init__(self, text):
        self.text = text
        self.data = self.load(text)

    def convert(self, value):
        return value

    def can_set(self, value):
        return True


class JsonHandler(Handler):
    def load(self, text):
        try:
            return json.loads(text)
        except ValueError as e:
            raise ParseError(str(e))

    def dump(self):
        text = self.text
        indent = None
        stripped = text.strip()
        if "\n" in stripped:
            for line in stripped.splitlines()[1:]:
                m = re.match(r"^([ \t]+)\S", line)
                if m:
                    ws = m.group(1)
                    indent = ws if "\t" in ws else len(ws)
                    break
            if indent is None:
                indent = 2
        if indent is None:
            # Single-line JSON: detect spacing style
            seps = (", ", ": ")
            if stripped and not re.search(r'[,:]\s', stripped):
                seps = (",", ":")
            out = json.dumps(self.data, ensure_ascii=False, separators=seps)
        else:
            out = json.dumps(self.data, ensure_ascii=False, indent=indent)
        if text.endswith("\n") or not text:
            out += "\n"
        return out


class YamlHandler(Handler):
    def load(self, text):
        from ruamel.yaml import YAML

        self.yaml = YAML(typ="rt")
        self.yaml.preserve_quotes = True
        self.yaml.width = 4096
        self._detect_indent(text)
        try:
            data = self.yaml.load(text)
        except Exception as e:
            raise ParseError(str(e))
        if data is None:
            from ruamel.yaml.comments import CommentedMap

            data = CommentedMap()
        return data

    def _detect_indent(self, text):
        mapping = None
        seq_indent = None
        seq_offset = None
        lines = text.splitlines()
        for idx, line in enumerate(lines):
            m = re.match(r"^(\s*)(\S.*)$", line)
            if not m or m.group(2).startswith("#"):
                continue
            cur = len(m.group(1))
            content = m.group(2)
            if content.endswith(":") or re.match(r"^[^#'\"]*:\s*(#.*)?$", content):
                # find next meaningful line
                for nxt in lines[idx + 1:]:
                    mm = re.match(r"^(\s*)(\S.*)$", nxt)
                    if not mm or mm.group(2).startswith("#"):
                        continue
                    ncur = len(mm.group(1))
                    if mm.group(2).startswith("- ") or mm.group(2) == "-":
                        if seq_offset is None:
                            seq_offset = ncur - cur
                            # find content indent after dash
                            dm = re.match(r"^-(\s+)", mm.group(2))
                            seq_indent = seq_offset + (len(dm.group(1)) + 1 if dm else 2)
                    elif ncur > cur and mapping is None:
                        mapping = ncur - cur
                    break
        mapping = mapping or 2
        if seq_offset is None:
            seq_offset = 0
            seq_indent = 2
        if seq_indent < seq_offset + 2:
            seq_indent = seq_offset + 2
        try:
            self.yaml.indent(mapping=mapping, sequence=seq_indent, offset=seq_offset)
        except Exception:
            pass

    def dump(self):
        buf = io.StringIO()
        self.yaml.dump(self.data, buf)
        return buf.getvalue()


class TomlHandler(Handler):
    def load(self, text):
        import tomlkit

        try:
            return tomlkit.parse(text)
        except Exception as e:
            raise ParseError(str(e))

    def can_set(self, value):
        def ok(v):
            if v is None:
                return False
            if isinstance(v, Mapping):
                return all(ok(x) for x in v.values())
            if isinstance(v, list):
                return all(ok(x) for x in v)
            return True

        return ok(value)

    def dump(self):
        import tomlkit

        return tomlkit.dumps(self.data)


def ini_str(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


class IniHandler(Handler):
    """INI files: sections are top-level mappings, options are string values."""

    def load(self, text):
        parser = configparser.ConfigParser(
            interpolation=None, default_section="\x00__no_default__", strict=False
        )
        parser.optionxform = str
        try:
            parser.read_string(text)
        except configparser.Error as e:
            raise ParseError(str(e))
        self._sep = " = "
        for line in text.splitlines():
            m = re.match(r"^[^\[#;\s][^=:]*?(\s*[=:]\s*)", line)
            if m:
                self._sep = m.group(1)
                break
        data = {}
        for sec in parser.sections():
            data[sec] = {k: v for k, v in parser._sections[sec].items()}
        return data

    def convert(self, value):
        if isinstance(value, Mapping):
            return {str(k): ini_str(v) for k, v in value.items()}
        return ini_str(value)

    def dump(self):
        chunks = []
        top = {k: v for k, v in self.data.items() if not isinstance(v, Mapping)}
        if top:
            chunks.append("\n".join(
                "%s%s%s" % (k, self._sep, ini_str(v)) for k, v in top.items()))
        for sec, opts in self.data.items():
            if not isinstance(opts, Mapping):
                continue
            lines = ["[%s]" % sec]
            for k, v in opts.items():
                v = ini_str(v) if not isinstance(v, Mapping) else json.dumps(to_plain(v))
                if v is None:
                    lines.append(k)
                else:
                    lines.append("%s%s%s" % (k, self._sep, v))
            chunks.append("\n".join(lines))
        return "\n\n".join(chunks) + "\n" if chunks else ""


HANDLERS = {
    "json": JsonHandler,
    "yaml": YamlHandler,
    "toml": TomlHandler,
    "ini": IniHandler,
}


# ---------------------------------------------------------------------------
# Rule operations
# ---------------------------------------------------------------------------

def resolve_parent(data, parts):
    node = data
    for p in parts[:-1]:
        if not isinstance(node, Mapping) or p not in node:
            raise SkipRule()
        node = node[p]
    if not isinstance(node, MutableMapping):
        raise SkipRule()
    return node


def apply_replace(handler, rule):
    parts = split_path(rule.get("key", ""))
    value = rule.get("value")
    parent = resolve_parent(handler.data, parts)
    last = parts[-1]
    if last not in parent:
        raise SkipRule()
    if isinstance(handler, IniHandler) and parent is handler.data and not isinstance(value, Mapping):
        raise SkipRule()
    if not handler.can_set(value):
        raise SkipRule()
    new = handler.convert(value)
    if same(parent[last], new):
        return False
    parent[last] = new
    return True


def rename_in_place(mapping, old, new):
    """Rename a key preserving its position where possible."""
    value = mapping[old]
    try:
        from ruamel.yaml.comments import CommentedMap

        if isinstance(mapping, CommentedMap):
            pos = list(mapping.keys()).index(old)
            if new in mapping:
                del mapping[new]
                pos = list(mapping.keys()).index(old)
            del mapping[old]
            mapping.insert(pos, new, value)
            return
    except ImportError:
        pass
    if type(mapping) is dict:
        items = [(k, v) for k, v in mapping.items() if k != new or k == old]
        mapping.clear()
        for k, v in items:
            if k == old:
                mapping[new] = value
            else:
                mapping[k] = v
        return
    # Generic (e.g. tomlkit): remove and re-add
    del mapping[old]
    if new in mapping:
        del mapping[new]
    mapping[new] = value


def apply_rename(handler, rule):
    old_parts = split_path(rule.get("old_key", ""))
    new_parts = split_path(rule.get("new_key", ""))
    if old_parts == new_parts:
        return False
    old_parent = resolve_parent(handler.data, old_parts)
    if old_parts[-1] not in old_parent:
        raise SkipRule()
    if old_parts[:-1] == new_parts[:-1]:
        rename_in_place(old_parent, old_parts[-1], new_parts[-1])
        return True
    # Move across parents: create intermediate mappings as needed
    node = handler.data
    for p in new_parts[:-1]:
        if p not in node:
            node[p] = {}
            node = node[p]
        else:
            node = node[p]
            if not isinstance(node, MutableMapping):
                raise SkipRule()
    if isinstance(handler, IniHandler) and node is handler.data and not isinstance(old_parent[old_parts[-1]], Mapping):
        raise SkipRule()
    value = old_parent[old_parts[-1]]
    del old_parent[old_parts[-1]]
    node[new_parts[-1]] = value
    return True


def deep_merge(target, data, handler, top=False):
    changed = False
    for k, v in data.items():
        k = str(k)
        if isinstance(v, Mapping) and k in target and isinstance(target[k], MutableMapping):
            if deep_merge(target[k], v, handler):
                changed = True
            continue
        if not handler.can_set(v):
            continue
        if isinstance(handler, IniHandler):
            if top and not isinstance(v, Mapping):
                continue
            new = handler.convert(v)
        else:
            new = v
        if k in target and same(target[k], new):
            continue
        target[k] = new
        changed = True
    return changed


def apply_merge(handler, rule, relpath):
    pattern = rule.get("glob")
    if pattern is not None and not glob_match(pattern, relpath):
        raise SkipRule()
    data = rule.get("data")
    if not isinstance(data, Mapping) or not isinstance(handler.data, MutableMapping):
        raise SkipRule()
    return deep_merge(handler.data, data, handler, top=True)


# ---------------------------------------------------------------------------
# Checkpoint 2 rule operations
# ---------------------------------------------------------------------------

VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
PATTERN_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")


def is_seq(node):
    return isinstance(node, list)


def children(node):
    if isinstance(node, Mapping):
        return [(str(k), k) for k in list(node.keys())]
    if is_seq(node):
        return [(str(i), i) for i in range(len(node))]
    return []


def compile_component(comp):
    """Return (kind, payload): ('any', None), ('lit', text) or ('re', (regex, names))."""
    if comp == "*":
        return ("any", None)
    if "$" not in comp and "*" not in comp:
        return ("lit", comp)
    out = []
    names = []
    pos = 0
    for m in PATTERN_VAR_RE.finditer(comp):
        out.append(_lit_re(comp[pos:m.start()]))
        name = m.group(1) or m.group(2)
        names.append(name)
        out.append("(.+?)" if m.end() < len(comp) else "(.+)")
        pos = m.end()
    out.append(_lit_re(comp[pos:]))
    return ("re", (re.compile("^" + "".join(out) + "$", re.S), names))


def _lit_re(text):
    return ".*".join(re.escape(p) for p in text.split("*"))


def match_pattern(data, pattern):
    """Yield (container, key, captures) for every path matching the pattern."""
    comps = [compile_component(c) for c in split_path(pattern)]
    results = []

    def walk(node, idx, caps):
        last = idx == len(comps) - 1
        kind, payload = comps[idx]
        for label, key in children(node):
            new_caps = caps
            if kind == "lit":
                if label != payload:
                    continue
            elif kind == "re":
                regex, names = payload
                m = regex.match(label)
                if not m:
                    continue
                new_caps = dict(caps)
                ok = True
                for name, val in zip(names, m.groups()):
                    if name in new_caps and new_caps[name] != val:
                        ok = False
                        break
                    new_caps[name] = val
                if not ok:
                    continue
            if last:
                results.append((node, key, new_caps))
            else:
                walk(node[key], idx + 1, new_caps)

    if comps:
        walk(data, 0, {})
    return results


def substitute(value, variables):
    if isinstance(value, str):
        return VAR_RE.sub(
            lambda m: variables[m.group(1)] if m.group(1) in variables else m.group(0),
            value)
    if isinstance(value, Mapping):
        return {k: substitute(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute(v, variables) for v in value]
    return value


def set_child(handler, container, key, value):
    if isinstance(handler, IniHandler) and container is handler.data and not isinstance(value, Mapping):
        return False
    if not handler.can_set(value):
        return False
    new = handler.convert(value)
    if same(container[key], new):
        return False
    container[key] = new
    return True


def apply_pattern_replace(handler, rule):
    pattern = rule.get("key_pattern")
    changed = False
    for container, key, caps in match_pattern(handler.data, pattern):
        value = substitute(rule.get("value"), caps)
        if set_child(handler, container, key, value):
            changed = True
    return changed


def lookup(data, path):
    """Return (container, key) for a dotted path, supporting list indices."""
    parts = split_path(path)
    node = data
    for i, p in enumerate(parts):
        if isinstance(node, Mapping):
            if p not in node:
                raise SkipRule()
            key = p
        elif is_seq(node):
            if not re.match(r"^\d+$", p) or int(p) >= len(node):
                raise SkipRule()
            key = int(p)
        else:
            raise SkipRule()
        if i == len(parts) - 1:
            return node, key
        node = node[key]
    raise SkipRule()


def stringify(value):
    v = to_plain(value)
    if isinstance(v, str):
        return v
    return str(v)


def apply_template(handler, rule):
    key = rule.get("key")
    if not isinstance(key, str):
        raise SkipRule()
    container, k = lookup(handler.data, key)
    if not isinstance(container[k], str):
        raise SkipRule()
    values = {}
    for name, path in rule.get("variables", {}).items():
        c, kk = lookup(handler.data, path)
        values[name] = stringify(c[kk])
    result = substitute(rule["template"], values)
    return set_child(handler, container, k, result)


def strict_equal(a, b):
    a, b = to_plain(a), to_plain(b)
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(strict_equal(a[x], b[x]) for x in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(strict_equal(x, y) for x, y in zip(a, b))
    return a == b


def apply_conditional(handler, rule):
    key = rule.get("key")
    if not isinstance(key, str):
        raise SkipRule()
    container, k = lookup(handler.data, key)
    current = container[k]
    cond = rule["condition"]
    if "current_value_equals" in cond and not strict_equal(current, cond["current_value_equals"]):
        raise SkipRule()
    if "current_value_not_equals" in cond and strict_equal(current, cond["current_value_not_equals"]):
        raise SkipRule()
    if "current_value_matches" in cond and not re.search(cond["current_value_matches"], stringify(current)):
        raise SkipRule()
    return set_child(handler, container, k, rule.get("value"))


CONDITION_TYPES = ("current_value_equals", "current_value_not_equals", "current_value_matches")


def validate_rule(name, rule):
    """Return an error message, or None if the rule is valid."""
    if not isinstance(rule, Mapping):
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
        if not isinstance(variables, Mapping):
            return "'variables' must be an object mapping names to key paths"
        for vname, path in variables.items():
            if not isinstance(path, str):
                return "variable '%s' must be a string key path" % vname
    elif rtype == "conditional_replace":
        if "condition" not in rule:
            return "missing required field 'condition'"
        cond = rule["condition"]
        if not isinstance(cond, Mapping):
            return "'condition' must be an object"
        if not any(c in cond for c in CONDITION_TYPES):
            return "'condition' must contain at least one of: %s" % ", ".join(CONDITION_TYPES)
        if "current_value_matches" in cond:
            pat = cond["current_value_matches"]
            if not isinstance(pat, str):
                return "'current_value_matches' must be a regex string"
            try:
                re.compile(pat)
            except re.error as e:
                return "invalid regex in 'current_value_matches': %s" % e
    return None


def apply_rule(handler, rule, relpath):
    rtype = rule.get("type") if isinstance(rule, Mapping) else None
    try:
        if rtype == "replace_value":
            return apply_replace(handler, rule)
        if rtype == "rename_key":
            return apply_rename(handler, rule)
        if rtype == "merge_data":
            return apply_merge(handler, rule, relpath)
        if rtype == "pattern_replace":
            return apply_pattern_replace(handler, rule)
        if rtype == "template_string":
            return apply_template(handler, rule)
        if rtype == "conditional_replace":
            return apply_conditional(handler, rule)
    except SkipRule:
        return False
    return False


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def fail(msg):
    sys.stderr.write("Error: %s\n" % msg)
    sys.exit(1)


def collect_files(root):
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in filenames:
            ext = os.path.splitext(name)[1].lower()
            if ext not in EXTENSIONS:
                continue
            full = os.path.join(dirpath, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            found.append((rel, full, EXTENSIONS[ext]))
    found.sort(key=lambda t: t[0])
    return found


def main(argv):
    if len(argv) != 2:
        sys.stderr.write("Usage: python migrate.py RULES_FILE TARGET_DIR\n")
        sys.exit(1)
    rules_path, target = argv
    if not os.path.isfile(rules_path):
        fail("rules file not found: %s" % rules_path)
    try:
        with open(rules_path, "r", encoding="utf-8") as f:
            rules = json.load(f)
    except (ValueError, OSError, UnicodeDecodeError):
        fail("invalid rules file: %s" % rules_path)
    if not isinstance(rules, dict):
        fail("invalid rules file: %s" % rules_path)
    for name in sorted(rules.keys()):
        err = validate_rule(name, rules[name])
        if err:
            fail("invalid rule '%s': %s" % (name, err))
    if not os.path.isdir(target):
        fail("target directory not found: %s" % target)

    # Parse every file first so a parse failure leaves the tree untouched.
    handlers = []
    for rel, full, fmt in collect_files(target):
        display = os.path.join(target, rel) if target else rel
        try:
            with open(full, "r", encoding="utf-8") as f:
                text = f.read()
            handler = HANDLERS[fmt](text)
        except (ParseError, UnicodeDecodeError, OSError):
            fail("failed to parse %s" % display)
        handlers.append((rel, full, handler))

    rule_names = sorted(rules.keys())
    for rel, full, handler in handlers:
        applied = []
        for name in rule_names:
            if apply_rule(handler, rules[name], rel):
                applied.append(name)
        if not applied:
            continue
        out = handler.dump()
        with open(full, "w", encoding="utf-8") as f:
            f.write(out)
        sys.stdout.write(json.dumps(
            {"event": "file_updated", "file": rel, "rules_applied": applied}) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main(sys.argv[1:])
