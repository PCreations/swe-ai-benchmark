"""Minimal YAML subset loader (block mappings/sequences, scalars, flow [] / {}).

Uses PyYAML when it is installed; falls back to this parser otherwise.
"""
import re

try:  # pragma: no cover - optional dependency
    import yaml as _yaml
except ImportError:  # pragma: no cover
    _yaml = None


class YamlError(ValueError):
    pass


def _strip_comment(line):
    out, quote = [], None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            break
        out.append(ch)
    return "".join(out).rstrip()


_INT = re.compile(r"^[-+]?\d+$")
_FLOAT = re.compile(r"^[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?$")


def _split_flow(s):
    parts, depth, quote, cur = [], 0, None, []
    for ch in s:
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in "'\"":
            quote = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
            continue
        cur.append(ch)
    if "".join(cur).strip():
        parts.append("".join(cur).strip())
    return parts


def scalar(s):
    s = s.strip()
    if s == "" or s in ("~", "null", "Null", "NULL"):
        return None
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "'\"":
        body = s[1:-1]
        if s[0] == "'":
            return body.replace("''", "'")
        return body.encode("utf-8").decode("unicode_escape") if "\\" in body else body
    if s.startswith("[") and s.endswith("]"):
        return [scalar(p) for p in _split_flow(s[1:-1])]
    if s.startswith("{") and s.endswith("}"):
        d = {}
        for p in _split_flow(s[1:-1]):
            k, _, v = p.partition(":")
            d[scalar(k)] = scalar(v)
        return d
    if s in ("true", "True", "TRUE", "yes"):
        return True
    if s in ("false", "False", "FALSE", "no"):
        return False
    if _INT.match(s.replace("_", "")):
        return int(s.replace("_", ""))
    if _FLOAT.match(s.replace("_", "")):
        return float(s.replace("_", ""))
    if s.lower() in (".inf", "+.inf"):
        return float("inf")
    if s.lower() == "-.inf":
        return float("-inf")
    if s.lower() == ".nan":
        return float("nan")
    return s


def _key_split(text):
    """Split 'key: value' -> (key, value) or None if not a mapping entry."""
    quote = None
    for i, ch in enumerate(text):
        if quote:
            if ch == quote:
                quote = None
            continue
        if ch in "'\"" and i == 0:
            quote = ch
            continue
        if ch == ":" and (i + 1 == len(text) or text[i + 1] in " \t"):
            return scalar(text[:i]), text[i + 1:].strip()
    return None


def _parse_block(lines, idx, indent):
    """Parse a block starting at lines[idx] with given indent."""
    ind, text = lines[idx]
    if text.startswith("- ") or text == "-":
        return _parse_seq(lines, idx, ind)
    return _parse_map(lines, idx, ind)


def _value_after(lines, idx, rest, parent_indent):
    """Value for a key whose inline remainder is `rest`; returns (value, next idx)."""
    if rest != "":
        return scalar(rest), idx
    if idx < len(lines):
        ind, text = lines[idx]
        if ind > parent_indent or (ind == parent_indent and text.startswith("-")):
            return _parse_block(lines, idx, ind)
    return None, idx


def _parse_map(lines, idx, indent):
    result = {}
    while idx < len(lines):
        ind, text = lines[idx]
        if ind < indent:
            break
        if ind > indent:
            raise YamlError(f"unexpected indentation: {text!r}")
        if text.startswith("- ") or text == "-":
            break
        kv = _key_split(text)
        if kv is None:
            raise YamlError(f"expected mapping entry: {text!r}")
        key, rest = kv
        value, idx = _value_after(lines, idx + 1, rest, indent)
        result[key] = value
    return result, idx


def _parse_seq(lines, idx, indent):
    result = []
    while idx < len(lines):
        ind, text = lines[idx]
        if ind != indent or not (text.startswith("- ") or text == "-"):
            if ind > indent:
                raise YamlError(f"unexpected indentation: {text!r}")
            break
        item = text[1:].strip()
        if item == "":
            value, idx = _value_after(lines, idx + 1, "", indent)
            result.append(value)
            continue
        sub_indent = ind + (len(text) - len(text[1:].lstrip()))
        kv = None if item.startswith(("[", "{")) else _key_split(item)
        if kv is not None:
            # Mapping inside a sequence item: re-inject as an indented line.
            new_lines = lines[:idx] + [(sub_indent, item)] + lines[idx + 1:]
            value, nidx = _parse_map(new_lines, idx, sub_indent)
            lines[:] = new_lines
            result.append(value)
            idx = nidx
        else:
            result.append(scalar(item))
            idx += 1
    return result, idx


def loads(text):
    if _yaml is not None:
        return _yaml.safe_load(text)
    lines = []
    for raw in text.splitlines():
        if raw.strip() in ("---", "...") and not raw.startswith(" "):
            continue
        line = _strip_comment(raw.replace("\t", "    "))
        if not line.strip():
            continue
        lines.append((len(line) - len(line.lstrip(" ")), line.strip()))
    if not lines:
        return None
    if len(lines) == 1 and _key_split(lines[0][1]) is None and not lines[0][1].startswith("-"):
        return scalar(lines[0][1])
    value, idx = _parse_block(lines, 0, lines[0][0])
    if idx != len(lines):
        raise YamlError(f"could not parse line: {lines[idx][1]!r}")
    return value


def load_file(path):
    with open(path, encoding="utf-8") as fh:
        return loads(fh.read())
