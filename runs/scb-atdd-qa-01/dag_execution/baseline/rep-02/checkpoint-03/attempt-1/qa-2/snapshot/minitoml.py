"""Tiny TOML subset parser used only when tomllib/tomli are unavailable."""
from __future__ import annotations

import re


class TOMLDecodeError(ValueError):
    pass


def _parse_value(s: str, pos: int):
    n = len(s)
    while pos < n and s[pos] in " \t":
        pos += 1
    if pos >= n:
        raise TOMLDecodeError("missing value")
    c = s[pos]
    if s.startswith('"""', pos):
        end = s.find('"""', pos + 3)
        if end < 0:
            raise TOMLDecodeError("unterminated string")
        raw = s[pos + 3:end]
        if raw.startswith("\n"):
            raw = raw[1:]
        return _unescape(raw), end + 3
    if s.startswith("'''", pos):
        end = s.find("'''", pos + 3)
        if end < 0:
            raise TOMLDecodeError("unterminated string")
        raw = s[pos + 3:end]
        if raw.startswith("\n"):
            raw = raw[1:]
        return raw, end + 3
    if c == '"':
        i = pos + 1
        buf = []
        while True:
            if i >= n or s[i] == "\n":
                raise TOMLDecodeError("unterminated string")
            if s[i] == "\\":
                buf.append(s[i:i + 2])
                i += 2
                continue
            if s[i] == '"':
                break
            buf.append(s[i])
            i += 1
        return _unescape("".join(buf)), i + 1
    if c == "'":
        end = s.find("'", pos + 1)
        if end < 0 or "\n" in s[pos:end]:
            raise TOMLDecodeError("unterminated string")
        return s[pos + 1:end], end + 1
    if c == "[":
        pos += 1
        arr = []
        while True:
            pos = _skip_ws_nl(s, pos)
            if pos < n and s[pos] == "]":
                return arr, pos + 1
            v, pos = _parse_value(s, pos)
            arr.append(v)
            pos = _skip_ws_nl(s, pos)
            if pos < n and s[pos] == ",":
                pos += 1
                continue
            if pos < n and s[pos] == "]":
                return arr, pos + 1
            raise TOMLDecodeError("bad array")
    if c == "{":
        pos += 1
        tbl = {}
        while True:
            while pos < n and s[pos] in " \t":
                pos += 1
            if pos < n and s[pos] == "}":
                return tbl, pos + 1
            m = re.compile(r'([A-Za-z0-9_-]+|"[^"]*")\s*=').match(s, pos)
            if not m:
                raise TOMLDecodeError("bad inline table")
            k = m.group(1).strip('"')
            v, pos = _parse_value(s, m.end())
            tbl[k] = v
            while pos < n and s[pos] in " \t":
                pos += 1
            if pos < n and s[pos] == ",":
                pos += 1
    m = re.compile(r"[^\s,\]}#]+").match(s, pos)
    if not m:
        raise TOMLDecodeError("bad value")
    tok = m.group(0)
    if tok == "true":
        return True, m.end()
    if tok == "false":
        return False, m.end()
    t = tok.replace("_", "")
    try:
        if re.fullmatch(r"[+-]?\d+", t):
            return int(t), m.end()
        if re.fullmatch(r"0x[0-9a-fA-F]+", t):
            return int(t, 16), m.end()
        if re.fullmatch(r"[+-]?(\d+\.\d+|\d+)([eE][+-]?\d+)?|[+-]?(inf|nan)", t):
            return float(t), m.end()
    except ValueError:
        pass
    raise TOMLDecodeError("invalid value %r" % tok)


def _skip_ws_nl(s, pos):
    n = len(s)
    while pos < n:
        if s[pos] in " \t\r\n":
            pos += 1
        elif s[pos] == "#":
            while pos < n and s[pos] != "\n":
                pos += 1
        else:
            break
    return pos


def _unescape(raw: str) -> str:
    out = []
    i = 0
    m = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "b": "\b", "f": "\f"}
    while i < len(raw):
        ch = raw[i]
        if ch == "\\" and i + 1 < len(raw):
            nx = raw[i + 1]
            if nx in m:
                out.append(m[nx])
                i += 2
                continue
            if nx == "u":
                out.append(chr(int(raw[i + 2:i + 6], 16)))
                i += 6
                continue
            raise TOMLDecodeError("invalid escape")
        out.append(ch)
        i += 1
    return "".join(out)


def loads(text: str) -> dict:
    root: dict = {}
    cur = root
    pos = 0
    n = len(text)
    key_re = re.compile(r'\s*((?:[A-Za-z0-9_-]+|"[^"\n]*")(?:\s*\.\s*(?:[A-Za-z0-9_-]+|"[^"\n]*"))*)\s*=')
    while True:
        pos = _skip_ws_nl(text, pos)
        if pos >= n:
            break
        if text[pos] == "[":
            end = text.find("\n", pos)
            line = text[pos:end if end >= 0 else n]
            line = line.split("#", 1)[0].strip()
            m = re.fullmatch(r"\[\s*([A-Za-z0-9_.\-\" ]+?)\s*\]", line)
            if not m:
                raise TOMLDecodeError("bad table header")
            cur = root
            for part in m.group(1).split("."):
                part = part.strip().strip('"')
                if not part:
                    raise TOMLDecodeError("bad table header")
                nxt = cur.setdefault(part, {})
                if not isinstance(nxt, dict):
                    raise TOMLDecodeError("key redefined")
                cur = nxt
            pos = end if end >= 0 else n
            continue
        m = key_re.match(text, pos)
        if not m:
            raise TOMLDecodeError("expected key = value")
        parts = [p.strip().strip('"') for p in m.group(1).split(".")]
        val, pos = _parse_value(text, m.end())
        tgt = cur
        for p in parts[:-1]:
            tgt = tgt.setdefault(p, {})
        if parts[-1] in tgt:
            raise TOMLDecodeError("duplicate key")
        tgt[parts[-1]] = val
        while pos < n and text[pos] in " \t\r":
            pos += 1
        if pos < n and text[pos] == "#":
            while pos < n and text[pos] != "\n":
                pos += 1
        if pos < n and text[pos] != "\n":
            raise TOMLDecodeError("trailing characters after value")
    return root
