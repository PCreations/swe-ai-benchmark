"""Minimal YAML subset loader (block mappings/sequences, flow [] / {}, scalars).

Uses PyYAML when it is installed; otherwise falls back to this parser, which
covers the subset used by ship config and manifest files.
"""
from __future__ import annotations

import re


class YamlError(ValueError):
    pass


def load(text):
    try:
        import yaml  # type: ignore
    except ImportError:
        return _Parser(text).parse()
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as exc:  # pragma: no cover - depends on PyYAML
        raise YamlError(str(exc))


def _strip_comment(line):
    out = []
    quote = None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
            elif ch == "\\" and quote == '"':
                pass
        elif ch in ("'", '"'):
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            break
        out.append(ch)
    return "".join(out).rstrip()


_INT = re.compile(r"^[-+]?[0-9][0-9_]*$")
_FLOAT = re.compile(r"^[-+]?([0-9][0-9_]*)?(\.[0-9_]*)?([eE][-+]?[0-9]+)?$")


def _split_flow(s):
    items, depth, cur, quote = [], 0, [], None
    for ch in s:
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        elif ch == "," and depth == 0:
            items.append("".join(cur).strip())
            cur = []
            continue
        cur.append(ch)
    last = "".join(cur).strip()
    if last:
        items.append(last)
    return items


def scalar(s):
    s = s.strip()
    if s == "":
        return None
    if s[0] == '"' and s.endswith('"') and len(s) >= 2:
        return bytes(s[1:-1], "utf-8").decode("unicode_escape") if "\\" in s else s[1:-1]
    if s[0] == "'" and s.endswith("'") and len(s) >= 2:
        return s[1:-1].replace("''", "'")
    if s.startswith("[") and s.endswith("]"):
        return [scalar(x) for x in _split_flow(s[1:-1])]
    if s.startswith("{") and s.endswith("}"):
        d = {}
        for item in _split_flow(s[1:-1]):
            k, _, v = item.partition(":")
            d[scalar(k)] = scalar(v)
        return d
    low = s.lower()
    if low in ("null", "~"):
        return None
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if low in (".inf", "+.inf"):
        return float("inf")
    if low == "-.inf":
        return float("-inf")
    if low == ".nan":
        return float("nan")
    if _INT.match(s):
        return int(s.replace("_", ""))
    if _FLOAT.match(s) and any(c.isdigit() for c in s):
        return float(s.replace("_", ""))
    return s


def _split_key(content):
    """Return (key, rest) if content is a 'key: value' mapping entry, else None."""
    if content[0] in ("'", '"'):
        q = content[0]
        end = content.find(q, 1)
        while q == "'" and end != -1 and content[end + 1:end + 2] == "'":
            end = content.find(q, end + 2)
        if end == -1:
            return None
        rest = content[end + 1:].lstrip()
        if rest.startswith(":") and (len(rest) == 1 or rest[1] in " \t"):
            return scalar(content[:end + 1]), rest[1:].strip()
        return None
    m = re.match(r"^([^:#]+?)\s*:(\s|$)", content)
    if not m:
        return None
    return scalar(m.group(1)), content[m.end():].strip()


class _Parser:
    def __init__(self, text):
        self.lines = []
        for raw in text.splitlines():
            if raw.strip() in ("---", "..."):
                continue
            line = _strip_comment(raw.replace("\t", "  "))
            if line.strip():
                indent = len(line) - len(line.lstrip(" "))
                self.lines.append((indent, line.strip()))
        self.i = 0

    def parse(self):
        if not self.lines:
            return None
        val = self._block(self.lines[0][0])
        if self.i < len(self.lines):
            raise YamlError(f"unexpected content: {self.lines[self.i][1]}")
        return val

    def _block(self, indent):
        content = self.lines[self.i][1]
        if content == "-" or content.startswith("- "):
            return self._seq(indent)
        if _split_key(content) is not None:
            return self._map(indent)
        self.i += 1
        return scalar(content)

    def _value(self, rest, parent_indent, allow_seq_same=False):
        if rest != "":
            return scalar(rest)
        if self.i < len(self.lines):
            ind, content = self.lines[self.i]
            if ind > parent_indent:
                return self._block(ind)
            if allow_seq_same and ind == parent_indent and (
                    content == "-" or content.startswith("- ")):
                return self._seq(ind)
        return None

    def _map(self, indent):
        d = {}
        while self.i < len(self.lines):
            ind, content = self.lines[self.i]
            if ind < indent:
                break
            if ind > indent:
                raise YamlError(f"bad indentation: {content}")
            kv = _split_key(content)
            if kv is None:
                break
            self.i += 1
            key, rest = kv
            d[key] = self._value(rest, indent, allow_seq_same=True)
        return d

    def _seq(self, indent):
        out = []
        while self.i < len(self.lines):
            ind, content = self.lines[self.i]
            if ind != indent or not (content == "-" or content.startswith("- ")):
                break
            rest = content[1:].strip()
            if rest == "":
                self.i += 1
                out.append(self._value("", indent))
                continue
            # Inline item: treat as nested block at the column of its content.
            new_indent = indent + (len(content) - len(rest))
            self.lines[self.i] = (new_indent, rest)
            out.append(self._block(new_indent))
        return out
