"""Extra template helpers: jsonPath, gJsonPath, xmlPath, uuidv5, regex, hmac..."""
import hashlib
import hmac
import json
import re
import uuid
import xml.etree.ElementTree as ET

from gotemplate import TemplateError, go_float, strval, to_int64

try:
    import elementpath
except ImportError:  # pragma: no cover
    elementpath = None


def _s(v):
    if v is None:
        return ""
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    if isinstance(v, str):
        return v
    return strval(v)


# ---------------------------------------------------------------------------
# XPath helpers
# ---------------------------------------------------------------------------

_WRAP = "__hmock_root__"


def _num_text(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if v.is_integer() and abs(v) < 1e21:
            return str(int(v))
        return repr(v)
    return str(v)


def _json_to_tree(value, elem):
    if isinstance(value, dict):
        for k, v in value.items():
            child = ET.SubElement(elem, str(k))
            _json_to_tree(v, child)
    elif isinstance(value, list):
        for v in value:
            child = ET.SubElement(elem, "")
            _json_to_tree(v, child)
    elif value is None:
        pass
    elif isinstance(value, str):
        elem.text = value
    else:
        elem.text = _num_text(value)


def _inner_text(e):
    return "".join(e.itertext())


def _xpath_result(res):
    if isinstance(res, list):
        if not res:
            return ""
        res = res[0]
    if res is None:
        return ""
    if hasattr(res, "itertext"):
        return _inner_text(res)
    if isinstance(res, tuple) and len(res) == 2:  # attribute (name, value)
        return _s(res[1])
    if isinstance(res, bool):
        return "true" if res else "false"
    if isinstance(res, float):
        return go_float(res)
    return _s(res)


def _select(root, expr):
    if elementpath is None:
        raise TemplateError("xpath support unavailable")
    try:
        return elementpath.select(root, expr)
    except Exception as e:
        raise TemplateError("invalid xpath expression %r: %s" % (expr, e))


def json_path(expr, data):
    expr = _s(expr)
    data = _s(data)
    if data.strip() == "":
        return ""
    try:
        value = json.loads(data)
    except ValueError as e:
        raise TemplateError("jsonPath: invalid JSON: %s" % e)
    root = ET.Element(_WRAP)
    _json_to_tree(value, root)
    e = expr.strip()
    if e.startswith("/") and not e.startswith("//"):
        e = "/" + _WRAP + e
    return _xpath_result(_select(root, e))


def _strip_ns(root):
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
        for k in list(el.attrib):
            if "}" in k:
                el.attrib[k.split("}", 1)[1]] = el.attrib.pop(k)
    return root


def xml_path(expr, data):
    expr = _s(expr)
    data = _s(data)
    if data.strip() == "":
        return ""
    try:
        root = ET.fromstring(data.strip().encode("utf-8"))
    except ET.ParseError as e:
        raise TemplateError("xmlPath: invalid XML: %s" % e)
    _strip_ns(root)
    tree = ET.ElementTree(root)
    return _xpath_result(_select(tree, expr.strip()))


# ---------------------------------------------------------------------------
# gjson-style dot paths
# ---------------------------------------------------------------------------

class _JNode(object):
    __slots__ = ("kind", "value", "raw")

    def __init__(self, kind, value, raw):
        self.kind = kind    # 'obj', 'arr', 'str', 'num', 'true', 'false', 'null'
        self.value = value  # list of (key, node) for obj, list of nodes for arr
        self.raw = raw


class _RawParser(object):
    _ws = " \t\r\n"
    _num = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?")

    def __init__(self, s):
        self.s = s
        self.i = 0

    def err(self):
        raise ValueError("invalid JSON at offset %d" % self.i)

    def skip(self):
        s, n = self.s, len(self.s)
        while self.i < n and s[self.i] in self._ws:
            self.i += 1

    def parse_all(self):
        self.skip()
        node = self.value()
        self.skip()
        if self.i != len(self.s):
            self.err()
        return node

    def value(self):
        self.skip()
        s = self.s
        if self.i >= len(s):
            self.err()
        c = s[self.i]
        start = self.i
        if c == "{":
            self.i += 1
            items = []
            self.skip()
            if self.i < len(s) and s[self.i] == "}":
                self.i += 1
                return _JNode("obj", items, s[start:self.i])
            while True:
                self.skip()
                if self.i >= len(s) or s[self.i] != '"':
                    self.err()
                k = self.string()
                self.skip()
                if self.i >= len(s) or s[self.i] != ":":
                    self.err()
                self.i += 1
                v = self.value()
                items.append((k, v))
                self.skip()
                if self.i < len(s) and s[self.i] == ",":
                    self.i += 1
                    continue
                if self.i < len(s) and s[self.i] == "}":
                    self.i += 1
                    return _JNode("obj", items, s[start:self.i])
                self.err()
        if c == "[":
            self.i += 1
            items = []
            self.skip()
            if self.i < len(s) and s[self.i] == "]":
                self.i += 1
                return _JNode("arr", items, s[start:self.i])
            while True:
                items.append(self.value())
                self.skip()
                if self.i < len(s) and s[self.i] == ",":
                    self.i += 1
                    continue
                if self.i < len(s) and s[self.i] == "]":
                    self.i += 1
                    return _JNode("arr", items, s[start:self.i])
                self.err()
        if c == '"':
            v = self.string()
            return _JNode("str", v, s[start:self.i])
        for lit in ("true", "false", "null"):
            if s.startswith(lit, self.i):
                self.i += len(lit)
                return _JNode(lit, None, lit)
        m = self._num.match(s, self.i)
        if not m:
            self.err()
        self.i = m.end()
        return _JNode("num", m.group(0), m.group(0))

    def string(self):
        s = self.s
        start = self.i
        self.i += 1
        n = len(s)
        while self.i < n:
            c = s[self.i]
            if c == "\\":
                self.i += 2
                continue
            if c == '"':
                self.i += 1
                try:
                    return json.loads(s[start:self.i])
                except ValueError:
                    self.err()
            if ord(c) < 0x20:
                self.err()
            self.i += 1
        self.err()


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
            parts.append(("".join(cur), True))
            cur = []
        else:
            cur.append(c)
        i += 1
    parts.append(("".join(cur), True))
    return [p for p, _ in parts]


def _wild_match(pattern, key):
    rx = "".join(".*" if ch == "*" else "." if ch == "?" else re.escape(ch) for ch in pattern)
    return re.match("^" + rx + "$", key, re.S) is not None


def _has_wild(p):
    return "*" in p or "?" in p


def _get(node, parts):
    if node is None:
        return None
    if not parts:
        return node
    p, rest = parts[0], parts[1:]
    if node.kind == "arr":
        if p == "#":
            if not rest:
                return _JNode("num", str(len(node.value)), str(len(node.value)))
            results = []
            for item in node.value:
                r = _get(item, rest)
                if r is not None:
                    results.append(r)
            raw = "[" + ",".join(r.raw for r in results) + "]"
            return _JNode("arr", results, raw)
        if p.isdigit():
            idx = int(p)
            if idx < len(node.value):
                return _get(node.value[idx], rest)
        return None
    if node.kind == "obj":
        if _has_wild(p):
            for k, v in node.value:
                if _wild_match(p, k):
                    return _get(v, rest)
            return None
        for k, v in node.value:
            if k == p:
                return _get(v, rest)
        return None
    return None


def _jnode_str(node):
    if node is None:
        return ""
    if node.kind == "str":
        return node.value
    if node.kind == "null":
        return ""
    return node.raw


def gjson_path(expr, data):
    expr = _s(expr)
    data = _s(data)
    if data.strip() == "":
        return ""
    try:
        root = _RawParser(data).parse_all()
    except ValueError as e:
        raise TemplateError("gJsonPath: invalid JSON: %s" % e)
    if expr == "":
        return ""
    if expr in ("@this", "@"):
        return _jnode_str(root)
    return _jnode_str(_get(root, _split_path(expr)))


# ---------------------------------------------------------------------------
# misc
# ---------------------------------------------------------------------------

def _compile(pattern):
    try:
        return re.compile(_s(pattern))
    except re.error as e:
        raise TemplateError("error parsing regexp: %s" % e)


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
    try:
        n = len(array)
    except TypeError:
        raise TemplateError("isLastIndex: value has no length")
    return to_int64(index) == n - 1


def html_escape_string(s):
    s = _s(s)
    return (s.replace("&", "&amp;").replace("'", "&#39;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&#34;"))


def uuidv5(data):
    return str(uuid.uuid5(uuid.NAMESPACE_OID, _s(data)))


def register(funcs):
    funcs.update({
        "jsonPath": json_path,
        "gJsonPath": gjson_path,
        "xmlPath": xml_path,
        "uuidv5": uuidv5,
        "regexFindAllSubmatch": regex_find_all_submatch,
        "regexFindFirstSubmatch": regex_find_first_submatch,
        "hmacSHA256": hmac_sha256,
        "isLastIndex": is_last_index,
        "htmlEscapeString": html_escape_string,
    })
