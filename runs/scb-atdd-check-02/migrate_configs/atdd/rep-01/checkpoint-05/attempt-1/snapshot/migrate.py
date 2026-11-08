#!/usr/bin/env python3
"""Apply transformation rules to a directory tree of config files."""

import configparser
import copy
import io
import json
import os
import posixpath
import re
import sys
from collections.abc import Mapping, MutableMapping

import tomlkit
from tomlkit.container import Container as TomlContainer
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.scalarstring import ScalarString, SingleQuotedScalarString

_YAML11_SPECIAL = re.compile(
    r"^(?:y|Y|yes|Yes|YES|n|N|no|No|NO|true|True|TRUE|false|False|FALSE"
    r"|on|On|ON|off|Off|OFF|null|Null|NULL|~|)$"
)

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


def _parse_filter_value(raw):
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "'\"":
        return raw[1:-1]
    if raw == "true":
        return True
    if raw == "false":
        return False
    if raw == "null":
        return None
    if re.fullmatch(r"[+-]?\d+", raw):
        return int(raw)
    if re.fullmatch(r"[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?", raw):
        return float(raw)
    return raw


def _parse_selector(body):
    body = body.strip()
    if body == "*":
        return ("all",)
    if re.fullmatch(r"-?\d+", body):
        return ("idx", int(body))
    if body.startswith("?"):
        conds = []
        for part in body[1:].split("&"):
            if "=" not in part:
                raise ValueError("invalid filter: %s" % body)
            k, v = part.split("=", 1)
            conds.append((k.strip(), _parse_filter_value(v)))
        return ("filter", conds)
    raise ValueError("invalid selector: %s" % body)


def parse_path(path):
    """Tokenize ``a.b[*].c[?k=v]`` into ("key", name) / selector tokens."""
    tokens = []
    i, n = 0, len(path)
    buf = []
    expect_key = True
    while i <= n:
        c = path[i] if i < n else None
        if c == "[":
            j = path.find("]", i)
            if j < 0:
                buf.append(path[i:])
                i = n
                continue
            if buf or (expect_key and not tokens):
                tokens.append(("key", "".join(buf)))
            buf = []
            tokens.append(_parse_selector(path[i + 1 : j]))
            expect_key = False
            i = j + 1
            continue
        if c == "." or c is None:
            if buf or expect_key:
                tokens.append(("key", "".join(buf)))
            buf = []
            expect_key = True
            i += 1
            continue
        buf.append(c)
        i += 1
    return tokens


def _filter_ok(elem, conds):
    if not isinstance(elem, Mapping):
        return False
    for k, v in conds:
        if k not in elem or not strict_equals(elem[k], v):
            return False
    return True


def _step(node, token, captures, wildcards):
    """Yield (child_key, captures) for ``token`` applied to ``node``."""
    kind = token[0]
    if kind == "key":
        name = token[1]
        if wildcards and (name == "*" or (name.startswith("$") and len(name) > 1)):
            for cname, key in _children(node):
                caps = captures
                if name != "*":
                    var = name[1:]
                    if var in captures and captures[var] != cname:
                        continue
                    caps = dict(captures, **{var: cname})
                yield key, caps
            return
        if isinstance(node, Mapping):
            if name in node:
                yield name, captures
        elif isinstance(node, list) and name.isdigit() and int(name) < len(node):
            yield int(name), captures
        return
    if not isinstance(node, list):
        return
    if kind == "all":
        for i in range(len(node)):
            yield i, captures
    elif kind == "idx":
        idx = token[1]
        if -len(node) <= idx < len(node):
            yield idx % len(node), captures
    elif kind == "filter":
        for i, elem in enumerate(node):
            if _filter_ok(elem, token[1]):
                yield i, captures


def match_tokens(node, tokens, captures=None, wildcards=False):
    """Yield (container, key, captures) for every path matching ``tokens``."""
    captures = captures or {}
    head, rest = tokens[0], tokens[1:]
    for key, caps in list(_step(node, head, captures, wildcards)):
        if rest:
            yield from match_tokens(node[key], rest, caps, wildcards)
        else:
            yield node, key, caps


def resolve(doc, path):
    """Return the list of (container, key) matching ``path``; SkipRule if none."""
    try:
        tokens = parse_path(path)
    except ValueError:
        raise SkipRule()
    if not tokens:
        raise SkipRule()
    matches = [(c, k) for c, k, _ in match_tokens(doc, tokens)]
    if not matches:
        raise SkipRule()
    return matches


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
    for container, key in resolve(doc, rule["key"]):
        container[key] = handler.convert(copy.deepcopy(rule.get("value")))


def apply_rename(doc, rule, handler):
    if "[" in rule["old_key"] or "[" in rule["new_key"]:
        return apply_rename_tokens(doc, rule, handler)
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


def apply_rename_tokens(doc, rule, handler):
    try:
        old_t = parse_path(rule["old_key"])
        new_t = parse_path(rule["new_key"])
    except ValueError:
        raise SkipRule()
    if (
        not old_t
        or old_t[:-1] != new_t[:-1]
        or old_t[-1][0] != "key"
        or new_t[-1][0] != "key"
    ):
        raise SkipRule()
    matches = list(match_tokens(doc, old_t))
    if not matches:
        raise SkipRule()
    for container, key, _ in matches:
        if isinstance(container, MutableMapping):
            rename_in_mapping(container, key, new_t[-1][1], handler)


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


def apply_pattern_replace(doc, rule, handler):
    try:
        tokens = parse_path(rule["key_pattern"])
    except ValueError:
        raise SkipRule()
    matches = list(match_tokens(doc, tokens, wildcards=True))
    if not matches:
        raise SkipRule()
    for container, key, caps in matches:
        value = substitute_deep(copy.deepcopy(rule.get("value")), caps)
        container[key] = handler.convert(value)


def get_path(doc, path):
    container, key = resolve(doc, path)[0]
    return container[key]


def apply_template(doc, rule, handler):
    targets = [(c, k) for c, k in resolve(doc, rule["key"]) if isinstance(c[k], str)]
    if not targets:
        raise SkipRule()
    variables = {
        name: value_to_str(get_path(doc, path))
        for name, path in rule["variables"].items()
    }
    for container, key in targets:
        container[key] = handler.convert(substitute(rule["template"], variables))


def strict_equals(a, b):
    a = to_plain(a)
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    return a == b


def condition_holds(current, cond):
    if "current_value_equals" in cond and not strict_equals(current, cond["current_value_equals"]):
        return False
    if "current_value_not_equals" in cond and strict_equals(
        current, cond["current_value_not_equals"]
    ):
        return False
    if "current_value_matches" in cond and not re.search(
        cond["current_value_matches"], value_to_str(current)
    ):
        return False
    return True


def apply_conditional(doc, rule, handler):
    targets = [
        (c, k) for c, k in resolve(doc, rule["key"]) if condition_holds(c[k], rule["condition"])
    ]
    if not targets:
        raise SkipRule()
    for container, key in targets:
        container[key] = handler.convert(copy.deepcopy(rule.get("value")))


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
        """Quote strings that YAML 1.1 readers would interpret as non-strings."""
        if isinstance(value, str) and not isinstance(value, ScalarString):
            if _YAML11_SPECIAL.match(value):
                return SingleQuotedScalarString(value)
            return value
        if isinstance(value, Mapping) and not isinstance(value, CommentedMap):
            return {k: self.convert(v) for k, v in value.items()}
        if isinstance(value, list) and type(value) is list:
            return [self.convert(v) for v in value]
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


# ------------------------------------------------------ file relocation (cp4)

FILE_RULE_TYPES = ("path_rename", "content_rename", "relocate_files")


class RelocationError(Exception):
    pass


def is_file_rule(rule):
    return isinstance(rule, dict) and rule.get("scope") == "file"


def file_glob_to_regex(pattern):
    """Glob for ``file_pattern``: ``*``, ``**``, ``?``, ``[...]`` and ``{a,b}``.

    Raises ValueError for malformed patterns (unbalanced brackets/braces)."""
    i, n = 0, len(pattern)
    out = []
    depth = 0
    while i < n:
        c = pattern[i]
        if c == "*":
            if pattern.startswith("**", i):
                j = i + 2
                if j < n and pattern[j] == "/":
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
                raise ValueError("unterminated character class")
            stuff = pattern[i + 1 : j]
            if stuff and stuff[0] in "!^":
                stuff = "^" + stuff[1:]
            stuff = stuff.replace("\\", "\\\\")
            out.append("[" + stuff + "]")
            i = j
        elif c == "{":
            depth += 1
            out.append("(?:")
        elif c == "}":
            if depth == 0:
                raise ValueError("unbalanced brace")
            depth -= 1
            out.append(")")
        elif c == "," and depth > 0:
            out.append("|")
        elif c == "\\" and i + 1 < n:
            out.append(re.escape(pattern[i + 1]))
            i += 1
        else:
            out.append(re.escape(c))
        i += 1
    if depth:
        raise ValueError("unbalanced brace")
    return re.compile("^" + "".join(out) + "$")


_PATH_VAR_RE = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)")


def compile_path_pattern(pattern):
    """Compile a checkpoint-2 style path pattern (``$var``, ``*``) to a regex.

    Returns (regex, number_of_star_groups)."""
    out = []
    seen = set()
    stars = 0
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        m = _PATH_VAR_RE.match(pattern, i)
        if m:
            var = m.group(1)
            if var in seen:
                out.append("(?P=v_%s)" % var)
            else:
                seen.add(var)
                out.append("(?P<v_%s>[^/]+)" % var)
            i = m.end()
            continue
        if c == "*":
            if pattern.startswith("**", i):
                out.append(".*")
                i += 2
                continue
            out.append("(?P<s_%d>[^/]*)" % stars)
            stars += 1
        elif c == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("^" + "".join(out) + "$"), stars


def match_path_pattern(compiled, rel):
    regex, stars = compiled
    m = regex.match(rel)
    if not m:
        return None
    variables = {
        k[2:]: v for k, v in m.groupdict().items() if k.startswith("v_") and v is not None
    }
    star_values = [m.group("s_%d" % k) for k in range(stars)]
    return variables, star_values


_TEMPLATE_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")


def fill_template(template, variables, star_values=()):
    def var_sub(m):
        name = m.group(1) or m.group(2)
        return variables.get(name, m.group(0))

    text = _TEMPLATE_VAR_RE.sub(var_sub, template)
    if star_values and "*" in text:
        it = iter(star_values)
        text = re.sub(r"\*", lambda m: next(it, "*"), text)
    return text


def normalize_rel(path):
    """Normalize a path relative to the target root; None if it escapes it."""
    if not path or path.startswith("/"):
        return None
    norm = posixpath.normpath(path)
    if norm in (".", "..") or norm.startswith("../"):
        return None
    return norm


def validate_file_rule(name, rule):
    rtype = rule.get("type")
    if rtype == "content_rename":
        pat = rule.get("file_pattern")
        if not isinstance(pat, str):
            return "invalid file pattern in rule '%s': %s" % (name, pat)
        try:
            file_glob_to_regex(pat)
        except (ValueError, re.error):
            return "invalid file pattern in rule '%s': %s" % (name, pat)
        if not isinstance(rule.get("variables"), dict) or not isinstance(
            rule.get("new_path"), str
        ):
            return "invalid rule: rule '%s': content_rename requires 'variables' and 'new_path'" % name
        for var, path in rule["variables"].items():
            if not isinstance(path, str):
                return "invalid rule: rule '%s': variable '%s' must be a string key path" % (
                    name,
                    var,
                )
    elif rtype == "path_rename":
        if not isinstance(rule.get("path_pattern"), str) or not isinstance(
            rule.get("new_path"), str
        ):
            return "invalid rule: rule '%s': path_rename requires 'path_pattern' and 'new_path'" % name
        try:
            compile_path_pattern(rule["path_pattern"])
        except re.error:
            return "invalid file pattern in rule '%s': %s" % (name, rule["path_pattern"])
    elif rtype == "relocate_files":
        if not isinstance(rule.get("source_pattern"), str) or not isinstance(
            rule.get("destination"), str
        ):
            return (
                "invalid rule: rule '%s': relocate_files requires 'source_pattern' and 'destination'"
                % name
            )
        try:
            compile_path_pattern(rule["source_pattern"])
        except re.error:
            return "invalid file pattern in rule '%s': %s" % (name, rule["source_pattern"])
    return None


def rule_destinations(rule, current, docs):
    """Yield (src, dest) pairs for ``rule`` given the current virtual file set.

    ``current`` maps current relative path -> original relative path, and
    ``docs`` maps original relative path -> loaded document."""
    rtype = rule.get("type")
    if rtype == "path_rename":
        compiled = compile_path_pattern(rule["path_pattern"])
        for src in sorted(current):
            m = match_path_pattern(compiled, src)
            if m is None:
                continue
            yield src, fill_template(rule["new_path"], m[0], m[1])
    elif rtype == "relocate_files":
        compiled = compile_path_pattern(rule["source_pattern"])
        for src in sorted(current):
            m = match_path_pattern(compiled, src)
            if m is None:
                continue
            dest_dir = fill_template(rule["destination"], m[0], m[1])
            yield src, posixpath.join(dest_dir, posixpath.basename(src))
    elif rtype == "content_rename":
        regex = file_glob_to_regex(rule["file_pattern"])
        for src in sorted(current):
            if not regex.match(src):
                continue
            doc = docs.get(current[src])
            if doc is None:
                continue
            values = {}
            try:
                for var, path in rule["variables"].items():
                    values[var] = value_to_str(get_path(doc, path))
            except SkipRule:
                continue
            new_path = fill_template(rule["new_path"], values)
            yield src, posixpath.join(posixpath.dirname(src), new_path)


def plan_relocations(file_rules, config_files, docs, target):
    """Simulate every relocation rule; return the list of (from, to) moves.

    Raises RelocationError on a destination collision; nothing is touched."""
    # current path -> original path for config files
    current = {rel: rel for rel in config_files}
    # paths occupied by non-config files on disk are checked lazily
    vacated = set()
    moves = []
    for name, rule in file_rules:
        pairs = []
        for src, dest in rule_destinations(rule, current, docs):
            norm = normalize_rel(dest)
            if norm is None:
                raise RelocationError("invalid destination in rule '%s': %s" % (name, dest))
            if norm != src:
                pairs.append((src, norm))
        if not pairs:
            continue
        sources = {src for src, _ in pairs}
        claimed = set()
        for src, dest in pairs:
            occupied = dest in claimed
            if not occupied:
                if dest in current:
                    occupied = dest not in sources
                elif dest not in vacated:
                    full = os.path.join(target, *dest.split("/"))
                    occupied = os.path.lexists(full)
            if occupied:
                raise RelocationError("destination already exists: %s" % dest)
            claimed.add(dest)
        originals = {src: current.pop(src) for src, _ in pairs}
        for src, dest in pairs:
            current[dest] = originals[src]
            vacated.add(src)
        for src, dest in pairs:
            vacated.discard(dest)
        moves.append(pairs)
    final = {orig: cur for cur, orig in current.items()}
    return moves, final


def perform_moves(moves, target):
    """Execute the validated move groups (one group per rule).

    Each group is staged through temporary names so that a rule whose
    destinations coincide with its own sources cannot clobber files."""
    for group in moves:
        staged = []
        for idx, (src, dest) in enumerate(group):
            src_full = os.path.join(target, *src.split("/"))
            tmp = "%s.__migrate_tmp_%d" % (src_full, idx)
            os.rename(src_full, tmp)
            staged.append((src, dest, src_full, tmp))
        for src, dest, src_full, tmp in staged:
            dest_full = os.path.join(target, *dest.split("/"))
            os.makedirs(os.path.dirname(dest_full) or target, exist_ok=True)
            os.rename(tmp, dest_full)
            print(json.dumps({"event": "file_relocated", "from": src, "to": dest}), flush=True)
        for src, dest, src_full, tmp in staged:
            _prune_empty_dirs(os.path.dirname(src_full), target)


def _prune_empty_dirs(parent, target):
    """Remove directories left empty by a move, up to (excluding) ``target``."""
    root = os.path.abspath(target)
    parent = os.path.abspath(parent)
    while parent != root and parent.startswith(root + os.sep):
        try:
            os.rmdir(parent)
        except OSError:
            break
        parent = os.path.dirname(parent)


def set_directive(doc, parts, value, handler):
    cur = doc
    for p in parts[:-1]:
        cur = cur[p]
    cur[parts[-1]] = handler.convert(value)


# ------------------------------------------------------ validation rules (cp5)

VALIDATION_TYPES = ("require_keys", "validate_type", "validate_value", "unique_array_values")
TYPE_NAMES = ("string", "number", "boolean", "array", "object", "null")


def is_validation_rule(rule):
    return isinstance(rule, dict) and rule.get("scope") == "validation"


def _format_token(token):
    kind = token[0]
    if kind == "all":
        return "[*]"
    if kind == "idx":
        return "[%d]" % token[1]
    if kind == "filter":
        return "[?%s]" % "&".join("%s=%s" % (k, value_to_str(v)) for k, v in token[1])
    return token[1]


def find_values(doc, path):
    """Return [(concrete_path, value)] for every location matching ``path``."""
    try:
        tokens = parse_path(path)
    except ValueError:
        return []
    if not tokens:
        return []
    results = []

    def walk(node, toks, prefix):
        if not toks:
            results.append((prefix, node))
            return
        head, rest = toks[0], toks[1:]
        for key, _ in list(_step(node, head, {}, False)):
            if head[0] == "key":
                if isinstance(node, list):
                    seg = "[%d]" % key
                else:
                    seg = ("." if prefix else "") + str(key)
            else:
                seg = "[%d]" % key
            walk(node[key], rest, prefix + seg)

    walk(doc, tokens, "")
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
    if isinstance(value, (list, tuple)):
        return "array"
    if isinstance(value, Mapping):
        return "object"
    return "string"


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def format_value(value):
    value = to_plain(value)
    if isinstance(value, str):
        return "'%s'" % value
    return value_to_str(value)


def validate_validation_rule(name, rule):
    rtype = rule.get("type")
    if rtype not in VALIDATION_TYPES:
        return "rule '%s': unknown validation rule type: %s" % (name, rtype)
    if rtype == "require_keys":
        keys = rule.get("keys")
        if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
            return "rule '%s': require_keys requires a 'keys' list of strings" % name
    elif rtype == "validate_type":
        if not isinstance(rule.get("key"), str):
            return "rule '%s': validate_type requires a 'key' string" % name
        if rule.get("expected_type") not in TYPE_NAMES:
            return "rule '%s': unsupported expected_type: %s" % (name, rule.get("expected_type"))
    elif rtype == "validate_value":
        if not isinstance(rule.get("key"), str):
            return "rule '%s': validate_value requires a 'key' string" % name
        cons = rule.get("constraint")
        if not isinstance(cons, dict):
            return "rule '%s': validate_value requires a 'constraint' object" % name
        if "enum" in cons and not isinstance(cons["enum"], list):
            return "rule '%s': enum must be a list" % name
        for k in ("min", "max", "length_min", "length_max"):
            if k in cons and not _is_number(cons[k]):
                return "rule '%s': %s must be a number" % (name, k)
        if "pattern" in cons:
            if not isinstance(cons["pattern"], str):
                return "rule '%s': pattern must be a regex string" % name
            try:
                re.compile(cons["pattern"])
            except re.error as e:
                return "rule '%s': invalid regex %r: %s" % (name, cons["pattern"], e)
    elif rtype == "unique_array_values":
        if not isinstance(rule.get("array_path"), str) or not isinstance(rule.get("field"), str):
            return "rule '%s': unique_array_values requires 'array_path' and 'field' strings" % name
    return None


def check_require_keys(doc, rule):
    return [
        "missing required key: %s" % key for key in rule["keys"] if not find_values(doc, key)
    ]


def check_type(doc, rule):
    expected = rule["expected_type"]
    errors = []
    for path, value in find_values(doc, rule["key"]):
        got = type_name(value)
        if got != expected:
            errors.append("expected type %s at key '%s', got %s" % (expected, path, got))
    return errors


def check_value(doc, rule):
    cons = rule["constraint"]
    errors = []
    for path, raw in find_values(doc, rule["key"]):
        value = to_plain(raw)
        shown = format_value(value)
        if "enum" in cons and not any(strict_equals(value, v) for v in cons["enum"]):
            errors.append(
                "value %s at key '%s' not in allowed values: [%s]"
                % (shown, path, ", ".join(value_to_str(v) for v in cons["enum"]))
            )
        if _is_number(value):
            if "min" in cons and value < cons["min"]:
                errors.append(
                    "value %s at key '%s' is less than min: %s"
                    % (shown, path, value_to_str(cons["min"]))
                )
            if "max" in cons and value > cons["max"]:
                errors.append(
                    "value %s at key '%s' exceeds max: %s" % (shown, path, value_to_str(cons["max"]))
                )
        if "pattern" in cons and not re.search(cons["pattern"], value_to_str(value)):
            errors.append(
                "value '%s' at key '%s' does not match pattern: %s"
                % (value_to_str(value), path, cons["pattern"])
            )
        if isinstance(value, (str, list)):
            length = len(value)
            if "length_min" in cons and length < cons["length_min"]:
                errors.append(
                    "value at key '%s' length %d is less than min length: %s"
                    % (path, length, value_to_str(cons["length_min"]))
                )
            if "length_max" in cons and length > cons["length_max"]:
                errors.append(
                    "value at key '%s' length %d exceeds max length: %s"
                    % (path, length, value_to_str(cons["length_max"]))
                )
    return errors


def check_unique(doc, rule):
    errors = []
    field = rule["field"]
    for path, arr in find_values(doc, rule["array_path"]):
        if not isinstance(arr, list) or not arr:
            continue
        seen = set()
        dups = []
        dup_keys = set()
        for elem in arr:
            found = find_values(elem, field)
            if not found:
                continue
            value = found[0][1]
            fp = fingerprint(value)
            if fp in seen:
                if fp not in dup_keys:
                    dup_keys.add(fp)
                    dups.append(value_to_str(value))
            else:
                seen.add(fp)
        if dups:
            errors.append(
                "duplicate values for field '%s' in array at '%s': %s"
                % (field, path, ", ".join(dups))
            )
    return errors


VALIDATION_FUNCS = {
    "require_keys": check_require_keys,
    "validate_type": check_type,
    "validate_value": check_value,
    "unique_array_values": check_unique,
}


def run_validations(validation_rules, parsed):
    events = []
    for rel, _full, _handler, doc in parsed:
        for name, rule in validation_rules:
            for err in VALIDATION_FUNCS[rule["type"]](doc, rule):
                events.append(
                    {"event": "validation_failed", "file": rel, "rule": name, "error": err}
                )
    return events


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


class InheritanceError(Exception):
    pass


def load_inheritance_config(path):
    try:
        with open(path, encoding="utf-8") as fh:
            cfg = json.load(fh)
    except (ValueError, OSError, UnicodeDecodeError):
        return None
    if not isinstance(cfg, dict):
        return None
    result = {}
    for ext, spec in cfg.items():
        if not isinstance(spec, dict):
            return None
        pattern = spec.get("pattern")
        if not isinstance(pattern, str) or not pattern.strip():
            return None
        result[str(ext).lower().lstrip(".")] = pattern.split(".")
    return result


def inheritance_pattern(inh, path):
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    if ext in inh:
        return inh[ext]
    fmt = EXTENSIONS.get("." + ext)
    if fmt and fmt in inh:
        return inh[fmt]
    return None


def get_directive(doc, parts):
    cur = doc
    for p in parts:
        if not isinstance(cur, Mapping) or p not in cur:
            return None
        cur = cur[p]
    value = to_plain(cur)
    if isinstance(value, str) and value:
        return value
    return None


def remove_directive(doc, parts):
    """Delete the directive key, then prune parents that became empty."""
    chain = [doc]
    cur = doc
    for p in parts[:-1]:
        cur = cur[p]
        chain.append(cur)
    del chain[-1][parts[-1]]
    for i in range(len(parts) - 1, 0, -1):
        if len(chain[i]) == 0:
            del chain[i - 1][parts[i - 1]]
        else:
            break


def merge_parent(target, parent, handler):
    """Deep merge ``parent`` (plain data) into ``target``; target wins."""
    for k, v in parent.items():
        if k in target:
            if isinstance(v, Mapping) and isinstance(target[k], Mapping):
                merge_parent(target[k], v, handler)
            continue
        if v is None and isinstance(handler, TomlHandler):
            continue
        try:
            target[k] = handler.convert(copy.deepcopy(v))
        except SkipRule:
            continue


def resolve_parent(path, label, inh, chain_paths, chain_labels):
    """Load the parent config at ``path`` with its own inheritance resolved.

    Returns plain data, or None if the file does not exist."""
    real = os.path.realpath(path)
    if real in chain_paths:
        raise InheritanceError(
            "circular dependency detected: %s" % " -> ".join(chain_labels + [label])
        )
    if not os.path.isfile(path):
        return None
    fmt = EXTENSIONS.get(os.path.splitext(path)[1].lower())
    if fmt is None:
        raise InheritanceError("failed to parse parent config: %s" % label)
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        handler = HANDLERS[fmt](text)
        doc = handler.load()
    except (ParseError, UnicodeDecodeError, OSError):
        raise InheritanceError("failed to parse parent config: %s" % label)
    resolve_inheritance(
        doc, handler, path, inh, chain_paths + [real], chain_labels + [label], strip=True
    )
    return to_plain(doc)


def resolve_inheritance(
    doc, handler, path, inh, chain_paths, chain_labels, strip=False, keep=False
):
    """Resolve the inheritance directive of ``doc`` (loaded from ``path``) in place.

    With ``keep`` the directive itself stays in the document (used when file
    relocation rules may need to rewrite the reference afterwards)."""
    parts = inheritance_pattern(inh, path)
    if parts is None or not isinstance(doc, MutableMapping):
        return
    ref = get_directive(doc, parts)
    if ref is None:
        return
    parent_path = os.path.join(os.path.dirname(path), ref)
    parent = resolve_parent(parent_path, ref, inh, chain_paths, chain_labels)
    if parent is None:
        if strip:
            remove_directive(doc, parts)
        return
    if not keep:
        remove_directive(doc, parts)
    if isinstance(parent, Mapping):
        merge_parent(doc, parent, handler)


def parse_args(argv):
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


def main(argv):
    args = parse_args(argv)
    if args is None:
        print(
            "Usage: python migrate.py RULES_FILE TARGET_DIR [--inheritance INHERITANCE_FILE]",
            file=sys.stderr,
        )
        sys.exit(1)
    rules_path, target, inheritance_path = args

    if not os.path.isfile(rules_path):
        error("rules file not found: %s" % rules_path)
    try:
        with open(rules_path, encoding="utf-8") as fh:
            rules = json.load(fh)
    except (ValueError, OSError, UnicodeDecodeError):
        error("invalid rules file: %s" % rules_path)
    if not isinstance(rules, dict):
        error("invalid rules file: %s" % rules_path)

    ordered = sorted(rules.items(), key=lambda kv: kv[0])
    validation_rules = [(n, r) for n, r in ordered if is_validation_rule(r)]
    content_rules = [
        (n, r) for n, r in ordered if not is_file_rule(r) and not is_validation_rule(r)
    ]
    file_rules = [
        (n, r) for n, r in ordered if is_file_rule(r) and r.get("type") in FILE_RULE_TYPES
    ]

    for name, rule in content_rules:
        msg = validate_rule(name, rule)
        if msg:
            error("invalid rule: %s" % msg)
    for name, rule in file_rules:
        msg = validate_file_rule(name, rule)
        if msg:
            error(msg)
    for name, rule in validation_rules:
        msg = validate_validation_rule(name, rule)
        if msg:
            error("invalid rule: %s" % msg)

    inh = None
    if inheritance_path is not None:
        inh = load_inheritance_config(inheritance_path)
        if inh is None:
            error("invalid inheritance config: %s" % inheritance_path)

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

    # Resolve inheritance for every file before writing anything.
    inherited = set()
    if inh:
        for rel, full, handler, doc in parsed:
            before = fingerprint(doc)
            try:
                resolve_inheritance(
                    doc,
                    handler,
                    full,
                    inh,
                    [os.path.realpath(full)],
                    [rel],
                    keep=bool(file_rules),
                )
            except InheritanceError as e:
                error(str(e))
            if fingerprint(doc) != before:
                inherited.add(rel)

    # Validation phase: runs on merged configs, before any transformation.
    if validation_rules:
        failures = run_validations(validation_rules, parsed)
        if failures:
            for event in failures:
                print(json.dumps(event), flush=True)
            return 1

    # Phase 2: content transformations, computed in memory first.
    updates = []
    docs = {}
    for idx, (rel, full, handler, doc) in enumerate(parsed):
        applied = []
        for name, rule in content_rules:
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
        parsed[idx] = (rel, full, handler, doc)
        docs[rel] = doc
        if applied or rel in inherited:
            updates.append((rel, full, handler.dump(doc), applied))

    # Phase 3 planning: validate every relocation before touching anything.
    moves, final = [], {}
    if file_rules:
        try:
            moves, final = plan_relocations(file_rules, [p[0] for p in parsed], docs, target)
        except RelocationError as e:
            error(str(e))

    for rel, full, new_text, applied in updates:
        with open(full, "w", encoding="utf-8", newline="") as fh:
            fh.write(new_text)
        print(
            json.dumps({"event": "file_updated", "file": rel, "rules_applied": applied}),
            flush=True,
        )

    if not moves:
        return 0
    perform_moves(moves, target)

    if inh:
        update_inheritance_references(parsed, final, inh, target)
    return 0


def update_inheritance_references(parsed, final, inh, target):
    """Rewrite inheritance directives broken by relocations."""
    pending = []
    for rel, full, handler, doc in parsed:
        parts = inheritance_pattern(inh, rel)
        if parts is None or not isinstance(doc, MutableMapping):
            continue
        ref = get_directive(doc, parts)
        if ref is None or ref.startswith("/"):
            continue
        new_rel = final.get(rel, rel)
        old_target = normalize_rel(posixpath.join(posixpath.dirname(rel), ref))
        if old_target is None:
            continue  # reference points outside the target directory
        new_target = final.get(old_target, old_target)
        if new_rel == rel and new_target == old_target:
            continue
        new_ref = posixpath.relpath(new_target, posixpath.dirname(new_rel) or ".")
        if new_ref == ref:
            continue
        set_directive(doc, parts, new_ref, handler)
        pending.append((new_rel, handler.dump(doc)))
    for new_rel, text in sorted(pending):
        with open(os.path.join(target, *new_rel.split("/")), "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        print(
            json.dumps(
                {
                    "event": "file_updated",
                    "file": new_rel,
                    "rules_applied": [],
                    "reason": "inheritance_reference_update",
                }
            ),
            flush=True,
        )


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
