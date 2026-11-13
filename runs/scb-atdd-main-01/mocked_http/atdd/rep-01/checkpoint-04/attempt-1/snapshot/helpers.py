"""Extra template helpers: JSON/XML queries, hashing, regex, misc."""

import fnmatch
import hashlib
import hmac
import json
import re
import uuid
import xml.etree.ElementTree as ET

import xpath

_NOT_FOUND = object()


class HelperError(ValueError):
    pass


def _s(v):
    from gotemplate import to_str
    return to_str(v)


# ---------------------------------------------------------------------------
# XPath-style queries
# ---------------------------------------------------------------------------

def json_path(expr, data):
    data = _s(data)
    if data.strip() == "":
        return ""
    try:
        root = xpath.from_json(data)
    except ValueError:
        return ""
    try:
        return xpath.query_text(_s(expr), root)
    except xpath.XPathError as e:
        raise HelperError("jsonPath: %s" % e)


def xml_path(expr, data):
    data = _s(data)
    if data.strip() == "":
        return ""
    try:
        root = xpath.from_xml(data)
    except ET.ParseError:
        return ""
    try:
        return xpath.query_text(_s(expr), root)
    except xpath.XPathError as e:
        raise HelperError("xmlPath: %s" % e)


# ---------------------------------------------------------------------------
# gjson-style dot paths
# ---------------------------------------------------------------------------

def _split_path(path):
    parts, cur, i = [], [], 0
    while i < len(path):
        ch = path[i]
        if ch == "\\" and i + 1 < len(path):
            cur.append("\\" + path[i + 1])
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


def _has_wild(comp):
    i = 0
    while i < len(comp):
        if comp[i] == "\\":
            i += 2
            continue
        if comp[i] in "*?":
            return True
        i += 1
    return False


def _unescape(comp):
    return re.sub(r"\\(.)", r"\1", comp)


def _wild_re(comp):
    out = []
    i = 0
    while i < len(comp):
        ch = comp[i]
        if ch == "\\" and i + 1 < len(comp):
            out.append(re.escape(comp[i + 1]))
            i += 2
            continue
        out.append(".*" if ch == "*" else "." if ch == "?" else re.escape(ch))
        i += 1
    return re.compile("^" + "".join(out) + "$", re.S)


def _gget(v, comps):
    if not comps:
        return v
    c, rest = comps[0], comps[1:]
    if isinstance(v, list):
        if c == "#":
            if not rest:
                return xpath.RawNum(str(len(v)))
            out = []
            for item in v:
                r = _gget(item, rest)
                if r is not _NOT_FOUND:
                    out.append(r)
            return out
        if c.isdigit():
            i = int(c)
            return _gget(v[i], rest) if i < len(v) else _NOT_FOUND
        return _NOT_FOUND
    if isinstance(v, dict):
        if _has_wild(c):
            rx = _wild_re(c)
            for k in v:
                if rx.match(k):
                    return _gget(v[k], rest)
            return _NOT_FOUND
        k = _unescape(c)
        if k in v:
            return _gget(v[k], rest)
        return _NOT_FOUND
    return _NOT_FOUND


def g_json_path(expr, data):
    data = _s(data)
    if data.strip() == "":
        return ""
    try:
        doc = xpath.json_loads(data)
    except ValueError as e:
        raise HelperError("gJsonPath: invalid JSON: %s" % e)
    path = _s(expr)
    if path == "":
        return ""
    r = _gget(doc, _split_path(path))
    if r is _NOT_FOUND or r is None:
        return ""
    if r is True:
        return "true"
    if r is False:
        return "false"
    if isinstance(r, xpath.RawNum):
        return str(r)
    if isinstance(r, str):
        return r
    return xpath.json_dumps(r)


# ---------------------------------------------------------------------------
# Misc
# ---------------------------------------------------------------------------

def uuidv5(data):
    return str(uuid.uuid5(uuid.NAMESPACE_OID, _s(data)))


def _compile(pattern):
    try:
        return re.compile(_s(pattern))
    except re.error as e:
        raise HelperError("invalid regex %r: %s" % (_s(pattern), e))


def regex_find_all_submatch(pattern, s):
    m = _compile(pattern).search(_s(s))
    if not m:
        return []
    return [m.group(0)] + [g if g is not None else "" for g in m.groups()]


def regex_find_first_submatch(pattern, s):
    m = _compile(pattern).search(_s(s))
    if not m or not m.groups():
        return ""
    g = m.group(1)
    return g if g is not None else ""


def hmac_sha256(secret, data):
    return hmac.new(_s(secret).encode("utf-8"), _s(data).encode("utf-8"),
                    hashlib.sha256).hexdigest()


def is_last_index(index, array):
    from gotemplate import to_int
    try:
        n = len(array)
    except TypeError:
        raise HelperError("isLastIndex: argument is not an array")
    return to_int(index) == n - 1


def html_escape_string(s):
    out = []
    for ch in _s(s):
        if ch == "<":
            out.append("&lt;")
        elif ch == ">":
            out.append("&gt;")
        elif ch == "&":
            out.append("&amp;")
        elif ch == '"':
            out.append("&#34;")
        elif ch == "'":
            out.append("&#39;")
        elif ch == "\0":
            out.append("�")
        else:
            out.append(ch)
    return "".join(out)


FUNCS = {
    "jsonPath": json_path,
    "gJsonPath": g_json_path,
    "xmlPath": xml_path,
    "uuidv5": uuidv5,
    "regexFindAllSubmatch": regex_find_all_submatch,
    "regexFindFirstSubmatch": regex_find_first_submatch,
    "hmacSHA256": hmac_sha256,
    "isLastIndex": is_last_index,
    "htmlEscapeString": html_escape_string,
}


def _redis_do(*args):
    from redisstore import redis_do
    return redis_do(*args)


FUNCS["redisDo"] = _redis_do
