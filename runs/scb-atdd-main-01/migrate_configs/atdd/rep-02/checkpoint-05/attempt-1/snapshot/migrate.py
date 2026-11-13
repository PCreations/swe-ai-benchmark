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
        elif c == "{" and "}" in pattern[i + 1:]:
            j = pattern.index("}", i + 1)
            alts = pattern[i + 1:j].split(",")
            out.append("(?:" + "|".join(
                glob_to_regex(a).pattern[1:-1] for a in alts) + ")")
            i = j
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


def split_segments(path):
    """Split a dotted path on '.' characters that are not inside brackets."""
    segs, buf, depth = [], [], 0
    for c in str(path):
        if c == "[":
            depth += 1
        elif c == "]" and depth > 0:
            depth -= 1
        if c == "." and depth == 0:
            segs.append("".join(buf))
            buf = []
        else:
            buf.append(c)
    segs.append("".join(buf))
    return segs


def parse_literal(raw):
    if raw == "true":
        return True
    if raw == "false":
        return False
    if raw == "null":
        return None
    if re.fullmatch(r"[+-]?\d+", raw):
        return int(raw)
    if re.fullmatch(r"[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?", raw):
        try:
            return float(raw)
        except ValueError:
            pass
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        return raw[1:-1]
    return raw


def parse_selector(body):
    body = body.strip()
    if body == "*":
        return ("all",)
    if re.fullmatch(r"-?\d+", body):
        return ("idx", int(body))
    if body.startswith("?"):
        conds = []
        for part in body[1:].split("&"):
            if "=" not in part:
                raise ValueError("bad filter")
            k, raw = part.split("=", 1)
            k, raw = k.strip(), raw.strip()
            conds.append((k, raw, parse_literal(raw)))
        return ("filter", conds)
    raise ValueError("bad selector")


def parse_pattern(path, wildcards):
    """Tokenize a path into a list of components.

    Tokens: ("key", s), ("wild",), ("cap", name), ("all",), ("idx", n),
    ("filter", conds).  `wildcards` enables `*` and `$name` segments.
    """
    tokens = []
    for seg in split_segments(path):
        m = re.match(r"^(.*?)((?:\[[^\[\]]*\])+)$", seg)
        if m and m.group(2):
            name, sels = m.group(1), re.findall(r"\[([^\[\]]*)\]", m.group(2))
            try:
                parsed = [parse_selector(s) for s in sels]
            except ValueError:
                name, parsed = seg, []
        else:
            name, parsed = seg, []
        if name != "" or not parsed:
            if wildcards and name == "*":
                tokens.append(("wild",))
            elif wildcards and name.startswith("$") and len(name) > 1:
                tokens.append(("cap", name[1:]))
            else:
                tokens.append(("key", name))
        tokens.extend(parsed)
    return tokens


def _filter_value(elem, key):
    node = elem
    for comp in split_path(key):
        k = lookup_child(node, comp) if is_mapping(node) else _MISSING
        if k is _MISSING:
            return _MISSING
        node = node[k]
    return node


def filter_matches(elem, conds):
    if not is_mapping(elem):
        return False
    for key, raw, parsed in conds:
        v = _filter_value(elem, key)
        if v is _MISSING:
            return False
        if values_equal(v, parsed):
            continue
        pv = to_plain(v)
        if isinstance(pv, str) and pv == raw:
            continue
        return False
    return True


def walk_tokens(root, tokens):
    """Return a list of (container, key, captures) matched by tokens."""
    results = []
    if not tokens:
        return results

    def walk(node, idx, captures):
        tok = tokens[idx]
        kind = tok[0]
        candidates = []
        if kind == "key":
            key = lookup_child(node, tok[1])
            if key is not _MISSING:
                candidates.append((key, captures))
        elif kind == "wild":
            candidates = [(key, captures) for key, _ in child_keys(node)]
        elif kind == "cap":
            name = tok[1]
            for key, s in child_keys(node):
                if name in captures and captures[name] != s:
                    continue
                caps = dict(captures)
                caps[name] = s
                candidates.append((key, caps))
        elif is_sequence(node):
            if kind == "all":
                candidates = [(i, captures) for i in range(len(node))]
            elif kind == "idx":
                i = tok[1]
                if -len(node) <= i < len(node):
                    candidates.append((i % len(node), captures))
            elif kind == "filter":
                candidates = [(i, captures) for i in range(len(node))
                              if filter_matches(node[i], tok[1])]
        for key, caps in candidates:
            if idx == len(tokens) - 1:
                results.append((node, key, caps))
            else:
                walk(node[key], idx + 1, caps)

    walk(root, 0, {})
    return results


def resolve_all(root, path):
    """All (container, key) locations for a path (no glob wildcards)."""
    return [(c, k) for c, k, _ in walk_tokens(root, parse_pattern(path, False))]


def resolve_path(root, path):
    """Return (container, key) for a path, or None if it doesn't exist."""
    locs = resolve_all(root, path)
    return locs[0] if locs else None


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
    return walk_tokens(root, parse_pattern(pattern, True))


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
        if "[" in str(key):
            for container, k in resolve_all(self.doc, key):
                self.set_at(container, k, value)
            return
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
        locs = [(c, k) for c, k in resolve_all(self.doc, key)
                if isinstance(to_plain(c[k]), str)]
        if not locs:
            return
        values = {}
        for name, path in variables.items():
            v = get_value(self.doc, path)
            if v is _MISSING:
                return
            values[name] = stringify(v)
        result = substitute(template, values)
        for container, k in locs:
            self.set_at(container, k, result)

    def conditional_replace(self, key, value, condition):
        for container, k in resolve_all(self.doc, key):
            if condition_holds(container[k], condition):
                self.set_at(container, k, value)

    # Inheritance -------------------------------------------------------------
    def get_directive(self, pattern):
        parts = split_path(pattern)
        parent = get_parent(self.doc, parts)
        if parent is None or parts[-1] not in parent:
            return _MISSING
        return parent[parts[-1]]

    def remove_directive(self, pattern):
        parts = split_path(pattern)
        chain = [self.doc]
        node = self.doc
        for p in parts[:-1]:
            node = node[p]
            chain.append(node)
        del chain[-1][parts[-1]]
        # Remove now-empty parent mappings (never the root).
        for i in range(len(parts) - 1, 0, -1):
            if len(chain[i]) == 0:
                del chain[i - 1][parts[i - 1]]
            else:
                break

    def inherit(self, parent_data):
        """Deep-merge plain parent data underneath the current document."""
        self._inherit(self.doc, parent_data)

    def _inherit(self, target, data):
        for k, v in data.items():
            if k in target:
                if is_mapping(v) and is_mapping(target[k]):
                    self._inherit(target[k], v)
            else:
                try:
                    target[k] = self.convert_value(v)
                except ValueError:
                    continue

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

    def _inherit(self, target, data):
        if target is self.doc:
            for k, v in data.items():
                if is_mapping(v):
                    sec = target.setdefault(k, {})
                    if is_mapping(sec):
                        for ok, ov in v.items():
                            if ok not in sec:
                                sec[ok] = _ini_str(ov)
                else:
                    sec = target.setdefault("DEFAULT", {})
                    if k not in sec:
                        sec[k] = _ini_str(v)
        else:
            super()._inherit(target, data)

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


USAGE = "Usage: python migrate.py RULES_FILE TARGET_DIR [--inheritance INHERITANCE_FILE]\n"


def parse_args(argv):
    positional = []
    inheritance = None
    args = list(argv[1:])
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--inheritance":
            if i + 1 >= len(args) or inheritance is not None:
                return None
            inheritance = args[i + 1]
            i += 2
            continue
        if a.startswith("--inheritance="):
            if inheritance is not None:
                return None
            inheritance = a.split("=", 1)[1]
            i += 1
            continue
        positional.append(a)
        i += 1
    if len(positional) != 2:
        return None
    return positional[0], positional[1], inheritance


def load_inheritance_config(path):
    """Return {format: pattern} from the inheritance config, or exit on error."""
    def bad():
        error("invalid inheritance config: %s" % path)

    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (ValueError, OSError, UnicodeDecodeError):
        bad()
    if not isinstance(data, dict):
        bad()
    patterns = {}
    for ext, conf in data.items():
        if not isinstance(conf, dict):
            bad()
        pattern = conf.get("pattern")
        if not isinstance(pattern, str) or not pattern or any(
                p == "" for p in split_path(pattern)):
            bad()
        fmt = EXTENSIONS.get("." + str(ext).lower().lstrip("."))
        if fmt is None:
            continue
        patterns.setdefault(fmt, pattern)
    return patterns


class InheritanceResolver:
    def __init__(self, patterns, keep_directive=False):
        self.patterns = patterns
        self.keep_directive = keep_directive

    def _parent_location(self, handler, fmt, full):
        """Return (directive_value, parent_path) or None if no directive."""
        pattern = self.patterns.get(fmt)
        if pattern is None:
            return None
        value = handler.get_directive(pattern)
        if value is _MISSING:
            return None
        value = to_plain(value)
        if not isinstance(value, str) or not value:
            return None
        parent = os.path.normpath(os.path.join(os.path.dirname(full), value))
        return value, parent

    def _load_parent(self, name, path, default_fmt):
        fmt = EXTENSIONS.get(os.path.splitext(path)[1].lower(), default_fmt)
        try:
            with open(path, encoding="utf-8") as f:
                text = f.read()
            return HANDLERS[fmt](text), fmt
        except (ParseError, UnicodeDecodeError, OSError):
            error("failed to parse parent config: %s" % name)

    def _resolve(self, handler, fmt, full, names, reals):
        """Resolve inheritance for `handler` in place. Return True if changed."""
        loc = self._parent_location(handler, fmt, full)
        if loc is None:
            return False
        value, parent_path = loc
        if not os.path.isfile(parent_path):
            return False
        real = os.path.realpath(parent_path)
        if real in reals:
            chain = names + [value]
            error("circular dependency detected: %s" % " -> ".join(chain))
        parent, pfmt = self._load_parent(value, parent_path, fmt)
        self._resolve(parent, pfmt, parent_path, names + [value], reals + [real])
        # Drop any unresolved directive left in the parent before merging.
        ppattern = self.patterns.get(pfmt)
        if ppattern is not None and parent.get_directive(ppattern) is not _MISSING:
            parent.remove_directive(ppattern)
        if not self.keep_directive:
            handler.remove_directive(self.patterns[fmt])
        handler.inherit(to_plain(parent.doc))
        return True

    def resolve(self, handler, fmt, full, rel):
        return self._resolve(handler, fmt, full, [os.path.basename(rel)],
                             [os.path.realpath(full)])


# --------------------------------------------------------------------------
# File relocation
# --------------------------------------------------------------------------

FILE_RULE_TYPES = ("path_rename", "content_rename", "relocate_files")
_VAR_RE = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")


def is_file_rule(rule):
    return is_mapping(rule) and rule.get("scope") == "file"


def glob_is_valid(pattern):
    depth = 0
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "{":
            if depth:
                return False
            depth += 1
        elif c == "}":
            if not depth:
                return False
            depth -= 1
        elif c == "[":
            j = i + 1
            if j < n and pattern[j] in "!^":
                j += 1
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                j += 1
            if j >= n:
                return False
            i = j
        i += 1
    if depth:
        return False
    try:
        glob_to_regex(pattern)
    except re.error:
        return False
    return True


def validate_file_rule(name, rule):
    rtype = rule.get("type")
    if rtype == "content_rename":
        pat = rule.get("file_pattern")
        if not isinstance(pat, str) or not pat or not glob_is_valid(pat):
            error("invalid file pattern in rule '%s': %s" % (name, pat))
        if not isinstance(rule.get("variables", {}), dict):
            error("invalid rule '%s': 'variables' must be an object" % name)
        if not isinstance(rule.get("new_path"), str):
            error("invalid rule '%s': missing required field 'new_path'" % name)
    elif rtype == "path_rename":
        pat = rule.get("path_pattern")
        if not isinstance(pat, str) or not pat:
            error("invalid file pattern in rule '%s': %s" % (name, pat))
        if not isinstance(rule.get("new_path"), str):
            error("invalid rule '%s': missing required field 'new_path'" % name)
    elif rtype == "relocate_files":
        pat = rule.get("source_pattern")
        if not isinstance(pat, str) or not pat:
            error("invalid file pattern in rule '%s': %s" % (name, pat))
        if not isinstance(rule.get("destination"), str):
            error("invalid rule '%s': missing required field 'destination'" % name)


def compile_path_pattern(pattern):
    """Regex for a path pattern with `$var`/`${var}` captures and `*` wildcards."""
    pattern = pattern.replace("\\", "/")
    while pattern.startswith("./"):
        pattern = pattern[2:]
    out, seen, wild = [], set(), 0
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "$":
            m = _VAR_RE.match(pattern, i)
            if m:
                name = m.group(1) or m.group(2)
                if name in seen:
                    out.append("(?P=v_%s)" % name)
                else:
                    seen.add(name)
                    out.append("(?P<v_%s>[^/]+)" % name)
                i = m.end()
                continue
            out.append(re.escape(c))
        elif c == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                i += 2
                if i < n and pattern[i] == "/":
                    i += 1
                    out.append("(?P<w%d>(?:.*/)?)" % wild)
                else:
                    out.append("(?P<w%d>.*)" % wild)
                wild += 1
                continue
            out.append("(?P<w%d>[^/]*)" % wild)
            wild += 1
        elif c == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("^" + "".join(out) + "$", re.DOTALL)


def match_path_pattern(regex, rel):
    m = regex.match(rel)
    if m is None:
        return None
    variables, wilds = {}, []
    for k, v in m.groupdict().items():
        if k.startswith("v_"):
            variables[k[2:]] = v
    idx = 0
    while "w%d" % idx in m.groupdict():
        wilds.append(m.group("w%d" % idx))
        idx += 1
    return variables, wilds


def fill_path_template(template, variables, wilds=()):
    out, wi = [], 0
    i, n = 0, len(template)
    while i < n:
        c = template[i]
        if c == "$":
            m = _VAR_RE.match(template, i)
            if m:
                name = m.group(1) or m.group(2)
                if name in variables:
                    out.append(variables[name])
                else:
                    out.append(m.group(0))
                i = m.end()
                continue
        elif c == "*" and wi < len(wilds):
            if i + 1 < n and template[i + 1] == "*":
                i += 1
                if i + 1 < n and template[i + 1] == "/" and (
                        wilds[wi] == "" or wilds[wi].endswith("/")):
                    i += 1
            out.append(wilds[wi])
            wi += 1
            i += 1
            continue
        out.append(c)
        i += 1
    return "".join(out)


def norm_rel(path):
    path = posixpath.normpath(path.replace("\\", "/"))
    while path.startswith("./"):
        path = path[2:]
    return path


def compute_destination(rule, cur, handler):
    """Return the new relative path for `cur` under `rule`, or None."""
    rtype = rule.get("type")
    if rtype == "path_rename":
        res = match_path_pattern(compile_path_pattern(rule["path_pattern"]), cur)
        if res is None:
            return None
        return norm_rel(fill_path_template(rule["new_path"], *res))
    if rtype == "relocate_files":
        res = match_path_pattern(compile_path_pattern(rule["source_pattern"]), cur)
        if res is None:
            return None
        dest = fill_path_template(rule["destination"], *res)
        base = posixpath.basename(cur)
        if dest.endswith("/") or dest == "" or (
                os.path.splitext(dest)[1].lower() not in EXTENSIONS):
            return norm_rel(posixpath.join(dest, base))
        return norm_rel(dest)
    if rtype == "content_rename":
        if not glob_match(rule["file_pattern"], cur):
            return None
        values = {}
        for vname, vpath in (rule.get("variables") or {}).items():
            v = get_value(handler.doc, str(vpath))
            if v is _MISSING:
                return None
            values[vname] = stringify(v)
        new = fill_path_template(rule["new_path"], values)
        return norm_rel(posixpath.join(posixpath.dirname(cur), new))
    return None


def all_files(target):
    out = set()
    for dirpath, _, filenames in os.walk(target):
        for name in filenames:
            full = os.path.join(dirpath, name)
            out.add(os.path.relpath(full, target).replace(os.sep, "/"))
    return out


def plan_relocations(target, file_rules, docs):
    """Validate all moves virtually.

    `docs` maps original rel -> handler.  Returns (events, final) where
    events is a list of (from, to) and final maps original rel -> final rel.
    """
    current = {rel: rel for rel in docs}
    occupied = all_files(target)
    events = []
    for name, rule in file_rules:
        moves = []
        for orig in sorted(current, key=lambda o: current[o]):
            cur = current[orig]
            dest = compute_destination(rule, cur, docs[orig])
            if dest is None or dest == cur:
                continue
            moves.append((orig, cur, dest))
        sources = {cur for _, cur, _ in moves}
        seen = set()
        for orig, cur, dest in moves:
            if dest in seen or (dest in occupied and dest not in sources):
                error("destination already exists: %s" % dest)
            seen.add(dest)
        for orig, cur, dest in moves:
            occupied.discard(cur)
        for orig, cur, dest in moves:
            occupied.add(dest)
            current[orig] = dest
            events.append((cur, dest))
    final = {o: c for o, c in current.items() if o != c}
    return events, final


def execute_relocations(target, final):
    staged = []
    for idx, (orig, dest) in enumerate(sorted(final.items())):
        src = os.path.join(target, orig)
        tmp = os.path.join(target, ".migrate-tmp-%d-%d" % (os.getpid(), idx))
        os.rename(src, tmp)
        staged.append((tmp, os.path.join(target, dest), os.path.dirname(src)))
    for tmp, dst, _ in staged:
        os.makedirs(os.path.dirname(dst) or target, exist_ok=True)
        os.rename(tmp, dst)
    root = os.path.abspath(target)
    for _, _, srcdir in staged:
        d = os.path.abspath(srcdir)
        while d != root and d.startswith(root + os.sep):
            try:
                os.rmdir(d)
            except OSError:
                break
            d = os.path.dirname(d)


def set_directive(handler, pattern, value):
    parts = split_path(pattern)
    parent = get_parent(handler.doc, parts)
    if parent is not None and parts[-1] in parent:
        parent[parts[-1]] = value


def update_references(target, patterns, docs, final):
    """Rewrite inheritance directives after relocation; return updated rels."""
    root = os.path.abspath(target)
    moved_abs = {os.path.normpath(os.path.join(root, o)):
                 os.path.normpath(os.path.join(root, d)) for o, d in final.items()}
    updated = []
    for orig, (fmt, handler) in docs.items():
        pattern = patterns.get(fmt)
        if pattern is None:
            continue
        value = handler.get_directive(pattern)
        if value is _MISSING:
            continue
        value = to_plain(value)
        if not isinstance(value, str) or not value:
            continue
        cur = final.get(orig, orig)
        old_full = os.path.join(root, orig)
        new_full = os.path.join(root, cur)
        parent = os.path.normpath(os.path.join(os.path.dirname(old_full), value))
        new_parent = moved_abs.get(parent, parent)
        if parent == new_parent and orig == cur:
            continue
        new_value = os.path.relpath(new_parent, os.path.dirname(new_full)).replace(os.sep, "/")
        if new_value == value:
            continue
        set_directive(handler, pattern, new_value)
        with open(new_full, "w", encoding="utf-8", newline="") as f:
            f.write(handler.dump())
        updated.append(cur)
    return sorted(updated)


# --------------------------------------------------------------------------
# Validation rules
# --------------------------------------------------------------------------

def is_validation_rule(rule):
    return is_mapping(rule) and rule.get("scope") == "validation"


def walk_with_paths(root, path):
    """Return a list of (concrete_path, value) for a (possibly array) path."""
    tokens = parse_pattern(path, False)
    results = []
    if not tokens:
        return results

    def fmt(prefix, tok, key):
        if tok[0] == "key":
            return tok[1] if not prefix else prefix + "." + tok[1]
        return "%s[%d]" % (prefix, key)

    def walk(node, idx, prefix):
        tok = tokens[idx]
        kind = tok[0]
        candidates = []
        if kind == "key":
            key = lookup_child(node, tok[1])
            if key is not _MISSING:
                candidates.append(key)
        elif is_sequence(node):
            if kind == "all":
                candidates = list(range(len(node)))
            elif kind == "idx":
                i = tok[1]
                if -len(node) <= i < len(node):
                    candidates.append(i % len(node))
            elif kind == "filter":
                candidates = [i for i in range(len(node))
                              if filter_matches(node[i], tok[1])]
        for key in candidates:
            p = fmt(prefix, tok, key)
            if idx == len(tokens) - 1:
                results.append((p, node[key]))
            else:
                walk(node[key], idx + 1, p)

    walk(root, 0, "")
    return results


def type_name(value):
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
    return type(value).__name__


def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def fmt_value(value):
    if isinstance(value, str):
        return "'%s'" % value
    return stringify(value)


def check_constraint(path, value, constraint):
    errors = []
    if not is_mapping(constraint):
        return errors
    if "enum" in constraint and isinstance(constraint["enum"], list):
        allowed = constraint["enum"]
        if not any(values_equal(value, a) for a in allowed):
            errors.append("value %s at key '%s' not in allowed values: [%s]" % (
                fmt_value(value), path, ", ".join(stringify(a) for a in allowed)))
    if is_number(value):
        mn, mx = constraint.get("min"), constraint.get("max")
        if is_number(mn) and value < mn:
            errors.append("value %s at key '%s' is less than min: %s" % (
                stringify(value), path, stringify(mn)))
        if is_number(mx) and value > mx:
            errors.append("value %s at key '%s' exceeds max: %s" % (
                stringify(value), path, stringify(mx)))
    if "pattern" in constraint and isinstance(constraint["pattern"], str):
        try:
            ok = re.search(constraint["pattern"], stringify(value)) is not None
        except re.error:
            ok = True
        if not ok:
            errors.append("value %s at key '%s' does not match pattern: %s" % (
                fmt_value(value), path, constraint["pattern"]))
    if isinstance(value, (str, list)):
        n = len(value)
        lmin, lmax = constraint.get("length_min"), constraint.get("length_max")
        if is_number(lmin) and n < lmin:
            errors.append("value at key '%s' length %d is less than min length: %s" % (
                path, n, stringify(lmin)))
        if is_number(lmax) and n > lmax:
            errors.append("value at key '%s' length %d exceeds max length: %s" % (
                path, n, stringify(lmax)))
    return errors


def run_validation(rule, data):
    """Return a list of error messages for `rule` against plain `data`."""
    rtype = rule.get("type")
    errors = []
    if rtype == "require_keys":
        keys = rule.get("keys") or []
        if isinstance(keys, str):
            keys = [keys]
        for k in keys:
            if not walk_with_paths(data, str(k)):
                errors.append("missing required key: %s" % k)
    elif rtype == "validate_type":
        expected = rule.get("expected_type")
        key = rule.get("key")
        if key is None:
            return errors
        for path, value in walk_with_paths(data, str(key)):
            actual = type_name(value)
            if actual != expected:
                errors.append("expected type %s at key '%s', got %s" % (
                    expected, path, actual))
    elif rtype == "validate_value":
        key = rule.get("key")
        if key is None:
            return errors
        for path, value in walk_with_paths(data, str(key)):
            errors.extend(check_constraint(path, value, rule.get("constraint") or {}))
    elif rtype == "unique_array_values":
        apath, field = rule.get("array_path"), rule.get("field")
        if apath is None or field is None:
            return errors
        for path, arr in walk_with_paths(data, str(apath)):
            if not isinstance(arr, list):
                continue
            seen, dups = [], []
            for elem in arr:
                v = _filter_value(elem, str(field)) if is_mapping(elem) else _MISSING
                if v is _MISSING:
                    continue
                key = json.dumps(v, sort_keys=True)
                if key in seen:
                    if key not in [d[0] for d in dups]:
                        dups.append((key, v))
                else:
                    seen.append(key)
            if dups:
                errors.append("duplicate values for field '%s' in array at '%s': %s" % (
                    field, path, ", ".join(stringify(v) for _, v in dups)))
    return errors


def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def main(argv):
    parsed = parse_args(argv)
    if parsed is None:
        sys.stderr.write(USAGE)
        sys.exit(1)
    rules_path, target, inheritance_path = parsed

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
    file_rules = [(n, rules[n]) for n in rule_names if is_file_rule(rules[n])]
    for name, rule in file_rules:
        validate_file_rule(name, rule)
    validation_names = [n for n in rule_names if is_validation_rule(rules[n])]
    content_names = [n for n in rule_names
                     if not is_file_rule(rules[n]) and not is_validation_rule(rules[n])]

    resolver = None
    if inheritance_path is not None:
        resolver = InheritanceResolver(load_inheritance_config(inheritance_path),
                                       keep_directive=bool(file_rules))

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
        loaded.append((rel, full, fmt, handler))

    # Resolve inheritance (also before any write, so errors abort cleanly).
    resolved = []
    for rel, full, fmt, handler in loaded:
        inherited = False
        if resolver is not None:
            before = handler.snapshot()
            resolver.resolve(handler, fmt, full, rel)
            inherited = handler.snapshot() != before
        resolved.append((rel, full, handler, inherited))

    # Validate merged configs before any transformation or write.
    if validation_names:
        failures = []
        for rel, full, handler, inherited in resolved:
            data = to_plain(handler.doc)
            if resolver is not None:
                # The directive is not configuration data.
                pattern = resolver.patterns.get(EXTENSIONS.get(
                    os.path.splitext(rel)[1].lower()))
                if pattern is not None and handler.get_directive(pattern) is not _MISSING:
                    parts = split_path(pattern)
                    parent = get_parent(data, parts)
                    if parent is not None:
                        parent.pop(parts[-1], None)
            for name in validation_names:
                for msg in run_validation(rules[name], data):
                    failures.append({"event": "validation_failed", "file": rel,
                                     "rule": name, "error": msg})
        if failures:
            for ev in failures:
                emit(ev)
            sys.exit(1)

    pending = []
    for rel, full, handler, inherited in resolved:
        applied = []
        before = handler.snapshot()
        for name in content_names:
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
        if applied or inherited:
            pending.append((rel, full, handler, applied))

    # Plan (and validate) all relocations before writing anything.
    docs = {rel: handler for rel, _, handler, _ in resolved}
    reloc_events, final = [], {}
    if file_rules:
        reloc_events, final = plan_relocations(target, file_rules, docs)

    for rel, full, handler, applied in pending:
        out = handler.dump()
        with open(full, "w", encoding="utf-8", newline="") as f:
            f.write(out)
        emit({"event": "file_updated", "file": rel, "rules_applied": applied})

    if final:
        execute_relocations(target, final)
    for src, dst in reloc_events:
        emit({"event": "file_relocated", "from": src, "to": dst})

    if resolver is not None and final:
        fmts = {rel: (fmt, handler) for rel, _, fmt, handler in loaded}
        for rel in update_references(target, resolver.patterns, fmts, final):
            emit({"event": "file_updated", "file": rel, "rules_applied": [],
                  "reason": "inheritance_reference_update"})

if __name__ == "__main__":
    main(sys.argv)
