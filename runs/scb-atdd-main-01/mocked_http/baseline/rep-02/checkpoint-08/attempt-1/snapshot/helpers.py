"""Extra template helpers: jsonPath, gJsonPath, xmlPath, uuidv5, regex, hmac..."""
import fnmatch
import hashlib
import hmac
import json
import re
import uuid
from decimal import Decimal

from lxml import etree

from gotmpl import TemplateError, strval


def _s(v):
    if v is None:
        return ''
    if isinstance(v, bytes):
        return v.decode('utf-8', 'replace')
    return strval(v)


def _fmt_float(f):
    """Go strconv.FormatFloat(f, 'f', -1, 64)."""
    if f != f or f in (float('inf'), float('-inf')):
        return str(f)
    if f == int(f) and abs(f) < 1e21:
        return str(int(f))
    d = Decimal(repr(float(f)))
    s = format(d, 'f')
    if '.' in s:
        s = s.rstrip('0').rstrip('.')
    return s


# ---------------------------------------------------------------------------
# XPath helpers (lxml)
# ---------------------------------------------------------------------------

_XP_TOKEN = re.compile(r'("[^"]*"|\'[^\']*\')')
_XP_PREFIX = re.compile(r'(?<![\w:.\-$@])([A-Za-z_][\w.\-]*):(?!:)(?=[A-Za-z_*])')


def _strip_prefixes(expr):
    parts = _XP_TOKEN.split(expr)
    for i in range(0, len(parts), 2):
        parts[i] = _XP_PREFIX.sub('', parts[i])
    return ''.join(parts)


def _inner_text(node):
    if isinstance(node, etree._Element):
        return ''.join(node.itertext())
    if isinstance(node, bool):
        return 'true' if node else 'false'
    if isinstance(node, float):
        return _fmt_float(node)
    return str(node)


def _xpath_first(tree, expr):
    try:
        res = tree.xpath(expr)
    except etree.XPathError as e:
        raise TemplateError('invalid xpath %r: %s' % (expr, e))
    if isinstance(res, list):
        if not res:
            return ''
        return _inner_text(res[0])
    return _inner_text(res)


def _strip_ns(root):
    for el in root.iter():
        if isinstance(el.tag, str) and '}' in el.tag:
            el.tag = el.tag.split('}', 1)[1]
        for k in list(el.attrib):
            if '}' in k:
                v = el.attrib.pop(k)
                el.attrib[k.split('}', 1)[1]] = v
    etree.cleanup_namespaces(root)


def xml_path(expr, data):
    expr = _s(expr)
    data = _s(data)
    if data.strip() == '':
        return ''
    try:
        parser = etree.XMLParser(recover=True, resolve_entities=False, no_network=True)
        root = etree.fromstring(data.strip().encode('utf-8'), parser)
    except Exception as e:
        raise TemplateError('invalid xml: %s' % e)
    if root is None:
        raise TemplateError('invalid xml')
    _strip_ns(root)
    return _xpath_first(etree.ElementTree(root), _strip_prefixes(expr))


_DOC = '_jsonroot_'
_NAME_RE = re.compile(r'^[A-Za-z_][\w.\-]*$')


def _json_text(v):
    if v is None:
        return ''
    if isinstance(v, bool):
        return 'true' if v else 'false'
    if isinstance(v, float):
        return _fmt_float(v)
    return str(v)


def _build_json(parent, v):
    if isinstance(v, dict):
        for k, x in v.items():
            name = k if _NAME_RE.match(k) and not k.lower().startswith('xml') else None
            if name is None:
                continue
            child = etree.SubElement(parent, name)
            _build_json(child, x)
    elif isinstance(v, list):
        for x in v:
            child = etree.SubElement(parent, 'element')
            _build_json(child, x)
    else:
        parent.text = _json_text(v)


def json_path(expr, data):
    expr = _s(expr).strip()
    data = _s(data)
    if data.strip() == '':
        return ''
    try:
        obj = json.loads(data)
    except Exception as e:
        raise TemplateError('invalid json: %s' % e)
    root = etree.Element(_DOC)
    _build_json(root, obj)
    tree = etree.ElementTree(root)
    if expr.startswith('/') and not expr.startswith('//'):
        expr = '/' + _DOC + expr
    elif expr in ('', '.'):
        return _inner_text(root)
    try:
        res = root.xpath(expr)
    except etree.XPathError as e:
        raise TemplateError('invalid xpath %r: %s' % (expr, e))
    del tree
    if isinstance(res, list):
        if not res:
            return ''
        return _inner_text(res[0])
    return _inner_text(res)


# ---------------------------------------------------------------------------
# gjson-like dot-path query preserving raw JSON text
# ---------------------------------------------------------------------------

class _JNode(object):
    __slots__ = ('kind', 'value', 'raw')

    def __init__(self, kind, value, raw):
        self.kind = kind   # 'obj', 'arr', 'str', 'num', 'true', 'false', 'null'
        self.value = value  # obj: list of (key, node); arr: list of nodes; str: str
        self.raw = raw


_WS = ' \t\r\n'
_NUM_RE = re.compile(r'-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?')
_decoder = json.JSONDecoder()


def _parse(s, i):
    n = len(s)
    while i < n and s[i] in _WS:
        i += 1
    if i >= n:
        raise ValueError('unexpected end')
    c = s[i]
    start = i
    if c == '{':
        items = []
        i += 1
        while True:
            while i < n and s[i] in _WS:
                i += 1
            if i < n and s[i] == '}' and not items:
                i += 1
                break
            if i >= n or s[i] != '"':
                raise ValueError('expected key')
            key, i = json.decoder.scanstring(s, i + 1)
            while i < n and s[i] in _WS:
                i += 1
            if i >= n or s[i] != ':':
                raise ValueError('expected colon')
            val, i = _parse(s, i + 1)
            items.append((key, val))
            while i < n and s[i] in _WS:
                i += 1
            if i < n and s[i] == ',':
                i += 1
                continue
            if i < n and s[i] == '}':
                i += 1
                break
            raise ValueError('expected , or }')
        return _JNode('obj', items, s[start:i]), i
    if c == '[':
        items = []
        i += 1
        while True:
            while i < n and s[i] in _WS:
                i += 1
            if i < n and s[i] == ']' and not items:
                i += 1
                break
            val, i = _parse(s, i)
            items.append(val)
            while i < n and s[i] in _WS:
                i += 1
            if i < n and s[i] == ',':
                i += 1
                continue
            if i < n and s[i] == ']':
                i += 1
                break
            raise ValueError('expected , or ]')
        return _JNode('arr', items, s[start:i]), i
    if c == '"':
        val, i = json.decoder.scanstring(s, i + 1)
        return _JNode('str', val, s[start:i]), i
    for lit in ('true', 'false', 'null'):
        if s.startswith(lit, i):
            return _JNode(lit, None, lit), i + len(lit)
    m = _NUM_RE.match(s, i)
    if m and m.end() > i:
        return _JNode('num', None, m.group(0)), m.end()
    raise ValueError('invalid character %r' % c)


def _parse_json(s):
    node, i = _parse(s, 0)
    while i < len(s) and s[i] in _WS:
        i += 1
    if i != len(s):
        raise ValueError('trailing data')
    return node


def _split_path(path):
    parts = []
    cur = []
    i = 0
    while i < len(path):
        c = path[i]
        if c == '\\' and i + 1 < len(path):
            cur.append('\\' + path[i + 1])
            i += 2
            continue
        if c == '.':
            parts.append(''.join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    parts.append(''.join(cur))
    return parts


def _unescape(p):
    return re.sub(r'\\(.)', r'\1', p)


def _has_wild(p):
    return re.search(r'(?<!\\)[*?]', p) is not None


def _match_key(pattern, key):
    if not _has_wild(pattern):
        return _unescape(pattern) == key
    # translate wildcard pattern honoring escapes
    rx = []
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if c == '\\' and i + 1 < len(pattern):
            rx.append(re.escape(pattern[i + 1]))
            i += 2
            continue
        if c == '*':
            rx.append('.*')
        elif c == '?':
            rx.append('.')
        else:
            rx.append(re.escape(c))
        i += 1
    return re.fullmatch(''.join(rx), key, re.S) is not None


def _get(node, parts):
    if not parts:
        return node
    p, rest = parts[0], parts[1:]
    if node.kind == 'arr':
        if p == '#':
            if not rest:
                return _JNode('num', None, str(len(node.value)))
            out = []
            for e in node.value:
                r = _get(e, rest)
                if r is not None:
                    out.append(r)
            return _JNode('arr', out, '[' + ','.join(r.raw for r in out) + ']')
        if re.fullmatch(r'\d+', p):
            idx = int(p)
            if idx < len(node.value):
                return _get(node.value[idx], rest)
            return None
        return None
    if node.kind == 'obj':
        for k, v in node.value:
            if _match_key(p, k):
                return _get(v, rest)
        return None
    return None


def _result_string(node):
    if node is None:
        return ''
    k = node.kind
    if k == 'str':
        return node.value
    if k == 'null':
        return ''
    if k in ('true', 'false'):
        return k
    if k == 'num':
        raw = node.raw
        body = raw[1:] if raw.startswith('-') else raw
        if body.isdigit():
            return raw
        return _fmt_float(float(raw))
    return node.raw


def gjson_path(expr, data):
    expr = _s(expr)
    data = _s(data)
    if data.strip() == '':
        return ''
    try:
        root = _parse_json(data)
    except Exception as e:
        raise TemplateError('invalid json: %s' % e)
    if expr == '':
        return ''
    return _result_string(_get(root, _split_path(expr)))


# ---------------------------------------------------------------------------
# misc
# ---------------------------------------------------------------------------

def uuidv5(data):
    return str(uuid.uuid5(uuid.NAMESPACE_OID, _s(data)))


def _compile(pattern):
    try:
        return re.compile(_s(pattern))
    except re.error as e:
        raise TemplateError('error parsing regexp: %s' % e)


def regex_find_all_submatch(pattern, s):
    m = _compile(pattern).search(_s(s))
    if not m:
        return []
    return [m.group(0)] + [g if g is not None else '' for g in m.groups()]


def regex_find_first_submatch(pattern, s):
    m = _compile(pattern).search(_s(s))
    if not m or not m.groups():
        return ''
    g = m.group(1)
    return g if g is not None else ''


def hmac_sha256(secret, data):
    return hmac.new(_s(secret).encode('utf-8'), _s(data).encode('utf-8'),
                    hashlib.sha256).hexdigest()


def is_last_index(index, array):
    try:
        n = len(array)
    except TypeError:
        return False
    try:
        i = int(index)
    except (TypeError, ValueError):
        return False
    return n > 0 and i == n - 1


def html_escape_string(s):
    s = _s(s)
    return (s.replace('&', '&amp;').replace("'", '&#39;').replace('<', '&lt;')
            .replace('>', '&gt;').replace('"', '&#34;').replace('\x00', '�'))


HELPERS = {
    'jsonPath': json_path,
    'gJsonPath': gjson_path,
    'xmlPath': xml_path,
    'uuidv5': uuidv5,
    'regexFindAllSubmatch': regex_find_all_submatch,
    'regexFindFirstSubmatch': regex_find_first_submatch,
    'hmacSHA256': hmac_sha256,
    'isLastIndex': is_last_index,
    'htmlEscapeString': html_escape_string,
}
