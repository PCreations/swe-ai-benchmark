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


def resolve_inheritance(doc, handler, path, inh, chain_paths, chain_labels, strip=False):
    """Resolve the inheritance directive of ``doc`` (loaded from ``path``) in place."""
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

    for name, rule in sorted(rules.items(), key=lambda kv: kv[0]):
        msg = validate_rule(name, rule)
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
                    doc, handler, full, inh, [os.path.realpath(full)], [rel]
                )
            except InheritanceError as e:
                error(str(e))
            if fingerprint(doc) != before:
                inherited.add(rel)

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
        if applied or rel in inherited:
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
