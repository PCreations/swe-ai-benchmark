"""Extra template helpers (jsonPath, gJsonPath, xmlPath, uuidv5, ...).

Importing this module registers the helpers in gotemplate.BUILTINS.
"""
import hashlib
import hmac
import json
import re
import uuid

import gotemplate
import xpath
from gotemplate import TemplateError, _strval, _toint


# --------------------------------------------------------------------- jsonPath / xmlPath


def json_path(expr, data):
    data = _strval(data)
    if data.strip() == "":
        return ""
    try:
        value = json.loads(data)
    except ValueError as e:
        raise TemplateError("jsonPath: invalid JSON: %s" % e)
    try:
        return xpath.query_first_text(_strval(expr), xpath.json_tree(value))
    except xpath.XPathError as e:
        raise TemplateError("jsonPath: %s" % e)


def xml_path(expr, data):
    data = _strval(data)
    if data.strip() == "":
        return ""
    try:
        tree = xpath.xml_tree(data)
    except Exception as e:
        raise TemplateError("xmlPath: invalid XML: %s" % e)
    try:
        return xpath.query_first_text(_strval(expr), tree)
    except xpath.XPathError as e:
        raise TemplateError("xmlPath: %s" % e)


# --------------------------------------------------------------------- gJsonPath


class _Raw(str):
    """A JSON number kept in its original textual form."""


_MISSING = object()


def _split_path(path):
    parts = []
    cur = []
    i = 0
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
    if "*" not in pattern and "?" not in pattern:
        return pattern == key
    rx = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern)
    return re.fullmatch(rx, key, re.S) is not None


def _gget(value, parts):
    if not parts:
        return value
    part, rest = parts[0], parts[1:]
    if isinstance(value, list):
        if part == "#":
            if not rest:
                return len(value)
            out = []
            for item in value:
                r = _gget(item, rest)
                if r is not _MISSING:
                    out.append(r)
            return out
        if part.isdigit():
            idx = int(part)
            if idx < len(value):
                return _gget(value[idx], rest)
        return _MISSING
    if isinstance(value, dict):
        if part in value:
            return _gget(value[part], rest)
        for k, v in value.items():
            if _wild_match(part, k):
                return _gget(v, rest)
        return _MISSING
    return _MISSING


def _gjson_text(v):
    if v is None:
        return ""
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, (_Raw, int)) and not isinstance(v, bool):
        return str(v)
    if isinstance(v, str):
        return v
    return _gjson_raw(v)


def _gjson_raw(v):
    if isinstance(v, _Raw):
        return str(v)
    if isinstance(v, bool) or v is None:
        return json.dumps(v)
    if isinstance(v, int):
        return str(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, list):
        return "[" + ",".join(_gjson_raw(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ",".join(json.dumps(k, ensure_ascii=False) + ":" + _gjson_raw(x)
                              for k, x in v.items()) + "}"
    return json.dumps(v)


def gjson_path(expr, data):
    data = _strval(data)
    if data.strip() == "":
        return ""
    try:
        value = json.loads(data, parse_float=_Raw, parse_int=_Raw)
    except ValueError as e:
        raise TemplateError("gJsonPath: invalid JSON: %s" % e)
    path = _strval(expr)
    if path == "":
        return ""
    r = _gget(value, _split_path(path))
    if r is _MISSING:
        return ""
    return _gjson_text(r)


# --------------------------------------------------------------------- misc


def uuidv5(data):
    return str(uuid.uuid5(uuid.NAMESPACE_OID, _strval(data)))


def _compile(pattern):
    try:
        return re.compile(_strval(pattern))
    except re.error as e:
        raise TemplateError("invalid regex: %s" % e)


def regex_find_all_submatch(pattern, s):
    m = _compile(pattern).search(_strval(s))
    if not m:
        return []
    return [m.group(0)] + [g if g is not None else "" for g in m.groups()]


def regex_find_first_submatch(pattern, s):
    m = _compile(pattern).search(_strval(s))
    if not m or not m.groups():
        return ""
    g = m.group(1)
    return g if g is not None else ""


def hmac_sha256(secret, data):
    return hmac.new(_strval(secret).encode("utf-8"), _strval(data).encode("utf-8"),
                    hashlib.sha256).hexdigest()


def is_last_index(index, array):
    try:
        n = len(array)
    except TypeError:
        return False
    return _toint(index) == n - 1


def html_escape_string(s):
    s = _strval(s)
    return (s.replace("&", "&amp;").replace("'", "&#39;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&#34;"))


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

gotemplate.BUILTINS.update(HELPERS)
