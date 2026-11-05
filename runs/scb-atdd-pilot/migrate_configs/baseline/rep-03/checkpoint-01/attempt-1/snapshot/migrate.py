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


def rule_replace_value(data, rule):
    parts = split_path(rule.get("key", ""))
    parent = get_parent(data, parts)
    if parent is None or parts[-1] not in parent:
        return
    parent[parts[-1]] = copy.deepcopy(rule.get("value"))


def rule_rename_key(data, rule):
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
        parent = old_parent
        keys = list(parent.keys())
        pos = keys.index(old[-1])
        value = parent[old[-1]]
        if CommentedMap is not None and isinstance(parent, CommentedMap):
            del parent[old[-1]]
            if new[-1] in parent:
                del parent[new[-1]]
                keys = list(parent.keys())
                pos = min(pos, len(keys))
            parent.insert(pos, new[-1], value)
        elif type(parent) is dict:
            items = [(k, v) for k, v in parent.items()]
            parent.clear()
            for k, v in items:
                if k == old[-1]:
                    parent[new[-1]] = value
                elif k == new[-1]:
                    continue
                else:
                    parent[k] = v
        else:
            del parent[old[-1]]
            if new[-1] in parent:
                del parent[new[-1]]
            parent[new[-1]] = value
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


RULES = {
    "replace_value": rule_replace_value,
    "rename_key": rule_rename_key,
    "merge_data": rule_merge_data,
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


def main(argv):
    if len(argv) != 3:
        sys.stderr.write("Usage: python migrate.py rules.json /path/to/configs\n")
        sys.exit(1)
    rules_path, target = argv[1], argv[2]

    if not os.path.isfile(rules_path):
        error("rules file not found: %s" % rules_path)
    try:
        with open(rules_path, "r", encoding="utf-8") as f:
            rules = json.load(f)
    except Exception:
        error("invalid rules file: %s" % rules_path)
    if not isinstance(rules, dict):
        error("invalid rules file: %s" % rules_path)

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

    for rel, full, handler, data in parsed:
        applied = []
        initial = snapshot(data)
        for name, rule in ordered:
            if not isinstance(rule, dict):
                continue
            if rule.get("type") == "merge_data":
                g = rule.get("glob")
                if g is None or not glob_match(str(g), rel):
                    continue
            before = snapshot(data)
            try:
                apply_rule(data, rule, handler)
            except Exception:
                continue
            if snapshot(data) != before:
                applied.append(name)
        if not applied or snapshot(data) == initial:
            continue
        out = handler.dump(data)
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
