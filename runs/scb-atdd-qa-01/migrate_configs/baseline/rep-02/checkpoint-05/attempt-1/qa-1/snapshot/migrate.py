#!/usr/bin/env python3
"""Apply transformation rules to a directory tree of config files."""

import copy
import io
import json
import os
import re
import sys

SUPPORTED_EXTS = {".json": "json", ".yaml": "yaml", ".yml": "yaml", ".toml": "toml", ".ini": "ini"}


class ParseError(Exception):
    pass


# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------

def is_mapping(obj):
    if isinstance(obj, dict):
        return True
    try:
        import tomlkit.items
        import tomlkit.container
        if isinstance(obj, (tomlkit.items.Table, tomlkit.items.InlineTable,
                            tomlkit.container.Container, tomlkit.container.OutOfOrderTableProxy)):
            return True
    except Exception:
        pass
    return False


def strict_equal(a, b):
    if is_mapping(a) and is_mapping(b):
        if set(a.keys()) != set(b.keys()):
            return False
        return all(strict_equal(a[k], b[k]) for k in a.keys())
    if is_mapping(a) or is_mapping(b):
        return False
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(strict_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, (list, tuple)) or isinstance(b, (list, tuple)):
        return False
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and bool(a) == bool(b)
    num = (int, float)
    if isinstance(a, num) and isinstance(b, num):
        if isinstance(a, float) != isinstance(b, float):
            return False
        return a == b
    if isinstance(a, str) and isinstance(b, str):
        return str(a) == str(b)
    if type(a) is not type(b) and not (isinstance(a, type(b)) or isinstance(b, type(a))):
        return False
    return a == b


def resolve_key(mapping, parts):
    """Find a key in mapping matching a prefix of parts.

    Returns (key, remaining_parts) or (None, None). Exact single segment
    is tried first, then progressively longer dotted keys (for keys that
    literally contain dots).
    """
    if not is_mapping(mapping):
        return None, None
    for n in range(1, len(parts) + 1):
        candidate = ".".join(parts[:n])
        if candidate in mapping:
            return candidate, parts[n:]
    return None, None


def find_parent(root, path):
    """Return (parent_mapping, key) for an existing dotted path, else (None, None)."""
    parts = path.split(".")
    cur = root
    while True:
        key, rest = resolve_key(cur, parts)
        if key is None:
            return None, None
        if not rest:
            return cur, key
        cur = cur[key]
        parts = rest


def ensure_parent(root, path):
    """Return (parent_mapping, key) for path, creating intermediate mappings."""
    parts = path.split(".")
    cur = root
    while len(parts) > 1:
        key, rest = resolve_key(cur, parts[:-1])
        if key is not None:
            nxt = cur[key]
            if not is_mapping(nxt):
                return None, None
            cur = nxt
            parts = rest + [parts[-1]]
            continue
        if not is_mapping(cur):
            return None, None
        cur[parts[0]] = {}
        cur = cur[parts[0]]
        parts = parts[1:]
    if not is_mapping(cur):
        return None, None
    return cur, parts[0]


# ---------------------------------------------------------------------------
# Glob matching (supports ** for zero or more directories)
# ---------------------------------------------------------------------------

class GlobError(Exception):
    pass


def validate_glob(pattern):
    """Raise GlobError for malformed glob patterns (unbalanced braces/brackets)."""
    depth = 0
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "\\":
            i += 2
            continue
        if c == "[":
            j = i + 1
            if j < n and pattern[j] in "!^":
                j += 1
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                j += 1
            if j >= n:
                raise GlobError(pattern)
            i = j + 1
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            if depth == 0:
                raise GlobError(pattern)
            depth -= 1
        i += 1
    if depth != 0:
        raise GlobError(pattern)


def glob_to_regex(pattern):
    i, n = 0, len(pattern)
    out = []
    brace = 0
    while i < n:
        c = pattern[i]
        if c == "{":
            out.append("(?:")
            brace += 1
            i += 1
            continue
        if c == "}" and brace:
            out.append(")")
            brace -= 1
            i += 1
            continue
        if c == "," and brace:
            out.append("|")
            i += 1
            continue
        if c == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                # '**'
                j = i + 2
                at_seg_start = i == 0 or pattern[i - 1] == "/"
                if at_seg_start and j < n and pattern[j] == "/":
                    out.append("(?:.*/)?")
                    i = j + 1
                    continue
                if at_seg_start and j == n:
                    out.append(".*")
                    i = j
                    continue
                out.append(".*")
                i = j
                continue
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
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
                i += 1
            else:
                stuff = pattern[i + 1:j]
                if stuff and stuff[0] in "!^":
                    stuff = "^" + stuff[1:]
                stuff = stuff.replace("\\", "\\\\")
                out.append("[" + stuff + "]")
                i = j + 1
        else:
            out.append(re.escape(c))
            i += 1
    if brace:
        raise GlobError(pattern)
    return re.compile("^" + "".join(out) + "$", re.DOTALL)


def glob_match(pattern, relpath):
    pattern = pattern.replace("\\", "/")
    while pattern.startswith("./"):
        pattern = pattern[2:]
    try:
        return glob_to_regex(pattern).match(relpath) is not None
    except (GlobError, re.error):
        return False


# ---------------------------------------------------------------------------
# Format handlers
# ---------------------------------------------------------------------------

class Handler:
    """Base handler: load text -> data, data -> text, value conversion."""

    def convert(self, value):
        return value

    def merge_into(self, target, data):
        """Deep merge data into target mapping. Returns True if changed."""
        changed = False
        for k, v in data.items():
            if is_mapping(v):
                if k in target and is_mapping(target[k]):
                    if self.merge_into(target[k], v):
                        changed = True
                    continue
                new = self.new_mapping()
                self.merge_into(new, v)
                if k in target and strict_equal(target[k], new):
                    continue
                target[k] = new
                changed = True
            else:
                cv = self.convert(v)
                if cv is _SKIP:
                    continue
                if k in target and strict_equal(target[k], cv):
                    continue
                target[k] = cv
                changed = True
        return changed

    def new_mapping(self):
        return {}

    def set_value(self, parent, key, value):
        """Replace existing parent[key] with value. Returns True if changed."""
        if is_mapping(value):
            new = self.new_mapping()
            self.merge_into(new, value)
            value = new
        else:
            value = self.convert(value)
            if value is _SKIP:
                return False
        if strict_equal(parent[key], value):
            return False
        parent[key] = value
        return True

    def rename_in_place(self, parent, old, new):
        items = list(parent.items())
        for k, _ in items:
            del parent[k]
        for k, v in items:
            if k == new:
                continue
            parent[new if k == old else k] = v


_SKIP = object()


class JsonHandler(Handler):
    def load(self, text):
        if not text.strip():
            self.indent = 2
            self.compact = False
            self.trailing_newline = True
            return {}
        try:
            data = json.loads(text)
        except Exception as e:
            raise ParseError(str(e))
        self.indent = self._detect_indent(text)
        self.compact = "\n" not in text.strip()
        self.trailing_newline = text.endswith("\n")
        return data

    @staticmethod
    def _detect_indent(text):
        for line in text.splitlines()[1:]:
            stripped = line.lstrip(" \t")
            if not stripped:
                continue
            ws = line[: len(line) - len(stripped)]
            if ws:
                return "\t" * len(ws) if ws[0] == "\t" else len(ws)
            break
        return 2

    def dump(self, data):
        if self.compact:
            out = json.dumps(data, ensure_ascii=False)
        else:
            out = json.dumps(data, indent=self.indent, ensure_ascii=False)
        if self.trailing_newline:
            out += "\n"
        return out


class YamlHandler(Handler):
    def __init__(self):
        from ruamel.yaml import YAML
        self.yaml = YAML(typ="rt")
        self.yaml.preserve_quotes = True
        self.yaml.width = 4096
        self.yaml.allow_duplicate_keys = True

    def load(self, text):
        from ruamel.yaml.util import load_yaml_guess_indent
        try:
            data = self.yaml.load(text)
        except Exception as e:
            raise ParseError(str(e))
        if data is None and not any(
                l.strip() and not l.strip().startswith("#") and l.strip() not in ("---", "...")
                for l in text.splitlines()):
            data = self.new_mapping()
        try:
            _, ind, bsi = load_yaml_guess_indent(text)
        except Exception:
            ind, bsi = None, None
        mapping_indent = self._detect_mapping_indent(text) or 2
        seq_indent, offset = self._detect_seq_indent(text, mapping_indent)
        self.yaml.indent(mapping=mapping_indent, sequence=seq_indent, offset=offset)
        self.explicit_start = text.lstrip().startswith("---")
        if self.explicit_start:
            self.yaml.explicit_start = True
        return data

    @staticmethod
    def _detect_mapping_indent(text):
        lines = [l for l in text.splitlines() if l.strip() and not l.lstrip().startswith("#")]
        for i, line in enumerate(lines[:-1]):
            s = line.strip()
            if s.endswith(":") and not s.startswith("- "):
                cur = len(line) - len(line.lstrip(" "))
                nxt_line = lines[i + 1]
                nxt = len(nxt_line) - len(nxt_line.lstrip(" "))
                if nxt > cur and not nxt_line.lstrip().startswith("-"):
                    return nxt - cur
        return None

    @staticmethod
    def _detect_seq_indent(text, mapping_indent):
        lines = [l for l in text.splitlines() if l.strip() and not l.lstrip().startswith("#")]
        for i, line in enumerate(lines[:-1]):
            s = line.strip()
            if s.endswith(":"):
                cur = len(line) - len(line.lstrip(" "))
                nxt_line = lines[i + 1]
                if nxt_line.lstrip().startswith("- ") or nxt_line.strip() == "-":
                    nxt = len(nxt_line) - len(nxt_line.lstrip(" "))
                    offset = max(nxt - cur, 0)
                    return max(offset + 2, mapping_indent), offset
        return mapping_indent, max(mapping_indent - 2, 0)

    def new_mapping(self):
        from ruamel.yaml.comments import CommentedMap
        return CommentedMap()

    def convert(self, value):
        if isinstance(value, list):
            from ruamel.yaml.comments import CommentedSeq
            seq = CommentedSeq()
            for v in value:
                if isinstance(v, dict):
                    m = self.new_mapping()
                    self.merge_into(m, v)
                    seq.append(m)
                else:
                    seq.append(self.convert(v))
            return seq
        return value

    def rename_in_place(self, parent, old, new):
        if hasattr(parent, "insert"):
            keys = list(parent.keys())
            pos = keys.index(old)
            value = parent[old]
            if new in parent:
                del parent[new]
                keys = list(parent.keys())
                pos = keys.index(old)
            # carry over comments attached to the old key
            comment = None
            ca = getattr(parent, "ca", None)
            if ca is not None and old in ca.items:
                comment = ca.items.pop(old)
            del parent[old]
            parent.insert(pos, new, value)
            if comment is not None:
                ca.items[new] = comment
        else:
            Handler.rename_in_place(self, parent, old, new)

    def dump(self, data):
        buf = io.StringIO()
        self.yaml.dump(data, buf)
        return buf.getvalue()


class TomlHandler(Handler):
    def load(self, text):
        import tomlkit
        try:
            return tomlkit.parse(text)
        except Exception as e:
            raise ParseError(str(e))

    def dump(self, data):
        import tomlkit
        return tomlkit.dumps(data)

    def new_mapping(self):
        import tomlkit
        return tomlkit.table()

    def convert(self, value):
        if value is None:
            return _SKIP
        if isinstance(value, list):
            return [self._convert_nested(v) for v in value if v is not None]
        return value

    def _convert_nested(self, v):
        if isinstance(v, dict):
            import tomlkit
            t = tomlkit.inline_table()
            for k, x in v.items():
                if x is None:
                    continue
                t[k] = self._convert_nested(x)
            return t
        if isinstance(v, list):
            return [self._convert_nested(x) for x in v if x is not None]
        return v

    def merge_into(self, target, data):
        try:
            import tomlkit.items
            if isinstance(target, tomlkit.items.InlineTable):
                # keep nested mappings inline inside inline tables
                changed = False
                for k, v in data.items():
                    if isinstance(v, dict) and k in target and is_mapping(target[k]):
                        changed = self.merge_into(target[k], v) or changed
                        continue
                    cv = self._convert_nested(v) if v is not None else _SKIP
                    if cv is _SKIP or (k in target and strict_equal(target[k], cv)):
                        continue
                    target[k] = cv
                    changed = True
                return changed
        except ImportError:
            pass
        return Handler.merge_into(self, target, data)

    def rename_in_place(self, parent, old, new):
        if new in parent:
            del parent[new]
        container = parent
        body = getattr(parent, "value", None)
        if body is not None and hasattr(body, "_insert_at"):
            container = body
        if hasattr(container, "_insert_at") and hasattr(container, "_map"):
            try:
                keys = list(container.keys())
                pos = keys.index(old)
                value = container.item(old) if hasattr(container, "item") else container[old]
                idx = container._map[_toml_key(container, old)]
                if isinstance(idx, tuple):
                    raise ValueError("ambiguous")
                del container[old]
                if pos >= len(container):
                    container[new] = value
                else:
                    container._insert_at(idx, new, value)
                return
            except Exception:
                pass
        value = parent[old]
        del parent[old]
        parent[new] = value


def _toml_key(container, name):
    for k in container._map:
        if getattr(k, "key", k) == name:
            return k
    raise KeyError(name)


# ---------------------------------------------------------------------------
# INI (custom, format-preserving)
# ---------------------------------------------------------------------------

class IniHandler(Handler):
    SECTION_RE = re.compile(r"^\s*\[([^\]]+)\]\s*(?:[#;].*)?$")
    KV_RE = re.compile(r"^(\s*)([^=:\s][^=:]*?)(\s*[=:]\s*)(.*)$")

    def load(self, text):
        self.trailing_newline = text.endswith("\n") or text == ""
        lines = text.splitlines()
        # structure: list of sections; section 0 is root (name None)
        root = {"name": None, "header": None, "items": [], "trailing": []}
        sections = [root]
        cur = root
        pending = []
        last_item = None
        seen = set()
        for line in lines:
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or stripped.startswith(";"):
                pending.append(line)
                last_item = None if not stripped else last_item
                continue
            m = self.SECTION_RE.match(line)
            if m:
                cur["trailing"] = pending
                pending = []
                name = m.group(1).strip()
                if name in seen:
                    raise ParseError("duplicate section %s" % name)
                seen.add(name)
                cur = {"name": name, "header": line, "items": [], "trailing": []}
                sections.append(cur)
                last_item = None
                continue
            if line[:1] in (" ", "\t") and last_item is not None and not pending:
                last_item["raw"].append(line)
                last_item["value"] += "\n" + stripped
                continue
            m = self.KV_RE.match(line)
            if m:
                key = m.group(2).strip()
                item = {"key": key, "sep": m.group(3), "indent": m.group(1),
                        "value": m.group(4).strip(), "raw": [line], "leading": pending}
                pending = []
                cur["items"].append(item)
                last_item = item
                continue
            # key without value
            if not self.SECTION_RE.match(line) and "[" not in stripped[:1]:
                item = {"key": stripped, "sep": None, "indent": "", "value": None,
                        "raw": [line], "leading": pending}
                pending = []
                cur["items"].append(item)
                last_item = item
                continue
            raise ParseError("invalid line: %s" % line)
        cur["trailing"] = pending
        self.sections = sections

        data = {}
        for item in root["items"]:
            data[item["key"]] = item["value"]
        for sec in sections[1:]:
            d = {}
            for item in sec["items"]:
                d[item["key"]] = item["value"]
            data[sec["name"]] = d
        self.original = copy.deepcopy(data)
        return data

    def _default_sep(self):
        for sec in self.sections:
            for item in sec["items"]:
                if item["sep"]:
                    return item["sep"]
        return " = "

    def convert(self, value):
        if isinstance(value, bool):
            return "true" if value else "false"
        if value is None:
            return ""
        if isinstance(value, (int, float)):
            return str(value)
        if isinstance(value, str):
            return value
        return str(value)

    def merge_into(self, target, data, depth=0):
        changed = False
        for k, v in data.items():
            if isinstance(v, dict) and depth == 0:
                if k in target and isinstance(target[k], dict):
                    changed = self.merge_into(target[k], v, depth + 1) or changed
                    continue
                new = {}
                self.merge_into(new, v, depth + 1)
                if k in target and strict_equal(target[k], new):
                    continue
                target[k] = new
                changed = True
            else:
                cv = self.convert(v)
                if k in target and strict_equal(target[k], cv):
                    continue
                target[k] = cv
                changed = True
        return changed

    def set_value(self, parent, key, value):
        if isinstance(value, dict) and parent is self._root_data:
            new = {}
            self.merge_into(new, value, 1)
            value = new
        else:
            value = self.convert(value)
        if strict_equal(parent[key], value):
            return False
        parent[key] = value
        return True

    def render_item(self, key, value, template=None):
        sep = (template or {}).get("sep") or self._default_sep()
        indent = (template or {}).get("indent", "")
        if value is None:
            return [indent + key]
        vlines = value.split("\n")
        out = [indent + key + sep + vlines[0]]
        for extra in vlines[1:]:
            out.append("    " + extra)
        if not vlines[0]:
            out[0] = out[0].rstrip()
        return out

    def dump(self, data):
        orig_secs = {s["name"]: s for s in self.sections[1:]}
        root = self.sections[0]
        out = []

        def emit_items(sec, values, orig_values):
            orig_items = {it["key"]: it for it in sec["items"]} if sec else {}
            for k, v in values.items():
                it = orig_items.get(k)
                if it is not None:
                    out.extend(it["leading"])
                    if k in orig_values and orig_values[k] == v:
                        out.extend(it["raw"])
                    else:
                        out.extend(self.render_item(k, v, it))
                else:
                    out.extend(self.render_item(k, v))

        root_values = {k: v for k, v in data.items() if not isinstance(v, dict)}
        root_orig = {k: v for k, v in self.original.items() if not isinstance(v, dict)}
        emit_items(root, root_values, root_orig)
        out.extend(root["trailing"])

        for name, values in data.items():
            if not isinstance(values, dict):
                continue
            sec = orig_secs.get(name)
            orig_values = self.original.get(name) if isinstance(self.original.get(name), dict) else {}
            if sec is not None:
                out.append(sec["header"])
                emit_items(sec, values, orig_values)
                out.extend(sec["trailing"])
            else:
                if out and out[-1].strip():
                    out.append("")
                out.append("[%s]" % name)
                emit_items(None, values, {})
        text = "\n".join(out)
        if self.trailing_newline and out:
            text += "\n"
        return text


HANDLERS = {"json": JsonHandler, "yaml": YamlHandler, "toml": TomlHandler, "ini": IniHandler}


# ---------------------------------------------------------------------------
# Rule application
# ---------------------------------------------------------------------------

def apply_replace_value(handler, data, rule):
    key = rule.get("key")
    if not isinstance(key, str) or not key:
        return False
    changed = False
    for parent, k in resolve_all(data, key):
        if handler.set_value(parent, k, copy.deepcopy(rule.get("value"))):
            changed = True
    return changed


def apply_rename_key(handler, data, rule):
    old, new = rule.get("old_key"), rule.get("new_key")
    if not isinstance(old, str) or not isinstance(new, str) or not old or not new:
        return False
    parent, k = find_parent(data, old)
    if parent is None:
        return False
    if old == new:
        return False
    old_parts = old.split(".")
    new_parts = new.split(".")
    # same parent, plain key rename -> preserve position
    if len(old_parts) == len(new_parts) and old_parts[:-1] == new_parts[:-1] and k == old_parts[-1]:
        new_key = new_parts[-1]
        if new_key == k:
            return False
        handler.rename_in_place(parent, k, new_key)
        return True
    # moving to a different location
    if new == old or new.startswith(old + "."):
        return False
    value = parent[k]
    del parent[k]
    nparent, nk = ensure_parent(data, new)
    if nparent is None:
        parent[k] = value  # restore (position may change, but nothing better)
        return False
    nparent[nk] = value
    return True


def apply_merge_data(handler, data, rule, relpath):
    pattern = rule.get("glob")
    if pattern is not None and not glob_match(pattern, relpath):
        return False
    payload = rule.get("data")
    if not isinstance(payload, dict) or not is_mapping(data):
        return False
    return handler.merge_into(data, payload)


def is_sequence(obj):
    from collections.abc import MutableSequence
    return isinstance(obj, (list, MutableSequence)) and not isinstance(obj, (str, bytes))


# ---------------------------------------------------------------------------
# Path parsing with array selectors
# ---------------------------------------------------------------------------

_SELECTORS_RE = re.compile(r"((?:\[[^\[\]]*\])+)$")
_SINGLE_SEL_RE = re.compile(r"\[([^\[\]]*)\]")


def parse_filter_value(raw):
    if raw == "true":
        return True
    if raw == "false":
        return False
    if raw == "null":
        return None
    if re.fullmatch(r"-?\d+", raw):
        return int(raw)
    if re.fullmatch(r"-?(?:\d+\.\d*|\.\d+)(?:[eE][-+]?\d+)?|-?\d+[eE][-+]?\d+", raw):
        try:
            return float(raw)
        except ValueError:
            pass
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        return raw[1:-1]
    return raw


def parse_selector(text):
    text = text.strip()
    if text == "*":
        return ("wild",)
    if re.fullmatch(r"-?\d+", text):
        return ("index", int(text))
    if text.startswith("?"):
        conds = []
        for part in text[1:].split("&"):
            if "=" not in part:
                return None
            k, v = part.split("=", 1)
            k = k.strip()
            if not k:
                return None
            v = v.strip()
            conds.append((k, v, parse_filter_value(v)))
        if not conds:
            return None
        return ("filter", conds)
    return None


def split_path(path):
    """Split on dots that are not inside brackets."""
    parts, buf, depth = [], [], 0
    for c in path:
        if c == "[":
            depth += 1
        elif c == "]" and depth:
            depth -= 1
        if c == "." and depth == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(c)
    parts.append("".join(buf))
    return parts


def parse_path(path):
    """Return list of (name, [selectors])."""
    segs = []
    for raw in split_path(path):
        m = _SELECTORS_RE.search(raw)
        if m:
            sels = [parse_selector(s) for s in _SINGLE_SEL_RE.findall(m.group(1))]
            if all(s is not None for s in sels):
                segs.append((raw[:m.start()], sels))
                continue
        segs.append((raw, []))
    return segs


def filter_matches(elem, conds):
    if not is_mapping(elem):
        return False
    for key, raw, parsed in conds:
        parent, k = find_parent(elem, key)
        if parent is None:
            return False
        actual = to_plain(parent[k])
        if strict_equal(actual, parsed):
            continue
        if isinstance(actual, str) and actual == raw:
            continue
        if (isinstance(actual, (int, float)) and not isinstance(actual, bool)
                and isinstance(parsed, (int, float)) and not isinstance(parsed, bool)
                and actual == parsed):
            continue
        return False
    return True


def select_indices(seq, sel):
    if not is_sequence(seq):
        return []
    if sel[0] == "wild":
        return list(range(len(seq)))
    if sel[0] == "index":
        idx = sel[1]
        return [idx] if 0 <= idx < len(seq) else []
    if sel[0] == "filter":
        return [i for i in range(len(seq)) if filter_matches(seq[i], sel[1])]
    return []


def apply_selectors(pairs, sels):
    for sel in sels:
        nxt = []
        for c, k in pairs:
            v = c[k]
            for i in select_indices(v, sel):
                nxt.append((v, i))
        pairs = nxt
    return pairs


def self_selectors(node, sels):
    """Apply selectors directly to node (segment with empty name)."""
    pairs = [(node, i) for i in select_indices(node, sels[0])]
    return apply_selectors(pairs, sels[1:])


def resolve_all(root, path):
    """Resolve a (non-pattern) key path with array selectors to (container, key) pairs."""
    if not isinstance(path, str) or not path:
        return []
    segs = parse_path(path)
    results = []

    def walk(node, i):
        name, sels = segs[i]
        if name == "" and sels:
            pairs, nexti = self_selectors(node, sels), i + 1
        elif is_sequence(node):
            if not re.fullmatch(r"\d+", name):
                return
            idx = int(name)
            if idx >= len(node):
                return
            pairs, nexti = apply_selectors([(node, idx)], sels), i + 1
        elif is_mapping(node):
            pairs, nexti = None, None
            for n in range(1, len(segs) - i + 1):
                if n > 1 and segs[i + n - 2][1]:
                    break
                candidate = ".".join(s[0] for s in segs[i:i + n])
                if candidate in node:
                    pairs = apply_selectors([(node, candidate)], segs[i + n - 1][1])
                    nexti = i + n
                    break
            if pairs is None:
                return
        else:
            return
        if nexti == len(segs):
            results.extend(pairs)
        else:
            for c, k in pairs:
                walk(c[k], nexti)

    walk(root, 0)
    return results


def find_parent_ext(root, path):
    found = resolve_all(root, path)
    if not found:
        return None, None
    return found[0]


def to_plain(value):
    """Normalize library-specific scalar types to plain Python values."""
    if isinstance(value, bool):
        return bool(value)
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return float(value)
    if isinstance(value, str):
        return str(value)
    if is_mapping(value):
        return {str(k): to_plain(v) for k, v in value.items()}
    if is_sequence(value):
        return [to_plain(v) for v in value]
    return value


def value_to_text(value):
    v = to_plain(value)
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return "null"
    if isinstance(v, (int, float)):
        return str(v)
    try:
        return json.dumps(v, ensure_ascii=False)
    except Exception:
        return str(v)


_TEMPLATE_VAR_RE = re.compile(r"\$\{([^}]*)\}")


def substitute(template, variables):
    def repl(m):
        name = m.group(1)
        if name in variables:
            return variables[name]
        return m.group(0)
    return _TEMPLATE_VAR_RE.sub(repl, template)


def substitute_deep(value, variables):
    if isinstance(value, str):
        return substitute(value, variables)
    if isinstance(value, dict):
        return {substitute(k, variables) if isinstance(k, str) else k: substitute_deep(v, variables)
                for k, v in value.items()}
    if isinstance(value, list):
        return [substitute_deep(v, variables) for v in value]
    return value


_PATTERN_TOKEN_RE = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)|\*")


def compile_component(comp):
    """Return ("literal", text) or ("regex", compiled, varnames)."""
    if not _PATTERN_TOKEN_RE.search(comp):
        return ("literal", comp)
    out = []
    names = []
    pos = 0
    for m in _PATTERN_TOKEN_RE.finditer(comp):
        out.append(re.escape(comp[pos:m.start()]))
        if m.group(0) == "*":
            out.append(".*")
        else:
            name = m.group(1)
            if name in names:
                out.append("(?P=v_%s)" % name)
            else:
                names.append(name)
                out.append("(?P<v_%s>.*)" % name)
        pos = m.end()
    out.append(re.escape(comp[pos:]))
    return ("regex", re.compile("^" + "".join(out) + "$", re.DOTALL), names)


def match_component(comp, key, captures):
    """Return new captures dict if key matches compiled component, else None."""
    if comp[0] == "literal":
        return captures if key == comp[1] else None
    m = comp[1].match(key)
    if not m:
        return None
    new = dict(captures)
    for name in comp[2]:
        val = m.group("v_" + name)
        if name in new and new[name] != val:
            return None
        new[name] = val
    return new


def find_pattern_matches(data, pattern):
    segs = parse_path(pattern)
    comps = [(compile_component(name) if name else None, sels) for name, sels in segs]
    results = []

    def walk(node, i, captures):
        comp, sels = comps[i]
        last = i == len(comps) - 1
        matched = []
        if comp is None:
            if not sels:
                return
            matched = [(c, k, captures) for c, k in self_selectors(node, sels)]
        else:
            if is_mapping(node):
                entries = [(k, str(k)) for k in list(node.keys())]
            elif is_sequence(node):
                entries = [(idx, str(idx)) for idx in range(len(node))]
            else:
                return
            for key, text in entries:
                caps = match_component(comp, text, captures)
                if caps is None:
                    continue
                for c, k in apply_selectors([(node, key)], sels):
                    matched.append((c, k, caps))
        for c, k, caps in matched:
            if last:
                results.append((c, k, caps))
            else:
                walk(c[k], i + 1, caps)

    walk(data, 0, {})
    return results


def apply_pattern_replace(handler, data, rule):
    pattern = rule.get("key_pattern")
    if not isinstance(pattern, str) or not pattern:
        return False
    matches = find_pattern_matches(data, pattern)
    changed = False
    for parent, key, caps in matches:
        value = substitute_deep(copy.deepcopy(rule.get("value")), caps)
        try:
            if handler.set_value(parent, key, value):
                changed = True
        except Exception:
            continue
    return changed


def apply_template_string(handler, data, rule):
    targets = resolve_all(data, rule.get("key"))
    if not targets:
        return False
    values = {}
    for name, path in (rule.get("variables") or {}).items():
        vp, vk = find_parent_ext(data, path)
        if vp is None:
            return False
        values[name] = value_to_text(vp[vk])
    new_value = substitute(rule.get("template"), values)
    changed = False
    for parent, k in targets:
        if not isinstance(parent[k], str):
            continue
        if handler.set_value(parent, k, new_value):
            changed = True
    return changed


def check_condition(current, cond):
    cur = to_plain(current)
    if "current_value_equals" in cond:
        if not strict_equal(cur, cond["current_value_equals"]):
            return False
    if "current_value_not_equals" in cond:
        if strict_equal(cur, cond["current_value_not_equals"]):
            return False
    if "current_value_matches" in cond:
        if re.search(cond["current_value_matches"], str(cur)) is None:
            return False
    return True


def apply_conditional_replace(handler, data, rule):
    cond = rule.get("condition")
    if not isinstance(cond, dict):
        return False
    changed = False
    for parent, k in resolve_all(data, rule.get("key")):
        if not check_condition(parent[k], cond):
            continue
        if handler.set_value(parent, k, copy.deepcopy(rule.get("value"))):
            changed = True
    return changed


CONDITION_TYPES = ("current_value_equals", "current_value_not_equals", "current_value_matches")


def validate_rules(rules):
    for name in sorted(rules.keys()):
        rule = rules[name]
        if not isinstance(rule, dict):
            continue
        rtype = rule.get("type")
        if rtype == "pattern_replace":
            if "key_pattern" not in rule:
                return "rule '%s' (pattern_replace) is missing required field 'key_pattern'" % name
            if not isinstance(rule["key_pattern"], str) or not rule["key_pattern"]:
                return "rule '%s' (pattern_replace) field 'key_pattern' must be a non-empty string" % name
        elif rtype == "template_string":
            if "template" not in rule:
                return "rule '%s' (template_string) is missing required field 'template'" % name
            if not isinstance(rule["template"], str):
                return "rule '%s' (template_string) field 'template' must be a string" % name
            if "variables" not in rule:
                return "rule '%s' (template_string) is missing required field 'variables'" % name
            variables = rule["variables"]
            if not isinstance(variables, dict):
                return "rule '%s' (template_string) field 'variables' must be an object" % name
            for vname, path in variables.items():
                if not isinstance(path, str):
                    return ("rule '%s' (template_string) variable '%s' must be a string key path"
                            % (name, vname))
        elif rtype == "conditional_replace":
            if "condition" not in rule:
                return "rule '%s' (conditional_replace) is missing required field 'condition'" % name
            cond = rule["condition"]
            if not isinstance(cond, dict):
                return "rule '%s' (conditional_replace) field 'condition' must be an object" % name
            if not any(c in cond for c in CONDITION_TYPES):
                return ("rule '%s' (conditional_replace) condition must contain at least one of: %s"
                        % (name, ", ".join(CONDITION_TYPES)))
            if "current_value_matches" in cond:
                pat = cond["current_value_matches"]
                if not isinstance(pat, str):
                    return ("rule '%s' (conditional_replace) 'current_value_matches' must be a regex string"
                            % name)
                try:
                    re.compile(pat)
                except re.error as e:
                    return ("rule '%s' (conditional_replace) has invalid regex in "
                            "'current_value_matches': %s" % (name, e))
    return None


def apply_rule(handler, data, rule, relpath):
    if not isinstance(rule, dict):
        return False
    rtype = rule.get("type")
    if rtype == "replace_value":
        return apply_replace_value(handler, data, rule)
    if rtype == "rename_key":
        return apply_rename_key(handler, data, rule)
    if rtype == "merge_data":
        return apply_merge_data(handler, data, rule, relpath)
    if rtype == "pattern_replace":
        return apply_pattern_replace(handler, data, rule)
    if rtype == "template_string":
        return apply_template_string(handler, data, rule)
    if rtype == "conditional_replace":
        return apply_conditional_replace(handler, data, rule)
    return False


# ---------------------------------------------------------------------------
# Inheritance
# ---------------------------------------------------------------------------

INHERIT_FORMATS = {"yaml", "yml", "json", "toml", "ini"}


def load_inheritance_config(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        return None
    if not isinstance(cfg, dict):
        return None
    out = {}
    for ext, spec in cfg.items():
        if not isinstance(ext, str):
            return None
        e = ext.lower().lstrip(".")
        if e not in INHERIT_FORMATS:
            return None
        if not isinstance(spec, dict):
            return None
        pat = spec.get("pattern")
        if not isinstance(pat, str) or not pat.strip():
            return None
        out["yaml" if e == "yml" else e] = pat
    return out


def format_for_path(path, default):
    return SUPPORTED_EXTS.get(os.path.splitext(path)[1].lower(), default)


def find_chain(root, path):
    """Return list of (container, key) from root to the target, or None."""
    parts = path.split(".")
    cur = root
    chain = []
    while True:
        key, rest = resolve_key(cur, parts)
        if key is None:
            return None
        chain.append((cur, key))
        if not rest:
            return chain
        cur = cur[key]
        parts = rest


def remove_directive(chain):
    container, key = chain[-1]
    del container[key]
    for container, key in reversed(chain[:-1]):
        v = container[key]
        if is_mapping(v) and len(v) == 0:
            del container[key]
        else:
            break


def inherit_merge(handler, child, parent, depth=0):
    """Add parent values missing from child (child wins). parent is plain data."""
    for k, v in parent.items():
        if k in child:
            if isinstance(v, dict) and is_mapping(child[k]):
                inherit_merge(handler, child[k], v, depth + 1)
            continue
        if isinstance(v, dict):
            if isinstance(handler, IniHandler):
                if depth == 0:
                    new = {}
                    handler.merge_into(new, v, 1)
                    child[k] = new
                else:
                    child[k] = handler.convert(json.dumps(v))
                continue
            new = handler.new_mapping()
            handler.merge_into(new, v)
            child[k] = new
        else:
            cv = handler.convert(v)
            if cv is _SKIP:
                continue
            child[k] = cv


def fix_toml_spacing(doc):
    body = getattr(doc, "body", None)
    if body is None:
        return
    try:
        import tomlkit.items as ti
        for i, (key, item) in enumerate(body):
            if isinstance(item, (ti.Table, ti.AoT)):
                j = i - 1
                while j >= 0 and isinstance(body[j][1], ti.Null):
                    j -= 1
                if j >= 0:
                    pkey, prev = body[j]
                    if pkey is not None and not isinstance(prev, (ti.Table, ti.AoT)):
                        trivia = getattr(prev, "trivia", None)
                        if trivia is not None and not trivia.trail.endswith("\n\n"):
                            trivia.trail = (trivia.trail or "\n") + "\n"
                break
    except Exception:
        pass


class InheritanceError(Exception):
    pass


# Real paths of every config used as an inheritance parent during this run.
PARENT_FILES = None
# When file relocation rules are present, inheritance directives are kept so
# that references can be rewritten after files move.
KEEP_DIRECTIVE = False


TARGET_ROOT = None


def locate_parent(full, ref):
    """Find a referenced parent config: relative to the file, else to an ancestor dir in the target."""
    base = os.path.dirname(full)
    cand = os.path.join(base, ref)
    if os.path.isfile(cand):
        return cand
    if TARGET_ROOT is None or os.path.isabs(ref):
        return None
    root = os.path.abspath(TARGET_ROOT)
    cur = os.path.abspath(base)
    while cur.startswith(root) and cur != root:
        cur = os.path.dirname(cur)
        cand = os.path.join(cur, ref)
        if os.path.isfile(cand):
            return cand
    return None


def resolve_parent(full, label, fmt, inh, stack):
    """Load the config at full and resolve its own inheritance. Returns plain data."""
    try:
        with open(full, "r", encoding="utf-8") as f:
            text = f.read()
        handler = HANDLERS[fmt]()
        data = handler.load(text)
    except Exception:
        raise InheritanceError("failed to parse parent config: %s" % label)
    if isinstance(handler, IniHandler):
        handler._root_data = data
    resolve_inheritance(handler, data, full, fmt, inh, stack)
    return to_plain(data)


def resolve_inheritance(handler, data, full, fmt, inh, stack):
    """Resolve inheritance in place. stack: list of (realpath, label). Returns True if changed."""
    pattern = inh.get(fmt)
    if pattern is None or not is_mapping(data):
        return False
    chain = find_chain(data, pattern)
    if chain is None:
        return False
    container, key = chain[-1]
    ref = to_plain(container[key])
    if not isinstance(ref, str) or not ref:
        return False
    parent_full = locate_parent(full, ref)
    if parent_full is None:
        return False
    real = os.path.realpath(parent_full)
    if PARENT_FILES is not None:
        PARENT_FILES.add(real)
    for i, (r, _) in enumerate(stack):
        if r == real:
            names = [lbl for _, lbl in stack] + [ref]
            raise InheritanceError("circular dependency detected: %s" % " -> ".join(names))
    parent_fmt = format_for_path(parent_full, fmt)
    parent_data = resolve_parent(parent_full, ref, parent_fmt, inh, stack + [(real, ref)])
    if isinstance(parent_data, dict):
        inherit_merge(handler, data, parent_data)
    chain = find_chain(data, pattern)
    if chain is not None and not KEEP_DIRECTIVE:
        remove_directive(chain)
    if isinstance(handler, TomlHandler):
        fix_toml_spacing(data)
    return True


# ---------------------------------------------------------------------------
# File relocation
# ---------------------------------------------------------------------------

FILE_RULE_TYPES = {
    "path_rename": ("path_pattern", "new_path"),
    "content_rename": ("file_pattern", "variables", "new_path"),
    "relocate_files": ("source_pattern", "destination"),
}


class RelocationError(Exception):
    pass


def is_file_rule(rule):
    return isinstance(rule, dict) and rule.get("scope") == "file"


def validate_file_rules(rules):
    for name in sorted(rules.keys()):
        rule = rules[name]
        if not is_file_rule(rule):
            continue
        rtype = rule.get("type")
        fields = FILE_RULE_TYPES.get(rtype)
        if fields is None:
            continue
        for field in fields:
            if field not in rule:
                return "invalid rule: rule '%s' (%s) is missing required field '%s'" % (name, rtype, field)
            val = rule[field]
            if field == "variables":
                if not isinstance(val, dict):
                    return "invalid rule: rule '%s' (%s) field 'variables' must be an object" % (name, rtype)
                for vname, path in val.items():
                    if not isinstance(path, str):
                        return ("invalid rule: rule '%s' (%s) variable '%s' must be a string key path"
                                % (name, rtype, vname))
            elif not isinstance(val, str) or not val:
                return "invalid rule: rule '%s' (%s) field '%s' must be a non-empty string" % (name, rtype, field)
        if rtype == "content_rename":
            pat = rule["file_pattern"]
            try:
                validate_glob(pat)
                glob_to_regex(pat)
            except (GlobError, re.error):
                return "invalid file pattern in rule '%s': %s" % (name, pat)
        else:
            pfield, dfield = fields
            pat = rule[pfield]
            if path_pattern_problem(pat):
                return "invalid file pattern in rule '%s': %s" % (name, pat)
            missing = pattern_variables(rule[dfield]) - pattern_variables(pat)
            if missing:
                return ("invalid rule: rule '%s' (%s) field '%s' uses undefined variable '%s'"
                        % (name, rtype, dfield, sorted(missing)[0]))
    return None


_PATH_TOKEN_RE = re.compile(r"\*\*|\*|\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")
_PATTERN_LEX_RE = re.compile(
    r"\*\*/?|\*|\?|\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)|\[[!^]?\]?[^\]]*\]|[{},]|\$|.",
    re.DOTALL)


def clean_rel(path):
    path = path.replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path.lstrip("/")


def path_pattern_problem(pattern):
    """Return True if a path pattern (path_pattern / source_pattern) is malformed."""
    try:
        validate_glob(pattern)
    except GlobError:
        return True
    if re.search(r"\$(?![A-Za-z_]|\{[A-Za-z_][A-Za-z0-9_]*\})", pattern):
        return True
    if any(c == ".." for c in clean_rel(pattern).split("/")):
        return True
    try:
        compile_path_pattern(pattern)
    except (re.error, GlobError):
        return True
    return False


def pattern_variables(pattern):
    return {m.group(1) or m.group(2) for m in _PATH_TOKEN_RE.finditer(pattern)
            if m.group(1) or m.group(2)}


def compile_path_pattern(pattern):
    pattern = clean_rel(pattern)
    out, names, wild = [], [], 0
    brace = 0
    marked = False
    for m in _PATTERN_LEX_RE.finditer(pattern):
        tok = m.group(0)
        if tok.startswith("**"):
            if not marked:
                out.append("(?P<rs>)")
                marked = True
            at_start = m.start() == 0 or pattern[m.start() - 1] == "/"
            if tok == "**/" and at_start:
                out.append("(?:(?P<w%d>.*)/)?" % wild)
            else:
                out.append("(?P<w%d>.*)" % wild + ("/" if tok.endswith("/") else ""))
            wild += 1
        elif tok == "*":
            out.append("(?P<w%d>[^/]*)" % wild)
            wild += 1
        elif tok == "?":
            out.append("[^/]")
        elif m.group(1) or m.group(2):
            name = m.group(1) or m.group(2)
            if name in names:
                out.append("(?P=v_%s)" % name)
            else:
                names.append(name)
                out.append("(?P<v_%s>[^/]+)" % name)
        elif tok == "{":
            brace += 1
            out.append("(?:")
        elif tok == "}" and brace:
            brace -= 1
            out.append(")")
        elif tok == "," and brace:
            out.append("|")
        elif len(tok) > 2 and tok.startswith("["):
            stuff = tok[1:-1]
            if stuff[0] in "!^":
                stuff = "^" + stuff[1:]
            out.append("[" + stuff.replace("\\", "\\\\") + "]")
        else:
            out.append(re.escape(tok))
    if brace:
        raise GlobError(pattern)
    return re.compile("^" + "".join(out) + "$", re.DOTALL), names, wild


def match_path_pattern(compiled, relpath):
    regex, names, wild = compiled
    m = regex.match(relpath)
    if not m:
        return None
    variables = {n: m.group("v_" + n) for n in names}
    wilds = [m.group("w%d" % i) or "" for i in range(wild)]
    rest = relpath[m.start("rs"):] if "rs" in regex.groupindex else None
    return variables, wilds, rest


def substitute_path(template, variables, wilds=()):
    wilds = list(wilds)

    def repl(m):
        tok = m.group(0)
        if tok in ("*", "**"):
            if wilds:
                return wilds.pop(0)
            return tok
        name = m.group(1) or m.group(2)
        if name in variables:
            return variables[name]
        return tok
    return _PATH_TOKEN_RE.sub(repl, template)


def normalize_dest(path):
    """Normalize a relative destination path; None if it escapes the target root."""
    if not path or path.startswith("/") or os.path.isabs(path):
        return None
    norm = os.path.normpath(path).replace(os.sep, "/")
    if norm in (".", "") or norm == ".." or norm.startswith("../"):
        return None
    return norm


def plan_rule_moves(rule, entries):
    """entries: list of dicts with 'path' and 'data'. Returns [(entry, dest)]."""
    rtype = rule.get("type")
    moves = []
    if rtype == "path_rename":
        compiled = compile_path_pattern(rule["path_pattern"])
        for e in entries:
            m = match_path_pattern(compiled, e["path"])
            if m is None:
                continue
            dest = normalize_dest(clean_rel(substitute_path(rule["new_path"], m[0], m[1])))
            if dest:
                moves.append((e, dest))
    elif rtype == "relocate_files":
        compiled = compile_path_pattern(rule["source_pattern"])
        dest_t = rule["destination"]
        for e in entries:
            m = match_path_pattern(compiled, e["path"])
            if m is None:
                continue
            d = clean_rel(substitute_path(dest_t, m[0], m[1]))
            base = posix_basename(e["path"])
            if m[2] and not re.search(r"\*", dest_t):
                # recursive pattern: keep the structure matched by '**'
                base = m[2]
            is_file = (not d.endswith("/") and d != ""
                       and os.path.splitext(d)[1].lower() in SUPPORTED_EXTS)
            if not is_file:
                d = (d.rstrip("/") + "/" + base) if d.rstrip("/") else base
            dest = normalize_dest(d)
            if dest:
                moves.append((e, dest))
    elif rtype == "content_rename":
        pat = clean_rel(rule["file_pattern"])
        regex = glob_to_regex(pat)
        for e in entries:
            if e.get("data") is None or not regex.match(e["path"]):
                continue
            values = {}
            ok = True
            for vname, keypath in rule["variables"].items():
                try:
                    vp, vk = find_parent_ext(e["data"], keypath)
                except Exception:
                    vp = None
                if vp is None:
                    ok = False
                    break
                values[vname] = value_to_text(vp[vk])
            if not ok:
                continue
            new = clean_rel(substitute_path(rule["new_path"], values))
            cur_dir = posixpath_dirname(e["path"])
            dest = normalize_dest((cur_dir + "/" + new) if cur_dir else new)
            if dest:
                moves.append((e, dest))
    moves.sort(key=lambda mv: mv[0]["path"])
    return [(e, d) for e, d in moves if d != e["path"]]


def posixpath_dirname(p):
    return p.rsplit("/", 1)[0] if "/" in p else ""


def posix_basename(p):
    return p.rsplit("/", 1)[-1]


def parent_dirs(p):
    out = []
    d = posixpath_dirname(p)
    while d:
        out.append(d)
        d = posixpath_dirname(d)
    return out


def scan_occupied(target):
    files, dirs = set(), set()
    for dirpath, dirnames, filenames in os.walk(target):
        for dn in dirnames:
            dirs.add(os.path.relpath(os.path.join(dirpath, dn), target).replace(os.sep, "/"))
        for fn in filenames:
            files.add(os.path.relpath(os.path.join(dirpath, fn), target).replace(os.sep, "/"))
    return files, dirs


def plan_relocations(rules, rule_names, entries, target):
    """Simulate all file rules. Returns list of (from, to) moves in order."""
    files, dirs = scan_occupied(target)
    all_moves = []
    for name in rule_names:
        rule = rules[name]
        if not is_file_rule(rule) or rule.get("type") not in FILE_RULE_TYPES:
            continue
        moves = plan_rule_moves(rule, entries)
        if not moves:
            continue
        seen = set()
        for e, dest in moves:
            if dest in seen or dest in files or dest in dirs:
                raise RelocationError("destination already exists: %s" % dest)
            seen.add(dest)
        for e, dest in moves:
            files.discard(e["path"])
        for e, dest in moves:
            files.add(dest)
            for d in parent_dirs(dest):
                if d in files:
                    raise RelocationError("destination already exists: %s" % d)
                dirs.add(d)
            all_moves.append((e["path"], dest))
            e["path"] = dest
    return all_moves


def perform_moves(target, moves):
    for src, dest in moves:
        s = os.path.join(target, *src.split("/"))
        d = os.path.join(target, *dest.split("/"))
        os.makedirs(os.path.dirname(d) or target, exist_ok=True)
        os.rename(s, d)
        # remove directories left empty by the move
        cur = os.path.dirname(s)
        root = os.path.abspath(target)
        while os.path.abspath(cur) != root and os.path.abspath(cur).startswith(root):
            try:
                os.rmdir(cur)
            except OSError:
                break
            cur = os.path.dirname(cur)


def update_references(target, inh, file_infos, moved_map, original_files):
    """file_infos: list of dicts {orig, path, fmt, text}. Returns list of events."""
    events = []
    writes = []
    for info in file_infos:
        fmt = info["fmt"]
        pattern = inh.get(fmt)
        if pattern is None:
            continue
        try:
            handler = HANDLERS[fmt]()
            data = handler.load(info["text"])
        except Exception:
            continue
        if isinstance(handler, IniHandler):
            handler._root_data = data
        if not is_mapping(data):
            continue
        chain = find_chain(data, pattern)
        if chain is None:
            continue
        container, key = chain[-1]
        ref = to_plain(container[key])
        if not isinstance(ref, str) or not ref or os.path.isabs(ref):
            continue
        old_dir = posixpath_dirname(info["orig"])
        old_target = None
        while True:
            cand = normalize_dest((old_dir + "/" + ref) if old_dir else ref)
            if cand is not None and cand in original_files:
                old_target = cand
                break
            if not old_dir:
                break
            old_dir = posixpath_dirname(old_dir)
        if old_target is None:
            continue
        new_target = moved_map.get(old_target, old_target)
        if new_target == old_target and info["path"] == info["orig"]:
            continue
        new_dir = posixpath_dirname(info["path"]) or "."
        new_ref = os.path.relpath(new_target, new_dir).replace(os.sep, "/")
        if new_ref == ref:
            continue
        handler.set_value(container, key, new_ref)
        new_text = handler.dump(data)
        if new_text == info["text"]:
            continue
        writes.append((info["path"], new_text))
    writes.sort(key=lambda w: w[0])
    for path, new_text in writes:
        with open(os.path.join(target, *path.split("/")), "w", encoding="utf-8") as f:
            f.write(new_text)
        events.append({"event": "file_updated", "file": path, "rules_applied": [],
                       "reason": "inheritance_reference_update"})
    return events


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

VALIDATION_TYPES = ("require_keys", "validate_type", "validate_value", "unique_array_values")
VALUE_TYPES = ("string", "number", "boolean", "array", "object", "null")


def is_validation_rule(rule):
    return isinstance(rule, dict) and rule.get("scope") == "validation"


def _join_path(prefix, name):
    return name if not prefix else prefix + "." + name


def _apply_selectors_p(triples, sels):
    for sel in sels:
        nxt = []
        for c, k, p in triples:
            v = c[k]
            for i in select_indices(v, sel):
                nxt.append((v, i, "%s[%d]" % (p, i)))
        triples = nxt
    return triples


def resolve_all_paths(root, path):
    """Like resolve_all, but returns (container, key, concrete_path) triples."""
    if not isinstance(path, str) or not path:
        return []
    segs = parse_path(path)
    results = []

    def walk(node, i, prefix):
        name, sels = segs[i]
        if name == "" and sels:
            start = [(node, idx, "%s[%d]" % (prefix, idx)) for idx in select_indices(node, sels[0])]
            triples, nexti = _apply_selectors_p(start, sels[1:]), i + 1
        elif is_sequence(node):
            if not re.fullmatch(r"\d+", name):
                return
            idx = int(name)
            if idx >= len(node):
                return
            triples = _apply_selectors_p([(node, idx, _join_path(prefix, name))], sels)
            nexti = i + 1
        elif is_mapping(node):
            triples, nexti = None, None
            for n in range(1, len(segs) - i + 1):
                if n > 1 and segs[i + n - 2][1]:
                    break
                candidate = ".".join(s[0] for s in segs[i:i + n])
                if candidate in node:
                    triples = _apply_selectors_p([(node, candidate, _join_path(prefix, candidate))],
                                                 segs[i + n - 1][1])
                    nexti = i + n
                    break
            if triples is None:
                return
        else:
            return
        if nexti == len(segs):
            results.extend(triples)
        else:
            for c, k, p in triples:
                walk(c[k], nexti, p)

    walk(root, 0, "")
    return results


def type_name(value):
    v = to_plain(value)
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, dict):
        return "object"
    if isinstance(v, list):
        return "array"
    return "string"


def fmt_value(value):
    v = to_plain(value)
    if isinstance(v, str):
        return "'%s'" % v
    return value_to_text(v)


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def validate_validation_rules(rules):
    for name in sorted(rules.keys()):
        rule = rules[name]
        if not isinstance(rule, dict):
            continue
        rtype = rule.get("type")
        if rtype in VALIDATION_TYPES and rule.get("scope") != "validation":
            return "rule '%s' (%s) must have scope 'validation'" % (name, rtype)
        if not is_validation_rule(rule):
            continue
        if rtype not in VALIDATION_TYPES:
            return "rule '%s' has unknown validation type: %s" % (name, rtype)
        if rtype == "require_keys":
            keys = rule.get("keys")
            if not isinstance(keys, list) or not keys or not all(isinstance(k, str) and k for k in keys):
                return "rule '%s' (require_keys) field 'keys' must be a list of strings" % name
        elif rtype == "validate_type":
            if not isinstance(rule.get("key"), str) or not rule.get("key"):
                return "rule '%s' (validate_type) field 'key' must be a non-empty string" % name
            if rule.get("expected_type") not in VALUE_TYPES:
                return ("rule '%s' (validate_type) field 'expected_type' must be one of: %s"
                        % (name, ", ".join(VALUE_TYPES)))
        elif rtype == "validate_value":
            if not isinstance(rule.get("key"), str) or not rule.get("key"):
                return "rule '%s' (validate_value) field 'key' must be a non-empty string" % name
            cons = rule.get("constraint")
            if not isinstance(cons, dict):
                return "rule '%s' (validate_value) field 'constraint' must be an object" % name
            if "enum" in cons and not isinstance(cons["enum"], list):
                return "rule '%s' (validate_value) constraint 'enum' must be a list" % name
            for b in ("min", "max"):
                if b in cons and not _is_number(cons[b]):
                    return "rule '%s' (validate_value) constraint '%s' must be a number" % (name, b)
            for b in ("length_min", "length_max"):
                if b in cons and (not isinstance(cons[b], int) or isinstance(cons[b], bool)):
                    return "rule '%s' (validate_value) constraint '%s' must be an integer" % (name, b)
            if "pattern" in cons:
                if not isinstance(cons["pattern"], str):
                    return "rule '%s' (validate_value) constraint 'pattern' must be a string" % name
                try:
                    re.compile(cons["pattern"])
                except re.error as e:
                    return "rule '%s' (validate_value) has invalid regex in 'pattern': %s" % (name, e)
        elif rtype == "unique_array_values":
            for f in ("array_path", "field"):
                if not isinstance(rule.get(f), str) or not rule.get(f):
                    return "rule '%s' (unique_array_values) field '%s' must be a non-empty string" % (name, f)
    return None


def check_value_constraints(value, path, cons):
    errs = []
    v = to_plain(value)
    if "enum" in cons:
        allowed = cons["enum"]
        if not any(strict_equal(v, a) for a in allowed):
            errs.append("value %s at key '%s' not in allowed values: [%s]"
                        % (fmt_value(v), path, ", ".join(value_to_text(a) for a in allowed)))
    if "min" in cons:
        if not _is_number(v):
            errs.append("value %s at key '%s' is not a number" % (fmt_value(v), path))
        elif v < cons["min"]:
            errs.append("value %s at key '%s' is less than min: %s"
                        % (fmt_value(v), path, value_to_text(cons["min"])))
    if "max" in cons:
        if not _is_number(v):
            if "min" not in cons:
                errs.append("value %s at key '%s' is not a number" % (fmt_value(v), path))
        elif v > cons["max"]:
            errs.append("value %s at key '%s' exceeds max: %s"
                        % (fmt_value(v), path, value_to_text(cons["max"])))
    if "pattern" in cons:
        if re.search(cons["pattern"], value_to_text(v)) is None:
            errs.append("value %s at key '%s' does not match pattern: %s"
                        % (fmt_value(v), path, cons["pattern"]))
    if ("length_min" in cons or "length_max" in cons) and isinstance(v, (str, list, dict)):
        n = len(v)
        if "length_min" in cons and n < cons["length_min"]:
            errs.append("value at key '%s' length %d is less than min length: %d"
                        % (path, n, cons["length_min"]))
        if "length_max" in cons and n > cons["length_max"]:
            errs.append("value at key '%s' length %d is greater than max length: %d"
                        % (path, n, cons["length_max"]))
    return errs


def run_validation_rule(data, rule):
    rtype = rule.get("type")
    errs = []
    if rtype == "require_keys":
        for key in rule["keys"]:
            if not resolve_all_paths(data, key):
                errs.append("missing required key: %s" % key)
    elif rtype == "validate_type":
        expected = rule["expected_type"]
        for c, k, p in resolve_all_paths(data, rule["key"]):
            actual = type_name(c[k])
            if actual != expected:
                errs.append("expected type %s at key '%s', got %s" % (expected, p, actual))
    elif rtype == "validate_value":
        for c, k, p in resolve_all_paths(data, rule["key"]):
            errs.extend(check_value_constraints(c[k], p, rule["constraint"]))
    elif rtype == "unique_array_values":
        for c, k, p in resolve_all_paths(data, rule["array_path"]):
            arr = c[k]
            if not is_sequence(arr):
                continue
            seen, dups = [], []
            for elem in arr:
                found = resolve_all(elem, rule["field"]) if is_mapping(elem) else []
                if not found:
                    continue
                pc, pk = found[0]
                val = to_plain(pc[pk])
                if any(strict_equal(val, s) for s in seen):
                    if not any(strict_equal(val, d) for d in dups):
                        dups.append(val)
                else:
                    seen.append(val)
            if dups:
                errs.append("duplicate values for field '%s' in array at '%s': %s"
                            % (rule["field"], p, ", ".join(value_to_text(d) for d in dups)))
    return errs


def error(msg):
    sys.stderr.write("Error: %s\n" % msg)
    sys.exit(1)


def collect_files(target, exclude=()):
    files = []
    for dirpath, dirnames, filenames in os.walk(target):
        dirnames.sort()
        for fn in filenames:
            ext = os.path.splitext(fn)[1].lower()
            if ext not in SUPPORTED_EXTS:
                continue
            full = os.path.join(dirpath, fn)
            if not os.path.isfile(full):
                continue
            if os.path.realpath(full) in exclude:
                continue
            rel = os.path.relpath(full, target).replace(os.sep, "/")
            files.append((rel, full, SUPPORTED_EXTS[ext]))
    files.sort(key=lambda t: t[0])
    return files


def parse_args(argv):
    positional = []
    inheritance = None
    args = argv[1:]
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--inheritance":
            if i + 1 >= len(args):
                return None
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
        return None
    return positional[0], positional[1], inheritance


def main(argv):
    parsed = parse_args(argv)
    if parsed is None:
        sys.stderr.write("Usage: python migrate.py rules.json /path/to/configs [--inheritance inheritance.json]\n")
        sys.exit(1)
    rules_path, target, inheritance_path = parsed

    if not os.path.isfile(rules_path):
        error("rules file not found: %s" % rules_path)
    try:
        with open(rules_path, "r", encoding="utf-8") as f:
            rules = json.load(f)
    except Exception:
        error("invalid rules file: %s" % rules_path)
    if not isinstance(rules, dict):
        error("invalid rules file: %s" % rules_path)

    content_rules = {k: v for k, v in rules.items()
                     if not is_file_rule(v) and not is_validation_rule(v)}
    problem = validate_rules(content_rules)
    if problem:
        error("invalid rule: %s" % problem)
    problem = validate_validation_rules(rules)
    if problem:
        error("invalid rule: %s" % problem)
    problem = validate_file_rules(rules)
    if problem:
        error(problem)
    has_file_rules = any(is_file_rule(v) for v in rules.values())

    if not os.path.isdir(target):
        error("target directory not found: %s" % target)

    inh = None
    if inheritance_path is not None:
        inh = load_inheritance_config(inheritance_path)
        if inh is None:
            error("invalid inheritance config: %s" % inheritance_path)

    rule_names = sorted(rules.keys())

    # Parse everything first so a broken file aborts before any modification.
    loaded = []
    # The rules / inheritance config files are not configs to migrate, even
    # when they live inside the target directory.
    exclude = {os.path.realpath(rules_path)}
    if inheritance_path is not None:
        exclude.add(os.path.realpath(inheritance_path))
    for rel, full, fmt in collect_files(target, exclude):
        display = os.path.join(target, rel)
        try:
            with open(full, "r", encoding="utf-8") as f:
                text = f.read()
            handler = HANDLERS[fmt]()
            data = handler.load(text)
        except Exception:
            error("failed to parse %s" % display)
        loaded.append((rel, full, handler, data, text, fmt))

    # Resolve inheritance (reads parents from disk before anything is written).
    global PARENT_FILES, KEEP_DIRECTIVE, TARGET_ROOT
    PARENT_FILES = set()
    TARGET_ROOT = target
    KEEP_DIRECTIVE = has_file_rules
    inherited = {}
    for rel, full, handler, data, text, fmt in loaded:
        if isinstance(handler, IniHandler):
            handler._root_data = data
        if inh:
            try:
                inherited[rel] = resolve_inheritance(
                    handler, data, full, fmt, inh, [(os.path.realpath(full), rel)])
            except InheritanceError as e:
                error(str(e))

    # Validation phase: runs on merged configs, before any transformation.
    validation_names = [n for n in rule_names if is_validation_rule(rules[n])]
    if validation_names:
        failures = []
        for rel, full, handler, data, text, fmt in loaded:
            if inh and os.path.realpath(full) in PARENT_FILES:
                continue
            for name in validation_names:
                try:
                    errs = run_validation_rule(data, rules[name])
                except Exception:
                    errs = []
                for msg in errs:
                    failures.append({"event": "validation_failed", "file": rel,
                                     "rule": name, "error": msg})
        if failures:
            for ev in failures:
                sys.stdout.write(json.dumps(ev) + "\n")
            sys.stdout.flush()
            sys.exit(1)

    results = []
    for rel, full, handler, data, text, fmt in loaded:
        # Inheritance parents stay as templates for their children: they are
        # not transformed or reported.
        if inh and os.path.realpath(full) in PARENT_FILES:
            continue
        applied = []
        for name in rule_names:
            if is_file_rule(rules[name]) or is_validation_rule(rules[name]):
                continue
            try:
                changed = apply_rule(handler, data, rules[name], rel)
            except Exception:
                changed = False
            if changed:
                applied.append(name)
        if not applied and (has_file_rules or not inherited.get(rel)):
            continue
        new_text = handler.dump(data)
        results.append((full, text, new_text,
                        {"event": "file_updated", "file": rel, "rules_applied": applied}))

    # Plan file relocations (validated atomically before touching disk).
    moves = []
    entries = []
    final_text = {rel: text for rel, _, _, _, text, _ in loaded}
    for full, text, new_text, ev in results:
        final_text[ev["file"]] = new_text
    if has_file_rules:
        entries = [{"orig": rel, "path": rel, "data": data, "fmt": fmt}
                   for rel, full, handler, data, text, fmt in loaded]
        known = {e["path"] for e in entries}
        all_files, _ = scan_occupied(target)
        for rel in sorted(all_files - known):
            if os.path.realpath(os.path.join(target, *rel.split("/"))) in exclude:
                continue
            entries.append({"orig": rel, "path": rel, "data": None, "fmt": None})
        try:
            moves = plan_relocations(rules, rule_names, entries, target)
        except RelocationError as e:
            error(str(e))
        original_files, _ = scan_occupied(target)

    for full, text, new_text, _ in results:
        if new_text != text:
            with open(full, "w", encoding="utf-8") as f:
                f.write(new_text)

    events = [ev for _, _, _, ev in results]
    if moves:
        perform_moves(target, moves)
        events.extend({"event": "file_relocated", "from": s, "to": d} for s, d in moves)
        if inh:
            moved_map = {e["orig"]: e["path"] for e in entries if e["path"] != e["orig"]}
            infos = [{"orig": e["orig"], "path": e["path"], "fmt": e["fmt"],
                      "text": final_text[e["orig"]]} for e in entries if e["data"] is not None]
            events.extend(update_references(target, inh, infos, moved_map, original_files))

    for ev in events:
        sys.stdout.write(json.dumps(ev) + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    main(sys.argv)
