#!/usr/bin/env python3
"""Apply transformation rules from a rules.json file to a tree of config files."""

import configparser
import copy
import io
import json
import os
import re
import sys

EXTENSIONS = {
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".ini": "ini",
}


class ParseError(Exception):
    pass


# --------------------------------------------------------------------------
# Glob matching
# --------------------------------------------------------------------------

def glob_to_regex(pattern):
    """Translate a Unix shell-style glob into a regex over '/'-separated paths.

    `*` and `?` never cross directory separators; `**` matches any number of
    path segments (including zero when used as `**/`).
    """
    i, n = 0, len(pattern)
    out = []
    while i < n:
        c = pattern[i]
        if c == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                # '**'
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
    return re.compile("^" + "".join(out) + "$", re.DOTALL)


def glob_match(pattern, relpath):
    pattern = pattern.replace("\\", "/")
    while pattern.startswith("./"):
        pattern = pattern[2:]
    return glob_to_regex(pattern).match(relpath) is not None


# --------------------------------------------------------------------------
# Generic helpers
# --------------------------------------------------------------------------

def to_plain(obj):
    """Convert format-specific containers into plain Python structures."""
    if isinstance(obj, dict) or hasattr(obj, "items") and hasattr(obj, "keys"):
        return {str(k): to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_plain(v) for v in obj]
    if hasattr(obj, "unwrap"):
        try:
            return to_plain(obj.unwrap())
        except Exception:
            pass
    if isinstance(obj, bool):
        return bool(obj)
    if isinstance(obj, int):
        return int(obj)
    if isinstance(obj, float):
        return float(obj)
    if isinstance(obj, str):
        return str(obj)
    return obj


def is_mapping(obj):
    return isinstance(obj, dict) or (hasattr(obj, "items") and hasattr(obj, "keys")
                                     and not isinstance(obj, (str, bytes)))


def split_path(path):
    return [p for p in str(path).split(".")]


def get_parent(root, parts):
    """Return the mapping containing parts[-1], or None if the path is missing."""
    node = root
    for p in parts[:-1]:
        if not is_mapping(node) or p not in node:
            return None
        node = node[p]
    if not is_mapping(node):
        return None
    return node


# --------------------------------------------------------------------------
# Path resolution, patterns and templates
# --------------------------------------------------------------------------

_MISSING = object()
_TEMPLATE_RE = re.compile(r"\$\{([^}]*)\}")


def is_sequence(obj):
    return isinstance(obj, list)


def child_keys(node):
    """Yield (actual_key, string_component) pairs for a container node."""
    if is_mapping(node):
        for k in list(node.keys()):
            yield k, str(k)
    elif is_sequence(node):
        for i in range(len(node)):
            yield i, str(i)


def lookup_child(node, comp):
    """Return the actual key in `node` matching the path component, or _MISSING."""
    if is_mapping(node):
        if comp in node:
            return comp
        for k in node.keys():
            if str(k) == comp:
                return k
        return _MISSING
    if is_sequence(node):
        if comp.isdigit() and int(comp) < len(node):
            return int(comp)
    return _MISSING


def resolve_path(root, path):
    """Return (container, key) for a dotted path, or None if it doesn't exist."""
    parts = split_path(path)
    node = root
    for i, comp in enumerate(parts):
        key = lookup_child(node, comp)
        if key is _MISSING:
            return None
        if i == len(parts) - 1:
            return node, key
        node = node[key]
    return None


def get_value(root, path):
    loc = resolve_path(root, path)
    if loc is None:
        return _MISSING
    container, key = loc
    return container[key]


def stringify(value):
    value = to_plain(value)
    if value is None or isinstance(value, bool):
        return json.dumps(value)
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def substitute(template, variables):
    def repl(m):
        name = m.group(1)
        if name in variables:
            return variables[name]
        return m.group(0)
    return _TEMPLATE_RE.sub(repl, template)


def substitute_value(value, variables):
    if isinstance(value, str):
        return substitute(value, variables)
    if isinstance(value, dict):
        return {k: substitute_value(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute_value(v, variables) for v in value]
    return value


def match_pattern(root, pattern):
    """Return a list of (container, key, captures) for keys matching pattern."""
    parts = split_path(pattern)
    results = []

    def walk(node, idx, captures):
        comp = parts[idx]
        last = idx == len(parts) - 1
        if comp == "*" or (comp.startswith("$") and len(comp) > 1):
            candidates = []
            for key, s in child_keys(node):
                caps = captures
                if comp != "*":
                    name = comp[1:]
                    if name in captures and captures[name] != s:
                        continue
                    caps = dict(captures)
                    caps[name] = s
                candidates.append((key, caps))
        else:
            key = lookup_child(node, comp)
            candidates = [] if key is _MISSING else [(key, captures)]
        for key, caps in candidates:
            if last:
                results.append((node, key, caps))
            else:
                walk(node[key], idx + 1, caps)

    walk(root, 0, {})
    return results


def values_equal(a, b):
    a, b = to_plain(a), to_plain(b)
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    return a == b


def condition_holds(current, condition):
    if "current_value_equals" in condition:
        if not values_equal(current, condition["current_value_equals"]):
            return False
    if "current_value_not_equals" in condition:
        if values_equal(current, condition["current_value_not_equals"]):
            return False
    if "current_value_matches" in condition:
        if re.search(condition["current_value_matches"], stringify(current)) is None:
            return False
    return True


CONDITION_TYPES = ("current_value_equals", "current_value_not_equals", "current_value_matches")


def validate_rule(name, rule):
    """Return an error message for an invalid rule, or None."""
    if not is_mapping(rule):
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
        variables = rule.get("variables")
        if not isinstance(variables, dict):
            return "'variables' must be an object mapping names to key paths"
        for vname, vpath in variables.items():
            if not isinstance(vpath, str):
                return "variable '%s' must be a string key path" % vname
    elif rtype == "conditional_replace":
        cond = rule.get("condition")
        if not isinstance(cond, dict):
            return "missing required 'condition' block"
        if not any(c in cond for c in CONDITION_TYPES):
            return "'condition' must contain at least one of %s" % ", ".join(CONDITION_TYPES)
        if "current_value_matches" in cond:
            pat = cond["current_value_matches"]
            if not isinstance(pat, str):
                return "'current_value_matches' must be a regex string"
            try:
                re.compile(pat)
            except re.error as e:
                return "invalid regex in 'current_value_matches': %s" % e
    return None


# --------------------------------------------------------------------------
# Format handlers
# --------------------------------------------------------------------------

class Handler:
    """Base handler working on a nested mapping document."""

    def __init__(self, text):
        self.text = text
        self.doc = self.load(text)

    # Hooks to be overridden ----------------------------------------------
    def load(self, text):
        raise NotImplementedError

    def dump(self):
        raise NotImplementedError

    def convert_value(self, value):
        return copy.deepcopy(value)

    def new_mapping(self):
        return {}

    def rename_in_place(self, parent, old, new):
        """Rename key in `parent`, keeping its position when possible."""
        items = list(parent.items())
        value = parent[old]
        for k, _ in items:
            del parent[k]
        for k, v in items:
            if k == new:
                continue
            if k == old:
                parent[new] = value
            else:
                parent[k] = v

    # Rules -----------------------------------------------------------------
    def snapshot(self):
        return to_plain(self.doc)

    def replace_value(self, key, value):
        parts = split_path(key)
        parent = get_parent(self.doc, parts)
        if parent is None or parts[-1] not in parent:
            return
        parent[parts[-1]] = self.convert_value(value)

    def rename_key(self, old_key, new_key):
        old_parts = split_path(old_key)
        new_parts = split_path(new_key)
        if old_parts == new_parts:
            return
        parent = get_parent(self.doc, old_parts)
        if parent is None or old_parts[-1] not in parent:
            return
        if old_parts[:-1] == new_parts[:-1]:
            self.rename_in_place(parent, old_parts[-1], new_parts[-1])
            return
        value = parent[old_parts[-1]]
        # Ensure destination parent exists (creating intermediate mappings).
        node = self.doc
        for p in new_parts[:-1]:
            if p not in node or not is_mapping(node[p]):
                node[p] = self.new_mapping()
            node = node[p]
        del parent[old_parts[-1]]
        node[new_parts[-1]] = value

    def set_at(self, container, key, value):
        container[key] = self.convert_value(value)

    def pattern_replace(self, pattern, value):
        for container, key, caps in match_pattern(self.doc, pattern):
            self.set_at(container, key, substitute_value(copy.deepcopy(value), caps))

    def template_string(self, key, variables, template):
        loc = resolve_path(self.doc, key)
        if loc is None:
            return
        container, k = loc
        if not isinstance(to_plain(container[k]), str):
            return
        values = {}
        for name, path in variables.items():
            v = get_value(self.doc, path)
            if v is _MISSING:
                return
            values[name] = stringify(v)
        self.set_at(container, k, substitute(template, values))

    def conditional_replace(self, key, value, condition):
        loc = resolve_path(self.doc, key)
        if loc is None:
            return
        container, k = loc
        if condition_holds(container[k], condition):
            self.set_at(container, k, value)

    def merge_data(self, data):
        self._merge(self.doc, data)

    def _merge(self, target, data):
        for k, v in data.items():
            if is_mapping(v) and k in target and is_mapping(target[k]):
                self._merge(target[k], v)
            else:
                target[k] = self.convert_value(v)


class JsonHandler(Handler):
    def load(self, text):
        try:
            doc = json.loads(text)
        except (ValueError, RecursionError) as e:
            raise ParseError(str(e))
        if not isinstance(doc, dict):
            raise ParseError("top-level JSON value is not an object")
        return doc

    def _indent(self):
        m = re.search(r"^[ \t]*[\[{][ \t]*\r?\n([ \t]+)\S", self.text, re.M)
        if not m:
            stripped = self.text.strip()
            if stripped.startswith("{") and "\n" not in stripped:
                return None
            return 2
        ws = m.group(1)
        if ws.startswith("\t"):
            return "\t" * len(ws)
        return len(ws)

    def dump(self):
        indent = self._indent()
        if indent is None:
            out = json.dumps(self.doc, ensure_ascii=False)
        else:
            out = json.dumps(self.doc, indent=indent, ensure_ascii=False)
        newline = "\r\n" if "\r\n" in self.text else "\n"
        if newline != "\n":
            out = out.replace("\n", newline)
        if self.text.endswith(("\n", "\r\n")):
            out += newline
        return out


class YamlHandler(Handler):
    def _yaml(self):
        from ruamel.yaml import YAML

        y = YAML(typ="rt")
        y.preserve_quotes = True
        y.width = 4096
        return y

    def load(self, text):
        from ruamel.yaml.error import YAMLError

        y = self._yaml()
        try:
            doc = y.load(text)
        except (YAMLError, ValueError) as e:
            raise ParseError(str(e))
        except Exception as e:  # ruamel may raise various errors
            raise ParseError(str(e))
        if doc is None:
            from ruamel.yaml.comments import CommentedMap

            doc = CommentedMap()
        if not is_mapping(doc):
            raise ParseError("top-level YAML value is not a mapping")
        self._detect_indent(text)
        return doc

    def _detect_indent(self, text):
        self.map_indent = 2
        self.seq_indent = 2
        self.seq_offset = 0
        lines = text.splitlines()
        for idx, line in enumerate(lines):
            m = re.match(r"^(\s*)[^\s#-][^:]*:\s*(#.*)?$", line)
            if not m:
                continue
            base = len(m.group(1))
            for nxt in lines[idx + 1:]:
                if not nxt.strip() or nxt.strip().startswith("#"):
                    continue
                ind = len(nxt) - len(nxt.lstrip(" "))
                if ind > base:
                    if nxt.lstrip().startswith("- "):
                        self.seq_offset = ind - base
                        self.seq_indent = self.seq_offset + 2
                    elif self.map_indent == 2:
                        self.map_indent = ind - base
                break
        if self.seq_indent < self.seq_offset + 2:
            self.seq_indent = self.seq_offset + 2

    def convert_value(self, value):
        from ruamel.yaml.comments import CommentedMap, CommentedSeq

        if isinstance(value, dict):
            m = CommentedMap()
            for k, v in value.items():
                m[k] = self.convert_value(v)
            return m
        if isinstance(value, list):
            s = CommentedSeq()
            for v in value:
                s.append(self.convert_value(v))
            return s
        return value

    def new_mapping(self):
        from ruamel.yaml.comments import CommentedMap

        return CommentedMap()

    def rename_in_place(self, parent, old, new):
        keys = list(parent.keys())
        pos = keys.index(old)
        value = parent[old]
        if new in parent and new != old:
            if keys.index(new) < pos:
                pos -= 1
            del parent[new]
        del parent[old]
        parent.insert(pos, new, value)

    def dump(self):
        y = self._yaml()
        y.indent(mapping=self.map_indent, sequence=self.seq_indent, offset=self.seq_offset)
        if self.text.lstrip().startswith("---"):
            y.explicit_start = True
        buf = io.StringIO()
        y.dump(self.doc, buf)
        return buf.getvalue()


class TomlHandler(Handler):
    def load(self, text):
        import tomlkit
        from tomlkit.exceptions import TOMLKitError

        try:
            return tomlkit.parse(text)
        except (TOMLKitError, ValueError) as e:
            raise ParseError(str(e))
        except Exception as e:
            raise ParseError(str(e))

    def convert_value(self, value):
        import tomlkit

        if value is None:
            raise ValueError("TOML cannot represent null")
        if isinstance(value, dict):
            t = tomlkit.table()
            for k, v in value.items():
                if v is None:
                    continue
                t[k] = self.convert_value(v)
            return t
        if isinstance(value, list):
            return [self.convert_value(v) for v in value if v is not None]
        return value

    def new_mapping(self):
        import tomlkit

        return tomlkit.table()

    def rename_in_place(self, parent, old, new):
        value = parent[old]
        if new in parent:
            del parent[new]
        # Rebuild key order in the container so the key keeps its position.
        items = list(parent.items())
        try:
            for k, _ in items:
                del parent[k]
            for k, v in items:
                parent[new if k == old else k] = v
        except Exception:
            # Fallback: simple pop and append.
            if old in parent:
                del parent[old]
            parent[new] = value

    def replace_value(self, key, value):
        if value is None:
            return  # not representable in TOML; skip
        super().replace_value(key, value)

    def set_at(self, container, key, value):
        if value is None:
            return  # not representable in TOML; skip
        super().set_at(container, key, value)

    def dump(self):
        import tomlkit

        return tomlkit.dumps(self.doc)


def _ini_str(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


class IniHandler(Handler):
    """INI handler: sections are top-level mappings, options are their keys."""

    def load(self, text):
        cp = configparser.ConfigParser(interpolation=None, strict=False)
        cp.optionxform = str
        try:
            cp.read_string(text)
        except configparser.Error as e:
            raise ParseError(str(e))
        self.cp = cp
        doc = {}
        defaults = dict(cp.defaults())
        if defaults:
            doc[cp.default_section] = defaults
        for section in cp.sections():
            # Only the section's own options (not inherited DEFAULT ones).
            doc[section] = dict(cp._sections.get(section, {}))
        self._delim = " = "
        m = re.search(r"^[^\s\[;#][^=:\n]*?(\s*[=:]\s*)", text, re.M)
        if m:
            self._delim = m.group(1)
        return doc

    def convert_value(self, value):
        if isinstance(value, dict):
            return {k: self.convert_value(v) for k, v in value.items()}
        return _ini_str(value)

    def _merge(self, target, data):
        for k, v in data.items():
            if target is self.doc:
                # Top level: mappings are sections, scalars go to DEFAULT.
                if isinstance(v, dict):
                    sec = target.setdefault(k, {})
                    if not isinstance(sec, dict):
                        sec = target[k] = {}
                    for ok, ov in v.items():
                        target[k][ok] = _ini_str(ov)
                else:
                    target.setdefault("DEFAULT", {})[k] = _ini_str(v)
            else:
                target[k] = _ini_str(v)

    def dump(self):
        out = []
        newline = "\n"
        sections = list(self.doc.items())
        sections.sort(key=lambda kv: kv[0] != "DEFAULT")
        first = True
        for name, opts in sections:
            if not is_mapping(opts):
                continue
            if not first:
                out.append("")
            first = False
            out.append("[%s]" % name)
            for k, v in opts.items():
                v = _ini_str(v) if not isinstance(v, str) else v
                if "\n" in v:
                    v = v.replace("\n", "\n\t")
                out.append("%s%s%s" % (k, self._delim, v))
        return newline.join(out) + newline


HANDLERS = {
    "json": JsonHandler,
    "yaml": YamlHandler,
    "toml": TomlHandler,
    "ini": IniHandler,
}


# --------------------------------------------------------------------------
# Main driver
# --------------------------------------------------------------------------

def error(msg):
    sys.stderr.write("Error: %s\n" % msg)
    sys.exit(1)


def collect_files(target):
    files = []
    for dirpath, dirnames, filenames in os.walk(target):
        dirnames.sort()
        for name in sorted(filenames):
            ext = os.path.splitext(name)[1].lower()
            if ext not in EXTENSIONS:
                continue
            full = os.path.join(dirpath, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, target).replace(os.sep, "/")
            files.append((rel, full, EXTENSIONS[ext]))
    files.sort(key=lambda t: t[0])
    return files


def apply_rule(handler, rule):
    rtype = rule.get("type")
    if rtype == "replace_value":
        handler.replace_value(rule["key"], rule.get("value"))
    elif rtype == "rename_key":
        handler.rename_key(rule["old_key"], rule["new_key"])
    elif rtype == "merge_data":
        data = rule.get("data") or {}
        if is_mapping(data):
            handler.merge_data(data)
    elif rtype == "pattern_replace":
        handler.pattern_replace(rule["key_pattern"], rule.get("value"))
    elif rtype == "template_string":
        handler.template_string(rule["key"], rule["variables"], rule["template"])
    elif rtype == "conditional_replace":
        handler.conditional_replace(rule["key"], rule.get("value"), rule["condition"])


def rule_applies(rule, rel):
    if rule.get("type") == "merge_data":
        pattern = rule.get("glob")
        if pattern is None:
            return True
        return glob_match(pattern, rel)
    return True


def main(argv):
    if len(argv) != 3:
        sys.stderr.write("Usage: python migrate.py RULES_FILE TARGET_DIR\n")
        sys.exit(1)
    rules_path, target = argv[1], argv[2]

    if not os.path.isfile(rules_path):
        error("rules file not found: %s" % rules_path)
    try:
        with open(rules_path, encoding="utf-8") as f:
            rules = json.load(f)
    except (ValueError, OSError):
        error("invalid rules file: %s" % rules_path)
    if not isinstance(rules, dict):
        error("invalid rules file: %s" % rules_path)

    if not os.path.isdir(target):
        error("target directory not found: %s" % target)

    rule_names = sorted(rules.keys())
    for name in rule_names:
        problem = validate_rule(name, rules[name])
        if problem:
            error("invalid rule '%s': %s" % (name, problem))

    # Parse everything up front so a broken file aborts before any write.
    loaded = []
    for rel, full, fmt in collect_files(target):
        display = os.path.join(target, rel)
        try:
            with open(full, encoding="utf-8") as f:
                text = f.read()
            handler = HANDLERS[fmt](text)
        except (ParseError, UnicodeDecodeError, OSError):
            error("failed to parse %s" % display)
        loaded.append((rel, full, handler))

    for rel, full, handler in loaded:
        applied = []
        before = handler.snapshot()
        for name in rule_names:
            rule = rules[name]
            if not is_mapping(rule) or not rule_applies(rule, rel):
                continue
            try:
                apply_rule(handler, rule)
            except (KeyError, TypeError, ValueError):
                continue
            after = handler.snapshot()
            if after != before:
                applied.append(name)
                before = after
        if applied:
            out = handler.dump()
            with open(full, "w", encoding="utf-8", newline="") as f:
                f.write(out)
            sys.stdout.write(json.dumps(
                {"event": "file_updated", "file": rel, "rules_applied": applied}
            ) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main(sys.argv)
