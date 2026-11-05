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

try:
    import tomlkit
except ImportError:  # pragma: no cover
    tomlkit = None

try:
    from ruamel.yaml import YAML
    from ruamel.yaml.comments import CommentedMap
except ImportError:  # pragma: no cover
    YAML = None
    CommentedMap = None


class ParseError(Exception):
    pass


# ---------------------------------------------------------------------------
# Glob matching
# ---------------------------------------------------------------------------

def glob_to_regex(pattern):
    i, n = 0, len(pattern)
    out = []
    while i < n:
        c = pattern[i]
        if c == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                # '**'
                j = i + 2
                at_seg_start = i == 0 or pattern[i - 1] == "/"
                if at_seg_start and j < n and pattern[j] == "/":
                    out.append("(?:.*/)?")
                    i = j + 1
                    continue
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
                stuff = pattern[i + 1:j]
                if stuff and stuff[0] in "!^":
                    stuff = "^" + stuff[1:]
                stuff = stuff.replace("\\", "\\\\")
                out.append("[" + stuff + "]")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("^" + "".join(out) + "$", re.DOTALL)


def glob_match(pattern, rel_path):
    if pattern.startswith("./"):
        pattern = pattern[2:]
    return glob_to_regex(pattern).match(rel_path) is not None


# ---------------------------------------------------------------------------
# Generic data helpers
# ---------------------------------------------------------------------------

def to_plain(obj):
    if isinstance(obj, Mapping):
        return {str(k): to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_plain(v) for v in obj]
    if hasattr(obj, "unwrap"):
        try:
            return to_plain(obj.unwrap())
        except Exception:
            pass
    if isinstance(obj, bool) or obj is None:
        return obj
    if isinstance(obj, int):
        return int(obj)
    if isinstance(obj, float):
        return float(obj)
    if isinstance(obj, str):
        return str(obj)
    return str(obj)


def snapshot(data):
    return json.dumps(to_plain(data), default=str)


def split_path(path):
    return [p for p in str(path).split(".")]


def get_parent(data, parts):
    """Return the mapping containing parts[-1], or None."""
    cur = data
    for p in parts[:-1]:
        if not isinstance(cur, Mapping) or p not in cur:
            return None
        cur = cur[p]
    if not isinstance(cur, Mapping):
        return None
    return cur


def is_toml(obj):
    return tomlkit is not None and type(obj).__module__.startswith("tomlkit")


def _has_brackets(path):
    return any(t[0] != "key" for t in parse_path(path))


def rule_replace_value(data, rule):
    key = rule.get("key", "")
    if _has_brackets(key):
        for container, k in resolve_all(data, key):
            container[k] = copy.deepcopy(rule.get("value"))
        return
    parts = split_path(key)
    parent = get_parent(data, parts)
    if parent is None or parts[-1] not in parent:
        return
    parent[parts[-1]] = copy.deepcopy(rule.get("value"))


def _rename_in_parent(parent, old_key, new_key):
    keys = list(parent.keys())
    pos = keys.index(old_key)
    value = parent[old_key]
    if CommentedMap is not None and isinstance(parent, CommentedMap):
        del parent[old_key]
        if new_key in parent:
            del parent[new_key]
            keys = list(parent.keys())
            pos = min(pos, len(keys))
        parent.insert(pos, new_key, value)
    elif type(parent) is dict:
        items = [(k, v) for k, v in parent.items()]
        parent.clear()
        for k, v in items:
            if k == old_key:
                parent[new_key] = value
            elif k == new_key:
                continue
            else:
                parent[k] = v
    else:
        del parent[old_key]
        if new_key in parent:
            del parent[new_key]
        parent[new_key] = value


def _rule_rename_key_arrays(data, old_path, new_path):
    old = parse_path(old_path)
    new = parse_path(new_path)
    if old == new or old[-1][0] != "key" or new[-1][0] != "key":
        return
    if old[:-1] != new[:-1]:
        return
    if len(old) == 1:
        parents = [data]
    else:
        parents = [c[k] for c, k, _ in match_pattern(data, old[:-1], wildcards=False)]
    for parent in parents:
        if not isinstance(parent, MutableMapping):
            continue
        ok, real = _lookup(parent, old[-1][1])
        if not ok:
            continue
        _rename_in_parent(parent, real, new[-1][1])


def rule_rename_key(data, rule):
    if _has_brackets(rule.get("old_key", "")) or _has_brackets(rule.get("new_key", "")):
        _rule_rename_key_arrays(data, rule.get("old_key", ""), rule.get("new_key", ""))
        return
    old = split_path(rule.get("old_key", ""))
    new = split_path(rule.get("new_key", ""))
    if old == new:
        return
    old_parent = get_parent(data, old)
    if old_parent is None or old[-1] not in old_parent:
        return
    # Validate the destination path (intermediates must be mappings or absent).
    cur = data
    for p in new[:-1]:
        if not isinstance(cur, Mapping):
            return
        if p in cur:
            cur = cur[p]
        else:
            break
    else:
        if not isinstance(cur, Mapping):
            return

    same_parent = old[:-1] == new[:-1]
    if same_parent:
        _rename_in_parent(old_parent, old[-1], new[-1])
        return

    value = old_parent.pop(old[-1])
    cur = data
    for p in new[:-1]:
        if p not in cur:
            cur[p] = {}
        cur = cur[p]
    if new[-1] in cur:
        del cur[new[-1]]
    cur[new[-1]] = value


def deep_merge(target, src):
    for k, v in src.items():
        if isinstance(v, Mapping) and k in target and isinstance(target[k], Mapping):
            deep_merge(target[k], v)
        else:
            if k in target:
                try:
                    if snapshot(target[k]) == snapshot(v):
                        continue
                except Exception:
                    pass
            target[k] = copy.deepcopy(v)


def rule_merge_data(data, rule):
    src = rule.get("data")
    if not isinstance(src, Mapping) or not isinstance(data, MutableMapping):
        return
    deep_merge(data, src)


# ---------------------------------------------------------------------------
# Checkpoint 2 rules
# ---------------------------------------------------------------------------

def _child_items(node):
    if isinstance(node, Mapping):
        return [(str(k), k) for k in list(node.keys())]
    if isinstance(node, list):
        return [(str(i), i) for i in range(len(node))]
    return []


def _lookup(node, part):
    """Return (found, real_key) for a single path component."""
    if isinstance(node, Mapping):
        if part in node:
            return True, part
        for k in node.keys():
            if str(k) == part:
                return True, k
        return False, None
    if isinstance(node, list):
        if re.fullmatch(r"\d+", part):
            i = int(part)
            if i < len(node):
                return True, i
        return False, None
    return False, None


VAR_REF_RE = re.compile(r"\$\{([^}]*)\}")


def value_to_str(v):
    v = to_plain(v)
    if isinstance(v, str):
        return v
    if isinstance(v, bool) or v is None:
        return json.dumps(v)
    if isinstance(v, (int, float)):
        return str(v)
    return json.dumps(v, ensure_ascii=False)


def substitute(template, variables):
    def rep(m):
        name = m.group(1)
        if name in variables:
            return value_to_str(variables[name])
        return m.group(0)
    return VAR_REF_RE.sub(rep, template)


def substitute_deep(value, variables):
    if isinstance(value, str):
        return substitute(value, variables)
    if isinstance(value, Mapping):
        return {k: substitute_deep(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute_deep(v, variables) for v in value]
    return value


def _is_var(seg):
    return seg.startswith("$") and len(seg) > 1


# ---------------------------------------------------------------------------
# Path parsing (dot notation + array brackets)
# ---------------------------------------------------------------------------

_NUM_RE = re.compile(r"-?\d+(\.\d+)?([eE][-+]?\d+)?")


def _parse_filter_value(raw):
    s = raw.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        return s[1:-1], True
    low = s.lower()
    if low == "true":
        return True, False
    if low == "false":
        return False, False
    if low in ("null", "none", "~"):
        return None, False
    if _NUM_RE.fullmatch(s):
        try:
            if re.fullmatch(r"-?\d+", s):
                return int(s), False
            return float(s), False
        except ValueError:
            pass
    return s, False


def _parse_bracket(content):
    c = content.strip()
    if c == "*":
        return ("all",)
    if re.fullmatch(r"-?\d+", c):
        return ("index", int(c))
    if c.startswith("?"):
        conds = []
        for part in c[1:].split("&"):
            part = part.strip()
            if not part:
                continue
            if "!=" in part:
                k, v = part.split("!=", 1)
                op = "ne"
            elif "=" in part:
                k, v = part.split("=", 1)
                op = "eq"
                if k.endswith("="):  # '=='
                    k = k[:-1]
            else:
                conds.append((part, "exists", None))
                continue
            k = k.strip()
            if len(k) >= 2 and k[0] == k[-1] and k[0] in "\"'":
                k = k[1:-1]
            conds.append((k, op, (v.strip(),) + _parse_filter_value(v)))
        return ("filter", conds)
    if len(c) >= 2 and c[0] == c[-1] and c[0] in "\"'":
        return ("key", c[1:-1])
    return ("key", content)


def parse_path(path):
    """Tokenise a path into ('key', name) / ('all',) / ('index', n) / ('filter', conds)."""
    path = str(path)
    tokens = []
    buf = ""
    i, n = 0, len(path)
    last_bracket = False
    while i < n:
        c = path[i]
        if c == ".":
            if buf or not last_bracket:
                tokens.append(("key", buf))
            buf = ""
            last_bracket = False
            i += 1
            continue
        if c == "[":
            j = path.find("]", i + 1)
            if j != -1:
                if buf:
                    tokens.append(("key", buf))
                    buf = ""
                tokens.append(_parse_bracket(path[i + 1:j]))
                last_bracket = True
                i = j + 1
                continue
        buf += c
        last_bracket = False
        i += 1
    if buf or not last_bracket:
        tokens.append(("key", buf))
    return tokens


def _filter_match(elem, conds):
    if not isinstance(elem, Mapping):
        return False
    for key, op, spec in conds:
        ok, k = _lookup(elem, key)
        if op == "exists":
            if not ok:
                return False
            continue
        if ok:
            actual = to_plain(elem[k])
            raw, parsed, quoted = spec
            equal = _strict_equal(actual, parsed)
            if not equal and isinstance(actual, str):
                if quoted or isinstance(parsed, str):
                    equal = actual == parsed
                elif not isinstance(parsed, bool) and parsed is not None:
                    equal = actual == raw  # numeric literal vs string value
        else:
            equal = False
        if op == "eq" and not equal:
            return False
        if op == "ne" and (equal or not ok):
            return False
    return True


def match_pattern(data, segments, wildcards=True):
    """Return [(container, real_key, captures)] for every path matching segments.

    `segments` is either a path string or a token list from parse_path.
    When `wildcards` is False, '*' and '$var' key segments are literal.
    """
    if isinstance(segments, str):
        tokens = parse_path(segments)
    elif segments and isinstance(segments[0], str):
        tokens = parse_path(".".join(segments))
    else:
        tokens = segments
    results = []

    def walk(node, idx, caps):
        tok = tokens[idx]
        last = idx == len(tokens) - 1
        kind = tok[0]
        is_var = False
        if kind == "key":
            seg = tok[1]
            is_var = wildcards and _is_var(seg)
            if wildcards and (seg == "*" or is_var):
                cands = _child_items(node)
            else:
                ok, k = _lookup(node, seg)
                cands = [(seg, k)] if ok else []
        elif not isinstance(node, list):
            cands = []
        elif kind == "all":
            cands = [(str(i), i) for i in range(len(node))]
        elif kind == "index":
            i = tok[1]
            if i < 0:
                i += len(node)
            cands = [(str(i), i)] if 0 <= i < len(node) else []
        elif kind == "filter":
            cands = [(str(i), i) for i in range(len(node)) if _filter_match(node[i], tok[1])]
        else:
            cands = []
        for skey, rkey in cands:
            new_caps = caps
            if is_var:
                name = tok[1][1:]
                if name in caps and caps[name] != skey:
                    continue
                new_caps = dict(caps)
                new_caps[name] = skey
            if last:
                results.append((node, rkey, new_caps))
            else:
                walk(node[rkey], idx + 1, new_caps)

    if tokens:
        walk(data, 0, {})
    return results


def get_path(data, path):
    m = match_pattern(data, path, wildcards=False)
    if not m:
        return False, None
    container, key, _ = m[0]
    return True, container[key]


def resolve_all(data, path):
    return [(c, k) for c, k, _ in match_pattern(data, path, wildcards=False)]


def rule_pattern_replace(data, rule):
    for container, key, caps in match_pattern(data, rule.get("key_pattern", "")):
        container[key] = substitute_deep(copy.deepcopy(rule.get("value")), caps)


def rule_template_string(data, rule):
    targets = [(c, k) for c, k in resolve_all(data, rule.get("key", ""))
               if isinstance(to_plain(c[k]), str)]
    if not targets:
        return
    values = {}
    for name, path in (rule.get("variables") or {}).items():
        ok, v = get_path(data, path)
        if not ok:
            return
        values[name] = v
    result = substitute(rule["template"], values)
    for container, key in targets:
        container[key] = result


def _strict_norm(x):
    if isinstance(x, bool):
        return ("bool", x)
    if isinstance(x, (int, float)):
        return ("num", x)
    if isinstance(x, dict):
        return ("dict", {k: _strict_norm(v) for k, v in x.items()})
    if isinstance(x, list):
        return ("list", [_strict_norm(v) for v in x])
    return (type(x).__name__, x)


def _strict_equal(a, b):
    return _strict_norm(to_plain(a)) == _strict_norm(to_plain(b))


def rule_conditional_replace(data, rule):
    cond = rule.get("condition") or {}
    for container, key in resolve_all(data, rule.get("key", "")):
        current = container[key]
        if "current_value_equals" in cond and not _strict_equal(current, cond["current_value_equals"]):
            continue
        if "current_value_not_equals" in cond and _strict_equal(current, cond["current_value_not_equals"]):
            continue
        if "current_value_matches" in cond:
            if re.search(cond["current_value_matches"], value_to_str(current)) is None:
                continue
        container[key] = copy.deepcopy(rule.get("value"))


CONDITION_TYPES = ("current_value_equals", "current_value_not_equals", "current_value_matches")


def validate_rules(rules):
    """Return (rule_name, reason) for the first invalid rule, or None."""
    for name, rule in sorted(rules.items(), key=lambda kv: kv[0]):
        if not isinstance(rule, dict):
            continue
        t = rule.get("type")
        if t == "pattern_replace":
            kp = rule.get("key_pattern")
            if not isinstance(kp, str) or not kp:
                return name, "pattern_replace rule requires a 'key_pattern' string field"
        elif t == "template_string":
            if not isinstance(rule.get("template"), str):
                return name, "template_string rule requires a 'template' field containing a string"
            variables = rule.get("variables")
            if not isinstance(variables, dict):
                return name, "template_string rule requires a 'variables' object"
            for vname, vpath in variables.items():
                if not isinstance(vpath, str):
                    return name, "template_string variable '%s' must be a string key path" % vname
        elif t == "conditional_replace":
            cond = rule.get("condition")
            if not isinstance(cond, dict):
                return name, "conditional_replace rule requires a 'condition' object"
            if not any(c in cond for c in CONDITION_TYPES):
                return name, ("conditional_replace condition must contain at least one of: %s"
                              % ", ".join(CONDITION_TYPES))
            if "current_value_matches" in cond:
                pat = cond["current_value_matches"]
                if not isinstance(pat, str):
                    return name, "current_value_matches must be a regex string"
                try:
                    re.compile(pat)
                except re.error as e:
                    return name, "invalid regex in current_value_matches: %s" % e
    return None


RULES = {
    "replace_value": rule_replace_value,
    "rename_key": rule_rename_key,
    "merge_data": rule_merge_data,
    "pattern_replace": rule_pattern_replace,
    "template_string": rule_template_string,
    "conditional_replace": rule_conditional_replace,
}


# ---------------------------------------------------------------------------
# JSON
# ---------------------------------------------------------------------------

class JsonHandler:
    def load(self, text):
        try:
            data = json.loads(text)
        except Exception as e:
            raise ParseError(str(e))
        self.text = text
        return data

    def dump(self, data):
        text = self.text
        stripped = text.strip()
        indent = None
        if "\n" in stripped:
            m = re.search(r"\n([ \t]+)\S", text)
            if m:
                ws = m.group(1)
                indent = "\t" if ws.startswith("\t") else len(ws)
            else:
                indent = 2
        if indent is None:
            out = json.dumps(data, ensure_ascii=False)
        else:
            out = json.dumps(data, ensure_ascii=False, indent=indent)
        if text.endswith("\n") or not text:
            out += "\n"
        return out


# ---------------------------------------------------------------------------
# YAML
# ---------------------------------------------------------------------------

class YamlHandler:
    def _yaml(self):
        y = YAML()
        y.preserve_quotes = True
        y.width = 4096
        return y

    @staticmethod
    def guess_indent(text):
        mapping, offset = None, None
        lines = []
        for raw in text.splitlines():
            st = raw.strip()
            if not st or st.startswith("#") or st in ("---", "..."):
                continue
            lines.append((len(raw) - len(raw.lstrip(" ")), st))
        for i in range(len(lines) - 1):
            ind, st = lines[i]
            body = re.sub(r"\s+#.*$", "", st)
            if body.startswith("- "):
                continue
            if not body.endswith(":"):
                continue
            nind, nst = lines[i + 1]
            diff = nind - ind
            if nst.startswith("- ") or nst == "-":
                if offset is None and diff >= 0:
                    offset = diff
            elif diff > 0 and mapping is None:
                mapping = diff
            if mapping is not None and offset is not None:
                break
        return mapping or 2, offset or 0

    def load(self, text):
        ind, bsi = self.guess_indent(text)
        y = self._yaml()
        try:
            data = y.load(text)
        except Exception as e:
            raise ParseError(str(e))
        self.ind = ind
        self.bsi = bsi
        self.text = text
        if data is None:
            data = CommentedMap()
            self.was_empty = True
        else:
            self.was_empty = False
        return data

    def dump(self, data):
        y = self._yaml()
        seq = self.bsi + 2
        y.indent(mapping=self.ind, sequence=seq, offset=self.bsi)
        if self.text.lstrip().startswith("---"):
            y.explicit_start = True
        buf = io.StringIO()
        y.dump(data, buf)
        return buf.getvalue()


# ---------------------------------------------------------------------------
# TOML
# ---------------------------------------------------------------------------

def _toml_clean(obj):
    """Remove None values which TOML can't represent."""
    if isinstance(obj, Mapping):
        return {k: _toml_clean(v) for k, v in obj.items() if v is not None}
    if isinstance(obj, list):
        return [_toml_clean(v) for v in obj if v is not None]
    return obj


class TomlHandler:
    def load(self, text):
        try:
            return tomlkit.parse(text)
        except Exception as e:
            raise ParseError(str(e))

    def dump(self, data):
        return tomlkit.dumps(data)


# ---------------------------------------------------------------------------
# INI
# ---------------------------------------------------------------------------

def ini_str(value):
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(to_plain(value), ensure_ascii=False)


SECTION_RE = re.compile(r"^\s*\[(?P<name>[^\]]+)\]\s*$")
KEY_RE = re.compile(r"^(?P<key>[^=:\s][^=:]*?)(?P<delim>\s*[=:]\s*)(?P<value>.*)$")


class IniHandler:
    def load(self, text):
        cp = configparser.ConfigParser(interpolation=None)
        cp.optionxform = str
        try:
            cp.read_string(text)
        except Exception as e:
            raise ParseError(str(e))
        data = {}
        defaults = cp.defaults()
        if defaults:
            data[cp.default_section] = dict(defaults)
        for s in cp.sections():
            data[s] = dict(cp._sections[s])
        self.default_section = cp.default_section
        self.original = copy.deepcopy(data)
        self.text = text
        self._index(text)
        return data

    def _index(self, text):
        """Index original lines into sections with per-key blocks."""
        lines = text.splitlines()
        self.preamble = []
        self.sections = {}  # name -> {"header": str, "lead": [...], "keys": {k: [lines]}, "tail": [...]}
        self.delim = " = "
        cur = None
        pending = []  # comments/blank lines before next key
        cur_key = None
        found_delim = False
        for line in lines:
            m = SECTION_RE.match(line)
            if m:
                if cur is None:
                    self.preamble.extend(pending)
                else:
                    cur["tail"].extend(pending)
                pending = []
                name = m.group("name").strip()
                cur = {"header": line, "lead": [], "keys": {}, "order": [], "tail": []}
                self.sections[name] = cur
                cur_key = None
                continue
            stripped = line.strip()
            if cur is None:
                pending.append(line)
                continue
            if not stripped or stripped.startswith(("#", ";")):
                pending.append(line)
                continue
            if line[:1].isspace() and cur_key is not None and not pending:
                cur["keys"][cur_key]["lines"].append(line)
                continue
            km = KEY_RE.match(line)
            if km:
                key = km.group("key").strip()
                if not found_delim:
                    d = km.group("delim")
                    self.delim = d if d.strip() else " = "
                    found_delim = True
                if not cur["keys"] and not cur["order"]:
                    cur["lead"].extend(pending)
                    pre = []
                else:
                    pre = pending
                pending = []
                cur["keys"][key] = {"pre": pre, "lines": [line], "match": km}
                cur["order"].append(key)
                cur_key = key
            else:
                pending.append(line)
        if cur is None:
            self.preamble.extend(pending)
        else:
            cur["tail"].extend(pending)

    def _key_lines(self, key, value, orig_entry=None, delim=None):
        delim = delim or self.delim
        parts = value.split("\n")
        if orig_entry is not None:
            km = orig_entry["match"]
            line = km.group("key") + km.group("delim") + parts[0]
        else:
            line = key + delim + parts[0]
        out = [line]
        for p in parts[1:]:
            out.append("\t" + p if p else "")
        return out

    def dump(self, data):
        # Normalise the data into INI shape.
        norm = {}
        for s, body in data.items():
            if not isinstance(body, Mapping):
                continue
            norm[str(s)] = {str(k): ini_str(v) for k, v in body.items()}
        out = list(self.preamble)
        first = True
        for s, body in norm.items():
            sec = self.sections.get(s)
            if sec is None:
                if out and out[-1].strip():
                    out.append("")
                out.append("[%s]" % s)
                for k, v in body.items():
                    out.extend(self._key_lines(k, v))
                first = False
                continue
            out.append(sec["header"])
            out.extend(sec["lead"])
            orig_body = self.original.get(s, {})
            for k, v in body.items():
                entry = sec["keys"].get(k)
                if entry is not None:
                    out.extend(entry["pre"])
                    if orig_body.get(k) == v:
                        out.extend(entry["lines"])
                    else:
                        out.extend(self._key_lines(k, v, entry))
                else:
                    out.extend(self._key_lines(k, v))
            out.extend(sec["tail"])
            first = False
        # Ensure blank line separation between sections we've emitted
        result = "\n".join(out)
        if self.text.endswith("\n") or not self.text:
            result += "\n"
        return result


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

HANDLERS = {
    ".json": JsonHandler,
    ".yaml": YamlHandler,
    ".yml": YamlHandler,
    ".toml": TomlHandler,
    ".ini": IniHandler,
}


def error(msg):
    sys.stderr.write("Error: %s\n" % msg)
    sys.exit(1)


def collect_files(target):
    files = []
    for root, dirs, names in os.walk(target):
        dirs.sort()
        for name in names:
            ext = os.path.splitext(name)[1].lower()
            if ext not in HANDLERS:
                continue
            full = os.path.join(root, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, target).replace(os.sep, "/")
            files.append((rel, full, ext))
    files.sort(key=lambda t: t[0])
    return files


def apply_rule(data, rule, handler):
    fn = RULES.get(rule.get("type"))
    if fn is None:
        return
    if isinstance(handler, TomlHandler):
        rule = dict(rule)
        if "value" in rule:
            if rule["value"] is None:
                return
            rule["value"] = _toml_clean(rule["value"])
        if "data" in rule:
            rule["data"] = _toml_clean(rule["data"])
    fn(data, rule)


# ---------------------------------------------------------------------------
# Inheritance
# ---------------------------------------------------------------------------

EXT_TYPES = {".json": "json", ".yaml": "yaml", ".yml": "yaml", ".toml": "toml", ".ini": "ini"}


def load_inheritance_config(path):
    if not os.path.isfile(path):
        error("invalid inheritance config: %s" % path)
    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        error("invalid inheritance config: %s" % path)
    if not isinstance(cfg, dict):
        error("invalid inheritance config: %s" % path)
    patterns = {}
    for ftype, spec in cfg.items():
        if not isinstance(spec, dict):
            error("invalid inheritance config: %s" % path)
        pat = spec.get("pattern")
        if not isinstance(pat, str) or not pat.strip():
            error("invalid inheritance config: %s" % path)
        key = str(ftype).lower().lstrip(".")
        if key == "yml":
            key = "yaml"
        patterns.setdefault(key, pat)
    return patterns


def _file_type(path):
    return EXT_TYPES.get(os.path.splitext(path)[1].lower())


def remove_directive(data, path):
    """Delete the key at `path` and prune now-empty parent mappings."""
    parts = split_path(path)
    chain = [data]
    cur = data
    for p in parts[:-1]:
        ok, k = _lookup(cur, p)
        if not ok or not isinstance(cur[k], MutableMapping):
            return
        cur = cur[k]
        chain.append(cur)
    ok, k = _lookup(cur, parts[-1])
    if not ok or not isinstance(cur, MutableMapping):
        return
    del cur[k]
    for depth in range(len(parts) - 1, 0, -1):
        container = chain[depth - 1]
        ok, k = _lookup(container, parts[depth - 1])
        if ok and isinstance(container[k], Mapping) and len(container[k]) == 0:
            del container[k]
        else:
            break


def merge_parent(child, parent, toml_target=False):
    """Fill `child` with values from `parent` that the child doesn't define."""
    for k, v in parent.items():
        ok, real = _lookup(child, str(k)) if isinstance(child, Mapping) else (False, None)
        if ok:
            if isinstance(child[real], MutableMapping) and isinstance(v, Mapping):
                merge_parent(child[real], v, toml_target)
            continue
        val = copy.deepcopy(v)
        if toml_target:
            if val is None:
                continue
            if not is_toml(val):
                val = _toml_clean(val)
        child[k] = val


class Inheritance:
    def __init__(self, patterns, target, keep_directive=False):
        self.patterns = patterns
        self.target = target
        self.keep_directive = keep_directive

    def _label(self, path):
        return os.path.relpath(path, self.target).replace(os.sep, "/")

    def resolve(self, full, data, handler, stack=None):
        """Resolve inheritance for `data` (loaded from `full`) in place.

        Returns True if data was modified.
        """
        real = os.path.realpath(full)
        stack = (stack or []) + [(real, self._label(full))]
        ftype = _file_type(full)
        pattern = self.patterns.get(ftype)
        if pattern is None or not isinstance(data, Mapping):
            return False
        ok, ref = get_path(data, pattern)
        if not ok:
            return False
        ref = to_plain(ref)
        if not isinstance(ref, str) or not ref:
            return False
        parent_path = os.path.normpath(os.path.join(os.path.dirname(full), ref))
        if not os.path.isfile(parent_path):
            return False
        parent_real = os.path.realpath(parent_path)
        for r, _ in stack:
            if r == parent_real:
                chain = [lbl for _, lbl in stack] + [self._label(parent_path)]
                error("circular dependency detected: %s" % " -> ".join(chain))
        pext = os.path.splitext(parent_path)[1].lower()
        phandler = HANDLERS.get(pext, type(handler))()
        try:
            with open(parent_path, "r", encoding="utf-8") as f:
                ptext = f.read()
            pdata = phandler.load(ptext)
        except (ParseError, UnicodeDecodeError, OSError):
            error("failed to parse parent config: %s" % ref)
        if not isinstance(pdata, Mapping):
            error("failed to parse parent config: %s" % ref)
        self.resolve(parent_path, pdata, phandler, stack)
        if self.keep_directive and len(stack) == 1:
            # Keep the directive so references can be updated after relocation.
            merge_parent(data, pdata, toml_target=isinstance(handler, TomlHandler))
            return True
        remove_directive(data, pattern)
        merge_parent(data, pdata, toml_target=isinstance(handler, TomlHandler))
        return True


def _toml_fix_spacing(text):
    """Ensure a blank line separates top-level keys from the first table."""
    lines = text.split("\n")
    for idx, line in enumerate(lines):
        if line.startswith("["):
            if idx > 0 and lines[idx - 1].strip() and not lines[idx - 1].lstrip().startswith("#"):
                lines.insert(idx, "")
            break
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Checkpoint 4: file relocation
# ---------------------------------------------------------------------------

FILE_RULE_TYPES = ("path_rename", "content_rename", "relocate_files")
DEFAULT_REF_PATTERNS = {"yaml": "extends", "json": "extends", "toml": "extends"}


class InvalidPattern(Exception):
    pass


def is_file_rule(rule):
    return isinstance(rule, dict) and rule.get("scope") == "file"


def strict_glob_regex(pattern):
    """Compile a file glob ('*', '**', '?', '[..]', '{a,b}'); raise InvalidPattern if malformed."""
    if pattern.startswith("./"):
        pattern = pattern[2:]
    i, n = 0, len(pattern)
    out = []
    depth = 0
    while i < n:
        c = pattern[i]
        if c == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                j = i + 2
                at_seg_start = i == 0 or pattern[i - 1] == "/"
                if at_seg_start and j < n and pattern[j] == "/":
                    out.append("(?:.*/)?")
                    i = j + 1
                    continue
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
                raise InvalidPattern(pattern)
            stuff = pattern[i + 1:j]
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
                raise InvalidPattern(pattern)
            depth -= 1
            out.append(")")
        elif c == "," and depth > 0:
            out.append("|")
        elif c == "]":
            raise InvalidPattern(pattern)
        else:
            out.append(re.escape(c))
        i += 1
    if depth != 0:
        raise InvalidPattern(pattern)
    try:
        return re.compile("^" + "".join(out) + "$", re.DOTALL)
    except re.error:
        raise InvalidPattern(pattern)


_PATH_TOKEN_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)|\*\*|\*|\?")


def path_pattern_regex(pattern):
    """Compile a checkpoint-2 style path pattern ('$var', '${var}', '*', '**')."""
    if pattern.startswith("./"):
        pattern = pattern[2:]
    pattern = pattern.strip("/") if pattern != "/" else pattern
    out = []
    seen = set()
    stars = 0
    pos = 0
    for m in _PATH_TOKEN_RE.finditer(pattern):
        out.append(re.escape(pattern[pos:m.start()]))
        pos = m.end()
        tok = m.group(0)
        name = m.group(1) or m.group(2)
        if name:
            if name in seen:
                out.append("(?P=v_%s)" % name)
            else:
                seen.add(name)
                out.append("(?P<v_%s>[^/]+)" % name)
        elif tok == "**":
            out.append("(?P<s%d>.*)" % stars)
            stars += 1
        elif tok == "*":
            out.append("(?P<s%d>[^/]*)" % stars)
            stars += 1
        else:
            out.append("[^/]")
    out.append(re.escape(pattern[pos:]))
    try:
        return re.compile("^" + "".join(out) + "$", re.DOTALL)
    except re.error:
        raise InvalidPattern(pattern)


def path_pattern_match(regex, rel):
    m = regex.match(rel)
    if m is None:
        return None
    variables, stars = {}, []
    for k, v in m.groupdict().items():
        if k.startswith("v_"):
            variables[k[2:]] = v
    idx = 0
    while ("s%d" % idx) in m.groupdict():
        stars.append(m.group("s%d" % idx))
        idx += 1
    return variables, stars


def fill_template(template, variables, stars=()):
    stars = list(stars)
    state = {"i": 0}

    def rep(m):
        name = m.group(1) or m.group(2)
        if name:
            if name in variables:
                return value_to_str(variables[name])
            return m.group(0)
        tok = m.group(0)
        if tok in ("*", "**") and state["i"] < len(stars):
            v = stars[state["i"]]
            state["i"] += 1
            return v
        return tok
    return _PATH_TOKEN_RE.sub(rep, template)


def _norm_rel(path):
    p = posixpath.normpath(path.replace("\\", "/"))
    if p in ("", ".") or p.startswith("../") or p == ".." or p.startswith("/"):
        return None
    return p


def validate_file_rules(rules):
    for name, rule in sorted(rules.items(), key=lambda kv: kv[0]):
        if not is_file_rule(rule):
            continue
        t = rule.get("type")
        if t == "path_rename":
            for f in ("path_pattern", "new_path"):
                if not isinstance(rule.get(f), str) or not rule.get(f):
                    error("invalid rule '%s': path_rename rule requires a '%s' string field" % (name, f))
            _check_pattern(name, rule["path_pattern"], path=True)
        elif t == "content_rename":
            fp = rule.get("file_pattern")
            if not isinstance(fp, str) or not fp:
                error("invalid rule '%s': content_rename rule requires a 'file_pattern' string field" % name)
            _check_pattern(name, fp, path=False)
            variables = rule.get("variables")
            if not isinstance(variables, dict):
                error("invalid rule '%s': content_rename rule requires a 'variables' object" % name)
            for vname, vpath in variables.items():
                if not isinstance(vpath, str):
                    error("invalid rule '%s': content_rename variable '%s' must be a string key path"
                          % (name, vname))
            if not isinstance(rule.get("new_path"), str) or not rule.get("new_path"):
                error("invalid rule '%s': content_rename rule requires a 'new_path' string field" % name)
        elif t == "relocate_files":
            for f in ("source_pattern", "destination"):
                if not isinstance(rule.get(f), str) or not rule.get(f):
                    error("invalid rule '%s': relocate_files rule requires a '%s' string field" % (name, f))
            _check_pattern(name, rule["source_pattern"], path=True)


def _check_pattern(name, pattern, path):
    bad = False
    if path:
        # Bracket/brace syntax is not part of path patterns, but reject obviously malformed globs.
        if pattern.count("{") != pattern.count("}") or pattern.count("[") != pattern.count("]"):
            bad = True
        else:
            try:
                path_pattern_regex(pattern)
            except InvalidPattern:
                bad = True
    else:
        try:
            strict_glob_regex(pattern)
        except InvalidPattern:
            bad = True
    if bad:
        error("invalid file pattern in rule '%s': %s" % (name, pattern))


def _rule_moves(rule, records):
    """Return [(record, dest_rel)] for one relocation rule given current record paths."""
    t = rule.get("type")
    moves = []
    if t == "path_rename":
        rx = path_pattern_regex(rule["path_pattern"])
        for rec in records:
            m = path_pattern_match(rx, rec["cur"])
            if m is None:
                continue
            dest = _norm_rel(fill_template(rule["new_path"], m[0], m[1]))
            if dest is not None:
                moves.append((rec, dest))
    elif t == "content_rename":
        rx = strict_glob_regex(rule["file_pattern"])
        for rec in records:
            if rx.match(rec["cur"]) is None:
                continue
            values = {}
            ok = True
            for vname, vpath in rule["variables"].items():
                found, v = get_path(rec["data"], vpath) if isinstance(rec["data"], Mapping) else (False, None)
                if not found or v is None or isinstance(to_plain(v), (dict, list)):
                    ok = False
                    break
                values[vname] = v
            if not ok:
                continue
            base = posixpath.dirname(rec["cur"])
            dest = _norm_rel(posixpath.join(base, substitute(rule["new_path"], values)))
            if dest is not None:
                moves.append((rec, dest))
    elif t == "relocate_files":
        rx = path_pattern_regex(rule["source_pattern"])
        for rec in records:
            m = path_pattern_match(rx, rec["cur"])
            if m is None:
                continue
            dst = fill_template(rule["destination"], m[0], m[1])
            fname = posixpath.basename(rec["cur"])
            if dst.endswith("/") or os.path.splitext(dst)[1].lower() not in HANDLERS:
                dst = posixpath.join(dst, fname)
            dest = _norm_rel(dst)
            if dest is not None:
                moves.append((rec, dest))
    return [(rec, dest) for rec, dest in moves if dest != rec["cur"]]


def plan_relocations(file_rules, records, occupied, dirs):
    """Simulate all relocation rules. Returns [[(record, from, to), ...] per rule]."""
    plan = []
    for name, rule in file_rules:
        moves = _rule_moves(rule, records)
        if not moves:
            continue
        leaving = {rec["cur"] for rec, _ in moves}
        seen = set()
        collision = None
        for rec, dest in moves:
            if dest in seen or (dest in occupied and dest not in leaving) or dest in dirs:
                collision = dest
            seen.add(dest)
            # parent path components that are existing files also collide
            parent = posixpath.dirname(dest)
            while parent:
                if parent in occupied and parent not in leaving:
                    collision = dest
                parent = posixpath.dirname(parent)
        if collision is not None:
            error("destination already exists: %s" % collision)
        step = []
        for rec, dest in moves:
            occupied.discard(rec["cur"])
        for rec, dest in moves:
            occupied.add(dest)
            parent = posixpath.dirname(dest)
            while parent:
                dirs.add(parent)
                parent = posixpath.dirname(parent)
            step.append((rec, rec["cur"], dest))
            rec["cur"] = dest
        plan.append(step)
    return plan


def _prune_dirs(target, rel_dir):
    while rel_dir:
        full = os.path.join(target, rel_dir)
        try:
            if os.path.isdir(full) and not os.listdir(full):
                os.rmdir(full)
            else:
                return
        except OSError:
            return
        rel_dir = posixpath.dirname(rel_dir)


def execute_relocations(target, plan):
    events = []
    for step in plan:
        temps = []
        for idx, (rec, src, dst) in enumerate(step):
            sfull = os.path.join(target, src)
            tmp = sfull + ".__migrate_tmp_%d_%d" % (os.getpid(), idx)
            os.rename(sfull, tmp)
            temps.append(tmp)
        for (rec, src, dst), tmp in zip(step, temps):
            dfull = os.path.join(target, dst)
            os.makedirs(os.path.dirname(dfull) or target, exist_ok=True)
            os.rename(tmp, dfull)
            events.append({"event": "file_relocated", "from": src, "to": dst})
        for rec, src, dst in step:
            _prune_dirs(target, posixpath.dirname(src))
    return events


def update_inheritance_refs(target, records, patterns):
    """Rewrite inheritance directives affected by relocation. Returns events."""
    moved = {rec["orig"]: rec["cur"] for rec in records if rec["orig"] != rec["cur"]}
    if not moved:
        return []
    target_abs = os.path.abspath(target)
    updated = []
    for rec in records:
        ftype = _file_type(rec["cur"])
        pattern = patterns.get(ftype)
        data = rec["data"]
        if pattern is None or not isinstance(data, Mapping):
            continue
        ok, ref = get_path(data, pattern)
        if not ok:
            continue
        ref = to_plain(ref)
        if not isinstance(ref, str) or not ref or os.path.isabs(ref):
            continue
        old_target = posixpath.normpath(posixpath.join(posixpath.dirname(rec["orig"]), ref))
        if old_target == ".." or old_target.startswith("../"):
            continue  # outside the target directory
        new_target = moved.get(old_target, old_target)
        if new_target == old_target and rec["orig"] == rec["cur"]:
            continue
        new_ref = posixpath.relpath(new_target, posixpath.dirname(rec["cur"]) or ".")
        if new_ref == ref:
            continue
        if posixpath.normpath(ref) == new_ref and new_target == old_target \
                and posixpath.dirname(rec["orig"]) == posixpath.dirname(rec["cur"]):
            continue
        for container, key in resolve_all(data, pattern):
            container[key] = new_ref
        out = rec["handler"].dump(data)
        with open(os.path.join(target_abs, rec["cur"]), "w", encoding="utf-8") as f:
            f.write(out)
        updated.append(rec["cur"])
    return [{"event": "file_updated", "file": f, "rules_applied": [],
             "reason": "inheritance_reference_update"} for f in sorted(updated)]


# ---------------------------------------------------------------------------
# Checkpoint 5: validation rules
# ---------------------------------------------------------------------------

VALIDATION_TYPES = ("require_keys", "validate_type", "validate_value", "unique_array_values")
TYPE_NAMES = ("string", "number", "boolean", "array", "object", "null")


def is_validation_rule(rule):
    return isinstance(rule, dict) and rule.get("scope") == "validation"


def _join_path(prefix, tok, key):
    if tok[0] == "key":
        return "%s.%s" % (prefix, key) if prefix else str(key)
    return "%s[%d]" % (prefix, key)


def match_concrete(data, path):
    """Return [(concrete_path, value)] for every location matching `path`."""
    tokens = parse_path(path)
    results = []

    def walk(node, idx, prefix):
        tok = tokens[idx]
        kind = tok[0]
        if kind == "key":
            ok, k = _lookup(node, tok[1])
            cands = [k] if ok else []
        elif not isinstance(node, list):
            cands = []
        elif kind == "all":
            cands = list(range(len(node)))
        elif kind == "index":
            i = tok[1] + len(node) if tok[1] < 0 else tok[1]
            cands = [i] if 0 <= i < len(node) else []
        elif kind == "filter":
            cands = [i for i in range(len(node)) if _filter_match(node[i], tok[1])]
        else:
            cands = []
        for k in cands:
            if tok[0] == "key" and isinstance(node, list):
                p = "%s[%d]" % (prefix, k)
            else:
                p = _join_path(prefix, tok, k)
            if idx == len(tokens) - 1:
                results.append((p, node[k]))
            else:
                walk(node[k], idx + 1, p)

    if tokens:
        walk(data, 0, "")
    return results


def json_type_name(v):
    v = to_plain(v)
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    if isinstance(v, dict):
        return "object"
    return "string"


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _fmt_quoted(v):
    v = to_plain(v)
    if isinstance(v, str):
        return "'%s'" % v
    return value_to_str(v)


def validate_validation_rules(rules):
    for name, rule in sorted(rules.items(), key=lambda kv: kv[0]):
        if not is_validation_rule(rule):
            continue
        t = rule.get("type")
        if t == "require_keys":
            keys = rule.get("keys")
            if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
                error("invalid rule '%s': require_keys rule requires a 'keys' array of strings" % name)
        elif t == "validate_type":
            if not isinstance(rule.get("key"), str) or not rule.get("key"):
                error("invalid rule '%s': validate_type rule requires a 'key' string field" % name)
            if rule.get("expected_type") not in TYPE_NAMES:
                error("invalid rule '%s': validate_type 'expected_type' must be one of: %s"
                      % (name, ", ".join(TYPE_NAMES)))
        elif t == "validate_value":
            if not isinstance(rule.get("key"), str) or not rule.get("key"):
                error("invalid rule '%s': validate_value rule requires a 'key' string field" % name)
            c = rule.get("constraint")
            if not isinstance(c, dict):
                error("invalid rule '%s': validate_value rule requires a 'constraint' object" % name)
            if "enum" in c and not isinstance(c["enum"], list):
                error("invalid rule '%s': enum constraint must be an array" % name)
            for f in ("min", "max", "length_min", "length_max"):
                if f in c and not _is_number(c[f]):
                    error("invalid rule '%s': %s constraint must be a number" % (name, f))
            if "pattern" in c:
                if not isinstance(c["pattern"], str):
                    error("invalid rule '%s': pattern constraint must be a regex string" % name)
                try:
                    re.compile(c["pattern"])
                except re.error as e:
                    error("invalid rule '%s': invalid regex in pattern constraint: %s" % (name, e))
        elif t == "unique_array_values":
            for f in ("array_path", "field"):
                if not isinstance(rule.get(f), str) or not rule.get(f):
                    error("invalid rule '%s': unique_array_values rule requires a '%s' string field"
                          % (name, f))


def _check_require_keys(data, rule):
    errs = []
    for key in rule.get("keys") or []:
        tokens = parse_path(key)
        if len(tokens) > 1 and any(t[0] != "key" for t in tokens[:-1]) and tokens[-1][0] == "key":
            # Array pattern: check the final key in every matched parent element.
            parent_path = key[:key.rfind(".")] if "." in key else None
            parents = match_concrete(data, parent_path) if parent_path else []
            if not parents:
                errs.append("missing required key: %s" % key)
                continue
            last = tokens[-1][1]
            for p, node in parents:
                ok, _ = _lookup(node, last) if isinstance(node, Mapping) else (False, None)
                if not ok:
                    errs.append("missing required key: %s.%s" % (p, last))
        elif not match_concrete(data, key):
            errs.append("missing required key: %s" % key)
    return errs


def _check_type(data, rule):
    errs = []
    expected = rule.get("expected_type")
    for p, v in match_concrete(data, rule.get("key", "")):
        got = json_type_name(v)
        if got != expected:
            errs.append("expected type %s at key '%s', got %s" % (expected, p, got))
    return errs


def _check_value(data, rule):
    errs = []
    c = rule.get("constraint") or {}
    for p, raw in match_concrete(data, rule.get("key", "")):
        v = to_plain(raw)
        if "enum" in c:
            if not any(_strict_equal(v, e) for e in c["enum"]):
                errs.append("value %s at key '%s' not in allowed values: [%s]"
                            % (_fmt_quoted(v), p, ", ".join(value_to_str(e) for e in c["enum"])))
        if _is_number(v):
            if "min" in c and v < c["min"]:
                errs.append("value %s at key '%s' is less than min: %s"
                            % (value_to_str(v), p, value_to_str(c["min"])))
            if "max" in c and v > c["max"]:
                errs.append("value %s at key '%s' exceeds max: %s"
                            % (value_to_str(v), p, value_to_str(c["max"])))
        if "pattern" in c:
            s = value_to_str(v)
            if re.search(c["pattern"], s) is None:
                errs.append("value '%s' at key '%s' does not match pattern: %s"
                            % (s, p, c["pattern"]))
        if isinstance(v, (str, list)):
            n = len(v)
            if "length_min" in c and n < c["length_min"]:
                errs.append("value at key '%s' length %d is less than min length: %s"
                            % (p, n, value_to_str(c["length_min"])))
            if "length_max" in c and n > c["length_max"]:
                errs.append("value at key '%s' length %d exceeds max length: %s"
                            % (p, n, value_to_str(c["length_max"])))
    return errs


def _check_unique(data, rule):
    errs = []
    field = rule.get("field", "")
    for p, arr in match_concrete(data, rule.get("array_path", "")):
        if not isinstance(arr, list) or not arr:
            continue
        seen = []
        dups = []
        for elem in arr:
            if not isinstance(elem, (Mapping, list)):
                continue
            found = match_concrete(elem, field)
            if not found:
                continue
            val = to_plain(found[0][1])
            norm = _strict_norm(val)
            if norm in seen:
                if norm not in [d[0] for d in dups]:
                    dups.append((norm, val))
            else:
                seen.append(norm)
        if dups:
            errs.append("duplicate values for field '%s' in array at '%s': %s"
                        % (field, p, ", ".join(value_to_str(d[1]) for d in dups)))
    return errs


VALIDATORS = {
    "require_keys": _check_require_keys,
    "validate_type": _check_type,
    "validate_value": _check_value,
    "unique_array_values": _check_unique,
}


def run_validation(validation_rules, resolved):
    events = []
    for rel, _full, _handler, data, *_rest in resolved:
        for name, rule in validation_rules:
            fn = VALIDATORS.get(rule.get("type"))
            if fn is None:
                continue
            try:
                errs = fn(data, rule)
            except Exception:
                continue
            for msg in errs:
                events.append({"event": "validation_failed", "file": rel, "rule": name, "error": msg})
    return events


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def parse_args(argv):
    positional = []
    inheritance = None
    args = argv[1:]
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--inheritance":
            if i + 1 >= len(args):
                return None, None
            inheritance = args[i + 1]
            i += 2
            continue
        if a.startswith("--inheritance="):
            inheritance = a.split("=", 1)[1]
            i += 1
            continue
        positional.append(a)
        i += 1
    if len(positional) != 2:
        return None, None
    return positional, inheritance


def main(argv):
    positional, inheritance_path = parse_args(argv)
    if positional is None:
        sys.stderr.write("Usage: python migrate.py rules.json /path/to/configs "
                         "[--inheritance inheritance.json]\n")
        sys.exit(1)
    rules_path, target = positional

    if not os.path.isfile(rules_path):
        error("rules file not found: %s" % rules_path)
    try:
        with open(rules_path, "r", encoding="utf-8") as f:
            rules = json.load(f)
    except Exception:
        error("invalid rules file: %s" % rules_path)
    if not isinstance(rules, dict):
        error("invalid rules file: %s" % rules_path)

    problem = validate_rules(rules)
    if problem is not None:
        error("invalid rule '%s': %s" % problem)
    validate_file_rules(rules)
    validate_validation_rules(rules)

    patterns = None
    if inheritance_path is not None:
        patterns = load_inheritance_config(inheritance_path)

    if not os.path.isdir(target):
        error("target directory not found: %s" % target)

    ordered = sorted(rules.items(), key=lambda kv: kv[0])
    content_rules = [(n, r) for n, r in ordered
                     if isinstance(r, dict) and not is_file_rule(r) and not is_validation_rule(r)]
    validation_rules = [(n, r) for n, r in ordered if is_validation_rule(r)]
    file_rules = [(n, r) for n, r in ordered
                  if is_file_rule(r) and r.get("type") in FILE_RULE_TYPES]

    # Parse everything first so a broken file aborts before any writes.
    parsed = []
    for rel, full, ext in collect_files(target):
        handler = HANDLERS[ext]()
        try:
            with open(full, "r", encoding="utf-8") as f:
                text = f.read()
            data = handler.load(text)
        except (ParseError, UnicodeDecodeError, OSError):
            error("failed to parse %s" % os.path.join(target, rel))
        parsed.append((rel, full, handler, data))

    # Resolve inheritance (from original on-disk contents) before any writes.
    resolved = []
    inh = Inheritance(patterns, target, keep_directive=bool(file_rules)) if patterns else None
    for rel, full, handler, data in parsed:
        initial = snapshot(data)
        inherited = False
        if inh is not None:
            inherited = inh.resolve(full, data, handler)
        resolved.append((rel, full, handler, data, initial, inherited))

    # Validation phase: check merged configs before any transformation.
    if validation_rules:
        failures = run_validation(validation_rules, resolved)
        if failures:
            for ev in failures:
                sys.stdout.write(json.dumps(ev) + "\n")
            sys.stdout.flush()
            sys.exit(1)

    # Phase 2: content transformations (computed in memory).
    records = []
    content_events = []
    pending_writes = []
    for rel, full, handler, data, initial, inherited in resolved:
        records.append({"orig": rel, "cur": rel, "handler": handler, "data": data})
        applied = []
        for name, rule in content_rules:
            if rule.get("type") == "merge_data":
                g = rule.get("glob")
                if g is not None and not glob_match(str(g), rel):
                    continue
            before = snapshot(data)
            try:
                apply_rule(data, rule, handler)
            except Exception:
                continue
            if snapshot(data) != before:
                applied.append(name)
        if snapshot(data) == initial:
            continue
        out = handler.dump(data)
        if inherited and isinstance(handler, TomlHandler):
            out = _toml_fix_spacing(out)
        pending_writes.append((full, out))
        content_events.append({"event": "file_updated", "file": rel, "rules_applied": applied})

    # Phase 3: plan relocations and validate collisions before touching disk.
    plan = []
    if file_rules:
        occupied, dirs = set(), set()
        for root, dnames, fnames in os.walk(target):
            for dn in dnames:
                dirs.add(os.path.relpath(os.path.join(root, dn), target).replace(os.sep, "/"))
            for fn in fnames:
                occupied.add(os.path.relpath(os.path.join(root, fn), target).replace(os.sep, "/"))
        plan = plan_relocations(file_rules, records, occupied, dirs)

    for full, out in pending_writes:
        with open(full, "w", encoding="utf-8") as f:
            f.write(out)
    for ev in content_events:
        sys.stdout.write(json.dumps(ev) + "\n")
    sys.stdout.flush()

    if not plan:
        return
    for ev in execute_relocations(target, plan):
        sys.stdout.write(json.dumps(ev) + "\n")
    sys.stdout.flush()

    ref_patterns = patterns if patterns else DEFAULT_REF_PATTERNS
    for ev in update_inheritance_refs(target, records, ref_patterns):
        sys.stdout.write(json.dumps(ev) + "\n")
    sys.stdout.flush()

if __name__ == "__main__":
    main(sys.argv)
