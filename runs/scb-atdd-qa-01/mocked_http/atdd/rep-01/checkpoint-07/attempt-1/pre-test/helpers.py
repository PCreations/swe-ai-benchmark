"""Extra template helpers: JSON/XML queries, hashing, regex and misc."""
import hashlib
import hmac
import json
import re
import uuid
import xml.etree.ElementTree as ET

import re2compat


class HelperError(Exception):
    pass


def _s(v):
    # Imported lazily to avoid a circular import with gotemplate.
    from gotemplate import to_str
    return to_str(v)


# ---------------------------------------------------------------------------
# XPath-style queries (jsonPath / xmlPath)
# ---------------------------------------------------------------------------

def _scalar_text(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return _s(v)
    return str(v)


def _json_to_element(tag, value):
    el = ET.Element(tag)
    if isinstance(value, dict):
        for k, v in value.items():
            el.append(_json_to_element(str(k), v))
    elif isinstance(value, list):
        for v in value:
            el.append(_json_to_element("element", v))
    else:
        el.text = _scalar_text(value)
    return el


def _xpath_first(doc, expr):
    """Evaluate an XPath-ish expression against a document wrapper element."""
    expr = expr.strip()
    if not expr:
        return None
    if expr.startswith("//"):
        path = ".//" + expr[2:]
    elif expr.startswith("/"):
        path = "./" + expr[1:]
    elif expr.startswith("."):
        path = expr
    else:
        path = "./" + expr
    # ElementTree does not support "//" in the middle of a path written as
    # "a//b" with a leading "./"? It does; but strip trailing "/" for safety.
    path = path.rstrip("/") or "."
    try:
        return doc.find(path)
    except (SyntaxError, KeyError, ValueError) as e:
        raise HelperError("invalid xpath %r: %s" % (expr, e))


def _inner_text(el):
    return "".join(el.itertext())


def json_path(expr, data):
    data = _s(data)
    if not data.strip():
        return ""
    try:
        value = json.loads(data)
    except ValueError as e:
        raise HelperError("invalid json: %s" % e)
    doc = _json_to_element("#document", value)
    el = _xpath_first(doc, _s(expr))
    return "" if el is None else _inner_text(el)


def xml_path(expr, data):
    data = _s(data)
    if not data.strip():
        return ""
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise HelperError("invalid xml: %s" % e)
    doc = ET.Element("#document")
    doc.append(root)
    el = _xpath_first(doc, _s(expr))
    return "" if el is None else _inner_text(el)


# ---------------------------------------------------------------------------
# gJsonPath (gjson-style dot notation)
# ---------------------------------------------------------------------------

_MISSING = object()


def _split_path(path):
    parts, cur, i = [], [], 0
    while i < len(path):
        c = path[i]
        if c == "\\" and i + 1 < len(path):
            cur.append(path[i + 1])
            i += 2
            continue
        if c == ".":
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    parts.append("".join(cur))
    return parts


def _wild_match(pattern, key):
    rx = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern)
    return re.fullmatch(rx, key, re.S) is not None


def _gget(value, parts):
    if not parts:
        return value
    head, rest = parts[0], parts[1:]
    if isinstance(value, list):
        if head == "#":
            if not rest:
                return len(value)
            out = []
            for item in value:
                r = _gget(item, rest)
                if r is not _MISSING:
                    out.append(r)
            return out
        if head.isdigit():
            idx = int(head)
            if idx < len(value):
                return _gget(value[idx], rest)
        return _MISSING
    if isinstance(value, dict):
        if "*" in head or "?" in head:
            for k, v in value.items():
                if _wild_match(head, k):
                    return _gget(v, rest)
            return _MISSING
        if head in value:
            return _gget(value[head], rest)
        return _MISSING
    return _MISSING


def _gjson_str(v):
    if v is _MISSING or v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return json.dumps(v)
    return json.dumps(v, separators=(",", ":"), ensure_ascii=False)


def gjson_path(expr, data):
    data = _s(data)
    if not data.strip():
        return ""
    try:
        value = json.loads(data)
    except ValueError as e:
        raise HelperError("invalid json: %s" % e)
    expr = _s(expr)
    if expr == "":
        return ""
    return _gjson_str(_gget(value, _split_path(expr)))


# ---------------------------------------------------------------------------
# Misc
# ---------------------------------------------------------------------------

def uuidv5(data):
    return str(uuid.uuid5(uuid.NAMESPACE_OID, _s(data)))


def regex_find_all_submatch(pattern, s):
    m = re2compat.compile(_s(pattern)).search(_s(s))
    if not m:
        return []
    return [m.group(0)] + [g if g is not None else "" for g in m.groups()]


def regex_find_first_submatch(pattern, s):
    m = re2compat.compile(_s(pattern)).search(_s(s))
    if not m or not m.groups():
        return ""
    g = m.group(1)
    return "" if g is None else g


def hmac_sha256(secret, data):
    return hmac.new(_s(secret).encode("utf-8"), _s(data).encode("utf-8"), hashlib.sha256).hexdigest()


def is_last_index(index, array):
    from gotemplate import to_int
    try:
        n = len(array)
    except TypeError:
        return False
    return to_int(index) == n - 1


def html_escape_string(s):
    s = _s(s)
    return (s.replace("&", "&amp;").replace("'", "&#39;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&#34;").replace("\x00", "�"))


HELPERS = {
    "jsonPath": json_path,
    "gJsonPath": gjson_path,
    "xmlPath": xml_path,
    "uuidv5": uuidv5,
    "regexFindAllSubmatch": regex_find_all_submatch,
    "regexFindFirstSubmatch": regex_find_first_submatch,
    "hmacSHA256": hmac_sha256,
    "isLastIndex": is_last_index,
    "htmlEscapeString": html_escape_string,
}
