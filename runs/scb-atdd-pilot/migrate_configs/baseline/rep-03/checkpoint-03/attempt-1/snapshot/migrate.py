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
    def __init__(self, patterns, target):
        self.patterns = patterns
        self.target = target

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

    patterns = None
    if inheritance_path is not None:
        patterns = load_inheritance_config(inheritance_path)

    if not os.path.isdir(target):
        error("target directory not found: %s" % target)

    ordered = sorted(rules.items(), key=lambda kv: kv[0])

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
    inh = Inheritance(patterns, target) if patterns else None
    for rel, full, handler, data in parsed:
        initial = snapshot(data)
        inherited = False
        if inh is not None:
            inherited = inh.resolve(full, data, handler)
        resolved.append((rel, full, handler, data, initial, inherited))

    for rel, full, handler, data, initial, inherited in resolved:
        applied = []
        for name, rule in ordered:
            if not isinstance(rule, dict):
                continue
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
        with open(full, "w", encoding="utf-8") as f:
            f.write(out)
        sys.stdout.write(json.dumps({
            "event": "file_updated",
            "file": rel,
            "rules_applied": applied,
        }) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main(sys.argv)
