"""Load YAML files: PyYAML when available, otherwise a small built-in parser.

The fallback supports the subset used by the hauling config/manifest files:
block mappings, block sequences (including sequences of mappings), quoted
and plain scalars, null/booleans/numbers, flow ``[]``/``{}`` collections of
scalars, and ``#`` comments.
"""
import re

try:  # pragma: no cover - depends on environment
    import yaml as _yaml
except ImportError:  # pragma: no cover
    _yaml = None


class YAMLError(ValueError):
    pass


def load_file(path):
    with open(path, "rt", encoding="utf-8") as f:
        text = f.read()
    if _yaml is not None:
        try:
            return _yaml.safe_load(text)
        except _yaml.YAMLError as e:
            raise YAMLError(str(e))
    return parse(text)


# ------------------------------------------------------------------ fallback

_INT = re.compile(r"^[-+]?(0|[1-9][0-9_]*)$")
_FLOAT = re.compile(r"^[-+]?(\d[\d_]*)?\.?\d*([eE][-+]?\d+)?$")


def _strip_comment(line):
    out = []
    quote = None
    prev = " "
    for ch in line:
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'" and (prev in " :-[{," or not out):
            quote = ch
        elif ch == "#" and prev in " \t":
            break
        out.append(ch)
        prev = ch
    return "".join(out).rstrip()


def _split_flow(s):
    items, depth, quote, cur = [], 0, None, []
    for ch in s:
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in "\"'":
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


def _scalar(s):
    s = s.strip()
    if s == "":
        return None
    if s[0] == '"' and s.endswith('"') and len(s) >= 2:
        return bytes(s[1:-1], "utf-8").decode("unicode_escape")
    if s[0] == "'" and s.endswith("'") and len(s) >= 2:
        return s[1:-1].replace("''", "'")
    if s.startswith("[") and s.endswith("]"):
        return [_scalar(x) for x in _split_flow(s[1:-1])]
    if s.startswith("{") and s.endswith("}"):
        d = {}
        for item in _split_flow(s[1:-1]):
            k, _, v = _split_key(item) or (item, None, "")
            d[_scalar(k)] = _scalar(v)
        return d
    low = s.lower()
    if low in ("null", "~"):
        return None
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if _INT.match(s):
        return int(s.replace("_", ""))
    if any(c.isdigit() for c in s) and _FLOAT.match(s):
        try:
            return float(s.replace("_", ""))
        except ValueError:
            pass
    if low in (".inf", "+.inf"):
        return float("inf")
    if low == "-.inf":
        return float("-inf")
    if low == ".nan":
        return float("nan")
    return s


def _split_key(text):
    """Split 'key: value' -> (key, ':', value) or None if not a mapping entry."""
    quote = None
    for i, ch in enumerate(text):
        if quote:
            if ch == quote:
                quote = None
            continue
        if ch in "\"'" and i == 0:
            quote = ch
            continue
        if ch == ":" and (i + 1 == len(text) or text[i + 1] in " \t"):
            return text[:i].strip(), ":", text[i + 1:].strip()
    return None


def parse(text):
    lines = []
    for raw in text.splitlines():
        if raw.strip() in ("---", "..."):
            continue
        line = _strip_comment(raw.replace("\t", "    "))
        if line.strip():
            lines.append((len(line) - len(line.lstrip(" ")), line.strip()))
    if not lines:
        return None
    value, pos = _parse_block(lines, 0, lines[0][0])
    if pos != len(lines):
        raise YAMLError(f"unexpected content: {lines[pos][1]!r}")
    return value


def _parse_block(lines, pos, indent):
    if lines[pos][1].startswith("- ") or lines[pos][1] == "-":
        return _parse_seq(lines, pos, indent)
    if _split_key(lines[pos][1]) is not None:
        return _parse_map(lines, pos, indent)
    return _scalar(lines[pos][1]), pos + 1


def _parse_value(lines, pos, indent, rest):
    """Value after 'key:' (rest) whose children are indented > indent."""
    if rest != "":
        return _scalar(rest), pos
    if pos < len(lines):
        ind, txt = lines[pos]
        if ind > indent or (ind == indent and txt.startswith("-")):
            return _parse_block(lines, pos, ind)
    return None, pos


def _parse_map(lines, pos, indent):
    result = {}
    while pos < len(lines):
        ind, txt = lines[pos]
        if ind < indent:
            break
        if ind > indent:
            raise YAMLError(f"bad indentation: {txt!r}")
        kv = _split_key(txt)
        if kv is None:
            raise YAMLError(f"expected mapping entry: {txt!r}")
        key, _, rest = kv
        value, pos = _parse_value(lines, pos + 1, indent, rest)
        result[_scalar(key)] = value
    return result, pos


def _parse_seq(lines, pos, indent):
    result = []
    while pos < len(lines):
        ind, txt = lines[pos]
        if ind < indent or not (txt.startswith("- ") or txt == "-"):
            break
        if ind > indent:
            raise YAMLError(f"bad indentation: {txt!r}")
        body = txt[1:].strip()
        if body == "":
            value, pos = _parse_value(lines, pos + 1, indent, "")
            result.append(value)
            continue
        child_indent = indent + (len(txt) - len(body))
        if _split_key(body) is not None and not body.startswith(("[", "{")):
            # inline mapping start: rewrite as a block at child indent
            sub = [(child_indent, body)]
            j = pos + 1
            while j < len(lines) and lines[j][0] >= child_indent:
                sub.append(lines[j])
                j += 1
            value, used = _parse_map(sub, 0, child_indent)
            if used != len(sub):
                raise YAMLError(f"bad sequence item: {body!r}")
            result.append(value)
            pos = j
        else:
            result.append(_scalar(body))
            pos += 1
    return result, pos
