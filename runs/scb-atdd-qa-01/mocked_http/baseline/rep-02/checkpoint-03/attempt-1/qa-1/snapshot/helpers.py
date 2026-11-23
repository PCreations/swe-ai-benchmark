"""Extra template helper functions (jsonPath, gJsonPath, xmlPath, ...)."""

import hashlib
import hmac
import json
import math
import re
import uuid

try:
    from lxml import etree
except ImportError:  # pragma: no cover
    etree = None


# ---------------------------------------------------------------------------
# XPath helpers (jsonPath / xmlPath)
# ---------------------------------------------------------------------------

_NCNAME_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_.\-]*$')
_JSON_ROOT = '_hmock_json_root_'
_JSON_ITEM = '_hmock_json_item_'
_JSON_BADKEY = '_hmock_json_key_'


def _go_float_f(f):
    """strconv.FormatFloat(f, 'f', -1, 64)."""
    if math.isinf(f):
        return '+Inf' if f > 0 else '-Inf'
    if math.isnan(f):
        return 'NaN'
    if f == int(f) and abs(f) < 1e21:
        return str(int(f))
    r = repr(f)
    if 'e' in r or 'E' in r:
        from decimal import Decimal
        s = format(Decimal(r), 'f')
        if '.' in s:
            s = s.rstrip('0').rstrip('.')
        return s
    return r


def _build_json_tree(value, parent):
    if isinstance(value, dict):
        for key in sorted(value.keys()):
            tag = key if _NCNAME_RE.match(key) and not key.lower().startswith('xml') else _JSON_BADKEY
            child = etree.SubElement(parent, tag)
            _build_json_tree(value[key], child)
    elif isinstance(value, list):
        for item in value:
            child = etree.SubElement(parent, _JSON_ITEM)
            _build_json_tree(item, child)
    elif isinstance(value, str):
        parent.text = value
    elif isinstance(value, bool):
        parent.text = 'true' if value else 'false'
    elif isinstance(value, (int, float)):
        if isinstance(value, int):
            parent.text = str(value)
        else:
            parent.text = _go_float_f(value)
    # null: no text node


def _strip_prefixes(expr):
    """Drop namespace prefixes from name tests (outside string literals)."""
    out = []
    parts = re.split(r'("[^"]*"|\'[^\']*\')', expr)
    for i, p in enumerate(parts):
        if i % 2 == 1:
            out.append(p)
        else:
            out.append(re.sub(r'(?<![:\w.\-$])([A-Za-z_][\w.\-]*):(?!:)(?=[A-Za-z_*])', '', p))
    return ''.join(out)


def _inner_text(node):
    if isinstance(node, (str, bytes)):
        return node if isinstance(node, str) else node.decode('utf-8', 'replace')
    if isinstance(node, bool):
        return 'true' if node else 'false'
    if isinstance(node, float):
        return _go_float_f(node)
    if hasattr(node, 'itertext'):
        return ''.join(t for t in node.itertext() if isinstance(t, str))
    return str(node)


def _find_one(context, expr):
    try:
        res = context.xpath(expr)
    except etree.XPathError as e:
        raise ValueError('%s: %s' % (expr, e))
    if isinstance(res, list):
        if not res:
            return ''
        return _inner_text(res[0])
    return _inner_text(res)


def json_path(expr, data):
    if data == '':
        return ''
    try:
        value = json.loads(data, parse_constant=_reject_constant)
    except ValueError as e:
        raise ValueError(str(e))
    root = etree.Element(_JSON_ROOT)
    _build_json_tree(value, root)
    etree.ElementTree(root)
    e = expr.strip()
    if e.startswith('/') and not e.startswith('//'):
        e = '/' + _JSON_ROOT + e
    elif e == '/':
        e = '/' + _JSON_ROOT
    return _find_one(root, e)


def _reject_constant(c):
    raise ValueError('invalid character %r' % c)


def _strip_ns(root):
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        if '}' in el.tag:
            el.tag = el.tag.split('}', 1)[1]
        for k in list(el.attrib.keys()):
            if '}' in k:
                v = el.attrib.pop(k)
                el.attrib[k.split('}', 1)[1]] = v
    etree.cleanup_namespaces(root)


def xml_path(expr, data):
    if data == '':
        return ''
    parser = etree.XMLParser(resolve_entities=False, no_network=True, recover=True,
                             remove_comments=False, huge_tree=False)
    raw = data.encode('utf-8')
    raw = re.sub(rb'^\s*<\?xml[^>]*\?>', b'', raw)
    try:
        root = etree.fromstring(raw, parser)
    except etree.XMLSyntaxError as e:
        raise ValueError(str(e))
    if root is None:
        raise ValueError('invalid XML document')
    _strip_ns(root)
    doc = root.getroottree()
    return _find_one(doc, _strip_prefixes(expr))


# ---------------------------------------------------------------------------
# gjson
# ---------------------------------------------------------------------------

class _JErr(ValueError):
    pass


class GVal(object):
    __slots__ = ('kind', 'value', 'raw')

    def __init__(self, kind, value, raw):
        self.kind = kind    # 'obj', 'arr', 'str', 'num', 'true', 'false', 'null'
        self.value = value  # obj: list of (key, GVal); arr: list of GVal; str: str; num: float
        self.raw = raw

    def string(self):
        k = self.kind
        if k == 'str':
            return self.value
        if k == 'num':
            raw = self.raw
            if raw:
                body = raw[1:] if raw[0] == '-' else raw
                if body and body.isdigit():
                    return raw
            return _go_float_f(self.value)
        if k == 'true':
            return 'true'
        if k == 'false':
            return 'false'
        if k == 'null':
            return ''
        return self.raw


_WS = ' \t\r\n'
_NUM_RE = re.compile(r'-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?')


class _JParser(object):
    def __init__(self, s):
        self.s = s
        self.i = 0

    def ws(self):
        s, i = self.s, self.i
        while i < len(s) and s[i] in _WS:
            i += 1
        self.i = i

    def parse(self):
        self.ws()
        v = self.value()
        self.ws()
        if self.i != len(self.s):
            raise _JErr('invalid json')
        return v

    def value(self):
        s = self.s
        if self.i >= len(s):
            raise _JErr('unexpected end of json')
        c = s[self.i]
        start = self.i
        if c == '{':
            self.i += 1
            items = []
            self.ws()
            if self.i < len(s) and s[self.i] == '}':
                self.i += 1
                return GVal('obj', items, s[start:self.i])
            while True:
                self.ws()
                if self.i >= len(s) or s[self.i] != '"':
                    raise _JErr('invalid json')
                k = self.string_lit()
                self.ws()
                if self.i >= len(s) or s[self.i] != ':':
                    raise _JErr('invalid json')
                self.i += 1
                self.ws()
                v = self.value()
                items.append((k, v))
                self.ws()
                if self.i < len(s) and s[self.i] == ',':
                    self.i += 1
                    continue
                if self.i < len(s) and s[self.i] == '}':
                    self.i += 1
                    return GVal('obj', items, s[start:self.i])
                raise _JErr('invalid json')
        if c == '[':
            self.i += 1
            items = []
            self.ws()
            if self.i < len(s) and s[self.i] == ']':
                self.i += 1
                return GVal('arr', items, s[start:self.i])
            while True:
                self.ws()
                items.append(self.value())
                self.ws()
                if self.i < len(s) and s[self.i] == ',':
                    self.i += 1
                    continue
                if self.i < len(s) and s[self.i] == ']':
                    self.i += 1
                    return GVal('arr', items, s[start:self.i])
                raise _JErr('invalid json')
        if c == '"':
            v = self.string_lit()
            return GVal('str', v, s[start:self.i])
        for lit, kind in (('true', 'true'), ('false', 'false'), ('null', 'null')):
            if s.startswith(lit, self.i):
                self.i += len(lit)
                return GVal(kind, None, lit)
        m = _NUM_RE.match(s, self.i)
        if m and m.end() > self.i:
            self.i = m.end()
            return GVal('num', float(m.group(0)), m.group(0))
        raise _JErr('invalid json')

    def string_lit(self):
        s = self.s
        start = self.i
        i = self.i + 1
        while i < len(s):
            c = s[i]
            if c == '\\':
                i += 2
                continue
            if c == '"':
                break
            if ord(c) < 0x20:
                raise _JErr('invalid json')
            i += 1
        if i >= len(s):
            raise _JErr('invalid json')
        self.i = i + 1
        try:
            return json.loads(s[start:i + 1])
        except ValueError:
            raise _JErr('invalid json')


def _split_path(path):
    """Split a gjson path into components honouring escapes and #(...) queries."""
    comps = []
    cur = []
    i = 0
    depth = 0
    while i < len(path):
        c = path[i]
        if c == '\\' and i + 1 < len(path):
            cur.append('\\' + path[i + 1])
            i += 2
            continue
        if c == '(' and depth >= 0 and cur and ''.join(cur).endswith('#'):
            depth += 1
        elif c == '(' and depth > 0:
            depth += 1
        elif c == ')' and depth > 0:
            depth -= 1
        elif c == '"' and depth > 0:
            j = i + 1
            while j < len(path) and path[j] != '"':
                if path[j] == '\\':
                    j += 1
                j += 1
            cur.append(path[i:j + 1])
            i = j + 1
            continue
        if c == '.' and depth == 0:
            comps.append(''.join(cur))
            cur = []
            i += 1
            continue
        cur.append(c)
        i += 1
    comps.append(''.join(cur))
    return comps


def _unescape(comp):
    return re.sub(r'\\(.)', r'\1', comp)


def _wild_match(pattern, s):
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
    return re.fullmatch(''.join(rx), s, re.S) is not None


_QUERY_RE = re.compile(r'^#\((.*)\)(#?)$', re.S)
_QOP_RE = re.compile(r'(==|!=|<=|>=|!%|%|<|>|=)')


def _parse_literal(text):
    t = text.strip()
    if not t:
        return None
    try:
        return _JParser(t).parse()
    except _JErr:
        return GVal('str', t, json.dumps(t))


def _compare(lhs, op, rhs):
    if rhs is None:
        return lhs is not None and lhs.kind not in ('null',)
    if op in ('%', '!%'):
        ok = lhs.kind == 'str' and _wild_match(rhs.string(), lhs.value)
        return ok if op == '%' else (lhs.kind == 'str' and not ok)
    if rhs.kind == 'num' and lhs.kind == 'num':
        a, b = lhs.value, rhs.value
    elif rhs.kind == 'str' and lhs.kind == 'str':
        a, b = lhs.value, rhs.value
    elif rhs.kind in ('true', 'false') and lhs.kind in ('true', 'false'):
        a, b = lhs.kind == 'true', rhs.kind == 'true'
    elif rhs.kind == 'null' and lhs.kind == 'null':
        a, b = 0, 0
    else:
        return op == '!='
    if op in ('==', '='):
        return a == b
    if op == '!=':
        return a != b
    try:
        if op == '<':
            return a < b
        if op == '>':
            return a > b
        if op == '<=':
            return a <= b
        if op == '>=':
            return a >= b
    except TypeError:
        return False
    return False


def _query_match(item, q):
    q = q.strip()
    m = None
    # find operator outside quotes
    in_str = False
    for i, c in enumerate(q):
        if c == '"' and (i == 0 or q[i - 1] != '\\'):
            in_str = not in_str
        if not in_str:
            mm = _QOP_RE.match(q, i)
            if mm:
                m = mm
                break
    if m is None:
        lhs = _get(item, q) if q else item
        return lhs is not None
    left = q[:m.start()].strip()
    right = q[m.end():]
    lhs = _get(item, left) if left else item
    if lhs is None:
        return False
    return _compare(lhs, m.group(1), _parse_literal(right))


def _make_array(vals):
    raw = '[' + ','.join(v.raw for v in vals) + ']'
    return GVal('arr', list(vals), raw)


def _get_comps(val, comps):
    if val is None:
        return None
    if not comps:
        return val
    comp, rest = comps[0], comps[1:]
    if comp == '#':
        if val.kind != 'arr':
            return None
        if not rest:
            n = len(val.value)
            return GVal('num', float(n), str(n))
        out = []
        for item in val.value:
            r = _get_comps(item, rest)
            if r is not None:
                out.append(r)
        return _make_array(out)
    qm = _QUERY_RE.match(comp)
    if qm:
        if val.kind != 'arr':
            return None
        matches = [it for it in val.value if _query_match(it, qm.group(1))]
        if qm.group(2):
            out = []
            for it in matches:
                r = _get_comps(it, rest)
                if r is not None:
                    out.append(r)
            return _make_array(out)
        if not matches:
            return None
        return _get_comps(matches[0], rest)
    has_wild = bool(re.search(r'(?<!\\)[*?]', comp))
    key = _unescape(comp)
    if val.kind == 'obj':
        for k, v in val.value:
            if (has_wild and _wild_match(comp, k)) or (not has_wild and k == key):
                return _get_comps(v, rest)
        return None
    if val.kind == 'arr':
        if key.isdigit():
            idx = int(key)
            if idx < len(val.value):
                return _get_comps(val.value[idx], rest)
        return None
    return None


def _get(val, path):
    if path == '':
        return None
    return _get_comps(val, _split_path(path))


def gjson_path(expr, data):
    if data == '':
        return ''
    try:
        root = _JParser(data).parse()
    except _JErr:
        raise ValueError('invalid json: %s' % data)
    if expr == '@this':
        return root.string()
    res = _get(root, expr)
    if res is None:
        return ''
    return res.string()


# ---------------------------------------------------------------------------
# Misc helpers
# ---------------------------------------------------------------------------

_POSIX_CLASSES = {
    'alnum': '0-9A-Za-z', 'alpha': 'A-Za-z', 'ascii': '\\x00-\\x7f',
    'blank': '\\t ', 'cntrl': '\\x00-\\x1f\\x7f', 'digit': '0-9',
    'graph': '!-~', 'lower': 'a-z', 'print': ' -~',
    'punct': '!-/:-@\\[-`{-~', 'space': '\\t\\n\\v\\f\\r ',
    'upper': 'A-Z', 'word': '0-9A-Za-z_', 'xdigit': '0-9A-Fa-f',
}

# Rough Python equivalents for common Unicode classes (\pL, \p{N}, ...).
_UNICODE_CLASSES = {
    'L': ('[^\\W\\d_]', '[^\\W\\d_]'), 'N': ('\\d', '\\d'), 'Nd': ('\\d', '\\d'),
    'Lu': ('[A-Z\\u00c0-\\u00de]', 'A-Z\\u00c0-\\u00de'),
    'Ll': ('[a-z\\u00df-\\u00ff]', 'a-z\\u00df-\\u00ff'),
    'Z': ('\\s', '\\s'), 'Zs': ('\\s', '\\s'),
    'P': ('[!-/:-@\\[-`{-~]', '!-/:-@\\[-`{-~'),
}

_REGEX_CACHE = {}


def _translate_go_regex(p):
    """Translate RE2 (Go regexp) syntax into Python ``re`` syntax."""
    out = []
    i = 0
    n = len(p)
    in_class = False
    multiline = False
    # leading flags like (?ims)
    fm = re.match(r'\(\?([imsU]+)\)', p)
    if fm and 'm' in fm.group(1):
        multiline = True
    depth = 0          # open groups in the output
    pending = []       # depths at which a scoped-flag group must be closed
    while i < n:
        c = p[i]
        if c == '\\' and i + 1 < n:
            d = p[i + 1]
            if d == 'Q':
                end = p.find('\\E', i + 2)
                lit = p[i + 2:] if end < 0 else p[i + 2:end]
                out.append(''.join(('\\' + ch) if not ch.isalnum() else ch for ch in lit))
                i = n if end < 0 else end + 2
                continue
            if d == 'z':
                out.append('\\Z')
                i += 2
                continue
            if d in 'pP':
                if i + 2 < n and p[i + 2] == '{':
                    end = p.find('}', i + 3)
                    name = p[i + 3:end] if end > 0 else ''
                    nxt = end + 1 if end > 0 else n
                else:
                    name = p[i + 2:i + 3]
                    nxt = i + 3
                neg = d == 'P'
                if name.startswith('^'):
                    name, neg = name[1:], not neg
                cls = _UNICODE_CLASSES.get(name)
                if cls is None:
                    raise ValueError('invalid character class range: \\%s{%s}' % (d, name))
                if in_class:
                    if neg:
                        raise ValueError('unsupported negated unicode class inside []')
                    out.append(cls[1])
                else:
                    out.append(('(?:(?!%s)[\\s\\S])' % cls[0]) if neg else cls[0])
                i = nxt
                continue
            out.append(p[i:i + 2])
            i += 2
            continue
        if in_class:
            if c == '[' and p.startswith('[:', i):
                end = p.find(':]', i + 2)
                if end > 0:
                    name = p[i + 2:end]
                    neg = name.startswith('^')
                    if neg:
                        name = name[1:]
                    if name in _POSIX_CLASSES and not neg:
                        out.append(_POSIX_CLASSES[name])
                        i = end + 2
                        continue
            if c == '[':
                out.append('\\[')
                i += 1
                continue
            if c == ']':
                in_class = False
            out.append(c)
            i += 1
            continue
        if c == '[':
            in_class = True
            out.append(c)
            i += 1
            if i < n and p[i] == '^':
                out.append('^')
                i += 1
            if i < n and p[i] == ']':
                out.append('\\]')
                i += 1
            continue
        if c == '(' and p.startswith('(?<', i) and not p.startswith('(?<=', i) \
                and not p.startswith('(?<!', i):
            out.append('(?P<')
            i += 3
            continue
        if c == '(':
            fl = re.match(r'\(\?([imsU]*)(?:-([imsU]*))?\)', p[i:])
            if fl and i > 0 and (fl.group(1) or fl.group(2)):
                on = fl.group(1).replace('U', '')
                off = (fl.group(2) or '').replace('U', '')
                if on or off:
                    # Python (3.11+) rejects global flags that are not at the
                    # start: scope them until the end of the enclosing group.
                    out.append('(?%s%s:' % (on, ('-' + off) if off else ''))
                    pending.append(depth)
                    depth += 1
                i += fl.end()
                continue
            depth += 1
            out.append(c)
            i += 1
            continue
        if c == ')':
            while pending and pending[-1] == depth - 1:
                pending.pop()
                depth -= 1
                out.append(')')
            depth -= 1
            out.append(c)
            i += 1
            continue
        if c == '$' and not multiline:
            out.append('(?!\\n)\\Z')
            i += 1
            continue
        out.append(c)
        i += 1
    out.extend(')' * len(pending))
    return ''.join(out)


def _go_regex(pattern):
    rx = _REGEX_CACHE.get(pattern)
    if rx is not None:
        return rx
    try:
        rx = re.compile(_translate_go_regex(pattern))
    except (re.error, ValueError) as e:
        try:
            rx = re.compile(pattern)
        except re.error:
            raise ValueError('regexp: Compile(%s): %s' % (json.dumps(pattern), e))
    if len(_REGEX_CACHE) < 1000:
        _REGEX_CACHE[pattern] = rx
    return rx


class NilList(list):
    """An empty Go slice that is nil (prints as [] but marshals to JSON null)."""
    go_nil = True


def regex_find_all_submatch(pattern, s):
    m = _go_regex(pattern).search(s)
    if not m:
        return NilList()
    return [m.group(0)] + [g if g is not None else '' for g in m.groups()]


def regex_find_first_submatch(pattern, s):
    m = _go_regex(pattern).search(s)
    if not m or not m.groups():
        return ''
    g = m.group(1)
    return g if g is not None else ''


def uuidv5(data):
    return str(uuid.uuid5(uuid.NAMESPACE_OID, data))


def hmac_sha256(secret, data):
    return hmac.new(secret.encode('utf-8'), data.encode('utf-8'), hashlib.sha256).hexdigest()


def is_last_index(i, a):
    if a is None:
        n = 0
    elif hasattr(a, '__len__'):
        n = len(a)
    else:
        raise ValueError('reflect: call of reflect.Value.Len on %s Value' % type(a).__name__)
    return i == n - 1
