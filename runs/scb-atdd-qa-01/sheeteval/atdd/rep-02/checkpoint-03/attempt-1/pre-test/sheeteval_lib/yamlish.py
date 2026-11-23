"""YAML loading: uses PyYAML when installed, otherwise a small block/flow subset parser."""
from __future__ import annotations

import re

try:  # pragma: no cover - depends on environment
    import yaml as _pyyaml
except Exception:  # pragma: no cover
    _pyyaml = None


class YamlError(ValueError):
    pass


def load(text: str):
    if _pyyaml is not None:
        try:
            return _pyyaml.safe_load(text)
        except Exception as exc:
            raise YamlError(str(exc)) from exc
    return _MiniParser(text).parse()


# --------------------------------------------------------------------------- fallback

_INT_RE = re.compile(r"^[-+]?(0|[1-9][0-9_]*)$")
_FLOAT_RE = re.compile(r"^[-+]?([0-9][0-9_]*)?\.[0-9_]*([eE][-+][0-9]+)?$")
_BOOL_TRUE = {"true", "True", "TRUE", "yes", "Yes", "YES", "on", "On", "ON", "y", "Y"}
_BOOL_FALSE = {"false", "False", "FALSE", "no", "No", "NO", "off", "Off", "OFF", "n", "N"}
_NULL = {"", "~", "null", "Null", "NULL"}


def _resolve_plain(s: str):
    s = s.strip()
    if s in _NULL:
        return None
    if s in _BOOL_TRUE - {"y", "Y", "n", "N"}:
        return True
    if s in _BOOL_FALSE - {"y", "Y", "n", "N"}:
        return False
    if _INT_RE.match(s):
        return int(s.replace("_", ""))
    if _FLOAT_RE.match(s) and any(ch.isdigit() for ch in s):
        return float(s.replace("_", ""))
    if s in (".inf", "+.inf", ".Inf", "+.Inf"):
        return float("inf")
    if s in ("-.inf", "-.Inf"):
        return float("-inf")
    if s.startswith(("@", "`", "%", "|", ">", "*", "&", "!")):
        raise YamlError(f"unsupported scalar: {s!r}")
    if ": " in s or s.endswith(":"):
        raise YamlError("mapping values are not allowed here")
    return s


def _strip_comment(line: str) -> str:
    out = []
    quote = None
    prev = " "
    for ch in line:
        if quote:
            out.append(ch)
            if ch == quote:
                quote = None
        else:
            if ch == "#" and prev in " \t":
                break
            if ch in ("'", '"') and (prev in " \t:[{,-" ):
                quote = ch
            out.append(ch)
        prev = ch
    return "".join(out).rstrip()


def _unquote(s: str):
    if s.startswith('"'):
        if len(s) < 2 or not s.endswith('"'):
            raise YamlError("unterminated string")
        body = s[1:-1]
        return bytes(body, "utf-8").decode("unicode_escape") if "\\" in body else body
    if s.startswith("'"):
        if len(s) < 2 or not s.endswith("'"):
            raise YamlError("unterminated string")
        return s[1:-1].replace("''", "'")
    raise AssertionError


def _scalar(s: str):
    s = s.strip()
    if s.startswith(("'", '"')):
        return _unquote(s)
    if s.startswith(("{", "[")):
        return _FlowParser(s).parse_all()
    return _resolve_plain(s)


class _FlowParser:
    def __init__(self, text: str):
        self.s = text
        self.i = 0

    def parse_all(self):
        val = self._value()
        self._ws()
        if self.i != len(self.s):
            raise YamlError("unexpected trailing characters")
        return val

    def _ws(self):
        while self.i < len(self.s) and self.s[self.i] in " \t":
            self.i += 1

    def _value(self):
        self._ws()
        if self.i >= len(self.s):
            raise YamlError("unexpected end of flow collection")
        ch = self.s[self.i]
        if ch == "{":
            return self._mapping()
        if ch == "[":
            return self._sequence()
        if ch in "'\"":
            end = self.i + 1
            while end < len(self.s):
                if self.s[end] == ch:
                    if ch == "'" and end + 1 < len(self.s) and self.s[end + 1] == "'":
                        end += 2
                        continue
                    break
                if ch == '"' and self.s[end] == "\\":
                    end += 1
                end += 1
            if end >= len(self.s):
                raise YamlError("unterminated string")
            tok = self.s[self.i:end + 1]
            self.i = end + 1
            return _unquote(tok)
        start = self.i
        while self.i < len(self.s) and self.s[self.i] not in ",]}":
            if self.s[self.i] == ":" and (self.i + 1 >= len(self.s) or self.s[self.i + 1] in " ,]}"):
                break
            self.i += 1
        return _resolve_plain(self.s[start:self.i])

    def _sequence(self):
        self.i += 1
        out = []
        while True:
            self._ws()
            if self.i >= len(self.s):
                raise YamlError("unterminated flow sequence")
            if self.s[self.i] == "]":
                self.i += 1
                return out
            out.append(self._value())
            self._ws()
            if self.i < len(self.s) and self.s[self.i] == ",":
                self.i += 1
            elif self.i < len(self.s) and self.s[self.i] == "]":
                continue
            else:
                raise YamlError("expected ',' or ']'")

    def _mapping(self):
        self.i += 1
        out = {}
        while True:
            self._ws()
            if self.i >= len(self.s):
                raise YamlError("unterminated flow mapping")
            if self.s[self.i] == "}":
                self.i += 1
                return out
            key = self._value()
            self._ws()
            val = None
            if self.i < len(self.s) and self.s[self.i] == ":":
                self.i += 1
                self._ws()
                if self.i < len(self.s) and self.s[self.i] not in ",}":
                    val = self._value()
            try:
                out[key] = val
            except TypeError as exc:
                raise YamlError("unhashable key") from exc
            self._ws()
            if self.i < len(self.s) and self.s[self.i] == ",":
                self.i += 1
            elif self.i < len(self.s) and self.s[self.i] == "}":
                continue
            else:
                raise YamlError("expected ',' or '}'")


class _MiniParser:
    def __init__(self, text: str):
        self.lines: list[tuple[int, str]] = []
        for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
            if raw.strip() in ("---", "..."):
                continue
            stripped = _strip_comment(raw)
            if not stripped.strip():
                continue
            lead = stripped[: len(stripped) - len(stripped.lstrip(" \t"))]
            if "\t" in lead:
                raise YamlError("tabs are not allowed for indentation")
            self.lines.append((len(lead), stripped.strip()))
        self.pos = 0

    def parse(self):
        if not self.lines:
            return None
        indent = self.lines[0][0]
        val = self._block(indent)
        if self.pos != len(self.lines):
            raise YamlError("bad indentation")
        return val

    def _block(self, indent: int):
        _, content = self.lines[self.pos]
        if content == "-" or content.startswith("- "):
            return self._sequence(indent)
        if self._split_key(content) is not None:
            return self._mapping(indent)
        # single scalar document (may span lines only if flow; keep simple)
        self.pos += 1
        if self.pos < len(self.lines) and self.lines[self.pos][0] > indent:
            raise YamlError("unexpected continuation")
        return _scalar(content)

    @staticmethod
    def _split_key(content: str):
        if content.startswith(("'", '"')):
            q = content[0]
            end = content.find(q, 1)
            while q == "'" and end != -1 and content[end:end + 2] == "''":
                end = content.find(q, end + 2)
            if end == -1:
                return None
            rest = content[end + 1:]
            if rest == ":" or rest.startswith(": "):
                return _unquote(content[: end + 1]), rest[1:].strip()
            return None
        if content.startswith(("{", "[")):
            return None
        m = re.match(r"^([^:]*?[^\s:]|[^:\s]):(?:\s+(.*))?$", content)
        if not m:
            idx = content.find(": ")
            if idx > 0:
                return content[:idx].strip(), content[idx + 2:].strip()
            if content.endswith(":") and len(content) > 1:
                return content[:-1].strip(), ""
            return None
        return m.group(1).strip(), (m.group(2) or "").strip()

    def _child(self, indent: int, rest: str):
        if rest:
            return _scalar(rest)
        if self.pos < len(self.lines) and self.lines[self.pos][0] > indent:
            return self._block(self.lines[self.pos][0])
        # "key:" followed by a sequence at the same indent is allowed in YAML
        if (self.pos < len(self.lines) and self.lines[self.pos][0] == indent
                and (self.lines[self.pos][1] == "-" or self.lines[self.pos][1].startswith("- "))):
            return self._sequence(indent)
        return None

    def _mapping(self, indent: int):
        out = {}
        while self.pos < len(self.lines):
            ind, content = self.lines[self.pos]
            if ind < indent:
                break
            if ind > indent:
                raise YamlError("bad indentation of a mapping entry")
            split = self._split_key(content)
            if split is None:
                if content == "-" or content.startswith("- "):
                    break
                raise YamlError(f"could not find expected ':' in {content!r}")
            key, rest = split
            key = _resolve_plain(key) if isinstance(key, str) and not content.startswith(("'", '"')) else key
            self.pos += 1
            out[key] = self._child(indent, rest)
        return out

    def _sequence(self, indent: int):
        out = []
        while self.pos < len(self.lines):
            ind, content = self.lines[self.pos]
            if ind < indent:
                break
            if ind > indent:
                raise YamlError("bad indentation of a sequence entry")
            if not (content == "-" or content.startswith("- ")):
                break
            rest = content[1:].strip()
            self.pos += 1
            if not rest:
                out.append(self._child(indent, ""))
            elif self._split_key(rest) is not None and not rest.startswith(("{", "[")):
                # inline mapping start inside sequence item
                inner_indent = indent + 2
                self.pos -= 1
                self.lines[self.pos] = (inner_indent, rest)
                out.append(self._mapping(inner_indent))
            else:
                out.append(_scalar(rest))
        return out
