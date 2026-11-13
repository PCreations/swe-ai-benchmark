"""Extra template helpers: JSON/XML queries, hashing, regex helpers."""

import hashlib
import hmac
import json
import re
import uuid
import xml.etree.ElementTree as ET

from gotemplate import FUNCS, TemplateError, fmt_float, fmt_value, to_int


def _s(v):
    if v is None:
        return ""
    return fmt_value(v)


# ---------------------------------------------------------------------------
# XPath helpers (on top of ElementTree's limited XPath support)
# ---------------------------------------------------------------------------

def _xpath_find(doc, expr):
    """Evaluate expr against a document wrapper element; return first match."""
    expr = expr.strip()
    if expr.startswith("//"):
        path = ".//" + expr[2:]
    elif expr.startswith("/"):
        path = "./" + expr[1:]
    elif expr.startswith("."):
        path = expr
    else:
        path = "./" + expr
    path = path.rstrip("/") or "."
    # text() steps: select parent and return its text
    text_only = False
    if path.endswith("/text()"):
        path = path[: -len("/text()")]
        text_only = True
    try:
        el = doc.find(path)
    except (SyntaxError, KeyError, TypeError) as e:
        raise TemplateError(f"invalid xpath {expr!r}: {e}")
    if el is None:
        return ""
    if text_only:
        return el.text or ""
    return "".join(el.itertext())


def xml_path(expr, data):
    data = _s(data)
    if data.strip() == "":
        return ""
    try:
        root = ET.fromstring(data.encode("utf-8"))
    except ET.ParseError as e:
        raise TemplateError(f"invalid XML: {e}")
    doc = ET.Element("__document__")
    doc.append(root)
    return _xpath_find(doc, _s(expr))


def _json_scalar_text(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return fmt_float(v)
    return str(v)


def _json_to_xml(parent, v):
    if isinstance(v, dict):
        for k, child in v.items():
            el = ET.SubElement(parent, str(k))
            _json_to_xml(el, child)
    elif isinstance(v, list):
        for child in v:
            el = ET.SubElement(parent, "element")
            _json_to_xml(el, child)
    else:
        parent.text = _json_scalar_text(v)


def json_path(expr, data):
    data = _s(data)
    if data.strip() == "":
        return ""
    try:
        v = json.loads(data)
    except ValueError as e:
        raise TemplateError(f"invalid JSON: {e}")
    doc = ET.Element("__document__")
    _json_to_xml(doc, v)
    return _xpath_find(doc, _s(expr))


# ---------------------------------------------------------------------------
# gjson-like dot path
# ---------------------------------------------------------------------------

_MISSING = object()


def _split_gjson_path(path):
    parts, cur, i = [], [], 0
    while i < len(path):
        ch = path[i]
        if ch == "\\" and i + 1 < len(path):
            cur.append(path[i + 1])
            i += 2
            continue
        if ch == ".":
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
        i += 1
    parts.append("".join(cur))
    return parts


def _wild_match(pattern, key):
    rx = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern)
    return re.fullmatch(rx, key, re.S) is not None


def _gjson_get(v, parts):
    if not parts:
        return v
    p, rest = parts[0], parts[1:]
    if isinstance(v, list):
        if p == "#":
            if not rest:
                return len(v)
            out = []
            for item in v:
                r = _gjson_get(item, rest)
                if r is not _MISSING:
                    out.append(r)
            return out
        if p.isdigit():
            i = int(p)
            if i >= len(v):
                return _MISSING
            return _gjson_get(v[i], rest)
        return _MISSING
    if isinstance(v, dict):
        if p in v:
            return _gjson_get(v[p], rest)
        if "*" in p or "?" in p:
            for k in v:
                if _wild_match(p, k):
                    return _gjson_get(v[k], rest)
        return _MISSING
    return _MISSING


def _json_raw(v):
    if isinstance(v, float):
        return fmt_float(v)
    if isinstance(v, (bool, int)) or v is None:
        return json.dumps(v)
    if isinstance(v, list):
        return "[" + ",".join(_json_raw(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ",".join(json.dumps(k, ensure_ascii=False) + ":" + _json_raw(x)
                              for k, x in v.items()) + "}"
    return json.dumps(v, ensure_ascii=False)


def gjson_path(expr, data):
    data = _s(data)
    if data.strip() == "":
        return ""
    try:
        v = json.loads(data)
    except ValueError as e:
        raise TemplateError(f"invalid JSON: {e}")
    expr = _s(expr)
    if expr == "":
        return ""
    r = _gjson_get(v, _split_gjson_path(expr))
    if r is _MISSING or r is None:
        return ""
    if isinstance(r, str):
        return r
    return _json_raw(r)


# ---------------------------------------------------------------------------
# Misc
# ---------------------------------------------------------------------------

def _compile_re(pattern):
    try:
        return re.compile(_s(pattern))
    except re.error as e:
        raise TemplateError(f"invalid regex {pattern!r}: {e}")


def regex_find_all_submatch(pattern, s):
    m = _compile_re(pattern).search(_s(s))
    if not m:
        return []
    return [m.group(0)] + [g if g is not None else "" for g in m.groups()]


def regex_find_first_submatch(pattern, s):
    m = _compile_re(pattern).search(_s(s))
    if not m or not m.groups():
        return ""
    return m.group(1) or ""


def hmac_sha256(secret, data):
    return hmac.new(_s(secret).encode("utf-8"), _s(data).encode("utf-8"), hashlib.sha256).hexdigest()


def is_last_index(index, array):
    try:
        n = len(array)
    except TypeError:
        raise TemplateError(f"isLastIndex: not an array: {type(array).__name__}")
    return to_int(index) == n - 1


def html_escape_string(s):
    s = _s(s)
    return (s.replace("&", "&amp;").replace("'", "&#39;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&#34;"))


FUNCS.update({
    "jsonPath": json_path,
    "gJsonPath": gjson_path,
    "xmlPath": xml_path,
    "uuidv5": lambda data: str(uuid.uuid5(uuid.NAMESPACE_OID, _s(data))),
    "regexFindAllSubmatch": regex_find_all_submatch,
    "regexFindFirstSubmatch": regex_find_first_submatch,
    "hmacSHA256": hmac_sha256,
    "isLastIndex": is_last_index,
    "htmlEscapeString": html_escape_string,
})
