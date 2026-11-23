#!/usr/bin/env python3
"""xjq: evaluate an XPath 1.0 query against XML read from stdin."""
import argparse
import copy
import json
from decimal import Decimal
import re
import sys

from lxml import etree

_WS = re.compile(r"\s+")


def fail(msg):
    sys.stderr.write(msg.rstrip("\n") + "\n")
    sys.exit(1)


def parse_args(argv):
    p = argparse.ArgumentParser(prog="xjq.py", description="XPath query of XML from a file or stdin")
    p.add_argument("query", metavar="QUERY", help="XPath expression")
    p.add_argument("infile", metavar="INFILE", nargs="?", help="input file (default: stdin)")
    p.add_argument("-f", "--first", action="store_true", help="return only first result")
    p.add_argument("-c", "--compact", action="store_true", help="compact output mode")
    p.add_argument("--css", action="store_true", help="interpret QUERY as a CSS selector")
    p.add_argument("-t", "--text", action="store_true", help="extract direct text of matched elements")
    p.add_argument("--text-all", dest="text_all", action="store_true",
                   help="extract all descendant text of matched elements")
    args, _unknown = p.parse_known_args(argv)
    return args


def read_document(infile=None):
    if infile is not None:
        try:
            with open(infile, "rb") as fh:
                data = fh.read()
        except OSError as e:
            fail("Error: cannot read input file %r: %s" % (infile, e.strerror or e))
        try:
            data.decode("utf-8-sig")
        except UnicodeDecodeError as e:
            fail("Error: cannot read input file %r: not valid UTF-8: %s" % (infile, e))
    else:
        data = sys.stdin.buffer.read()
    if not data.strip():
        fail("Error: failed to parse xml input: empty document")
    doc = try_json(data)
    if doc is not None:
        return doc
    parser = etree.XMLParser(remove_blank_text=False, resolve_entities=False, huge_tree=True)
    try:
        return etree.fromstring(data, parser).getroottree()
    except etree.XMLSyntaxError as e:
        fail("Error: failed to parse xml input: %s" % e)
    except ValueError as e:
        fail("Error: failed to parse xml input: %s" % e)


class _InvalidKey(Exception):
    pass


def _reject_constant(name):
    raise ValueError("invalid JSON constant %s" % name)


def try_json(data):
    """Return an XML tree converted from JSON object/array input, or None."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    stripped = text.strip()
    if not stripped or stripped[0] not in "{[":
        return None
    try:
        value = json.loads(stripped, parse_float=Decimal, parse_constant=_reject_constant,
                           object_pairs_hook=_JsonObject)
    except (ValueError, RecursionError):
        return None
    if not isinstance(value, (list, _JsonObject)):
        return None
    root = etree.Element("root")
    try:
        _fill(root, value)
    except _InvalidKey as e:
        fail("Error: invalid json input: key %r is not a valid XML element name" % e.args[0])
    except RecursionError:
        fail("Error: invalid json input: nesting too deep")
    return root.getroottree()


class _JsonObject(list):
    """Ordered list of (key, value) pairs for a JSON object."""


def _json_float(d):
    d = d.normalize()
    if d == 0:
        return "0"
    return format(d, "f")


def _make_child(parent, key):
    if not key:
        raise _InvalidKey(key)
    try:
        return etree.SubElement(parent, key)
    except (ValueError, TypeError):
        raise _InvalidKey(key)


def _fill(el, value):
    if isinstance(value, _JsonObject):
        for key, sub in value:
            _set_value(_make_child(el, key), sub)
    else:
        for sub in value:
            _set_value(etree.SubElement(el, "item"), sub)


def _set_value(el, value):
    if isinstance(value, _JsonObject):
        el.set("type", "dict")
        _fill(el, value)
    elif isinstance(value, list):
        el.set("type", "list")
        _fill(el, value)
    elif value is None:
        el.set("type", "null")
    elif isinstance(value, bool):
        el.set("type", "bool")
        el.text = "true" if value else "false"
    elif isinstance(value, int):
        el.set("type", "int")
        el.text = str(value)
    elif isinstance(value, Decimal):
        el.set("type", "float")
        el.text = _json_float(value)
    else:
        el.set("type", "str")
        el.text = value


def format_number(n):
    if n != n:
        return "NaN"
    if n in (float("inf"), float("-inf")):
        return "Infinity" if n > 0 else "-Infinity"
    if float(n).is_integer():
        return str(int(n))
    return repr(float(n))


def normalize(s):
    return _WS.sub(" ", s.strip())


def strip_blank(el):
    for node in el.iter():
        if not isinstance(node.tag, str):
            if node.tail is not None and not node.tail.strip():
                node.tail = None
            continue
        if node.text is not None and not node.text.strip() and len(node):
            node.text = None
        if node.tail is not None and not node.tail.strip():
            node.tail = None


def serialize_node(node, compact=False):
    if isinstance(node, etree._Element):
        el = copy.deepcopy(node)
        el.tail = None
        strip_blank(el)
        out = etree.tostring(el, pretty_print=not compact, encoding="unicode", with_tail=False)
        return out.rstrip("\n")
    return str(node)


def split_selectors(query):
    """Split a CSS selector group on top-level commas."""
    parts, buf, depth, quote = [], [], 0, None
    i = 0
    while i < len(query):
        c = query[i]
        if quote:
            buf.append(c)
            if c == "\\" and i + 1 < len(query):
                buf.append(query[i + 1])
                i += 1
            elif c == quote:
                quote = None
        elif c in "\"'":
            quote = c
            buf.append(c)
        elif c == "\\" and i + 1 < len(query):
            buf.append(c)
            buf.append(query[i + 1])
            i += 1
        elif c in "([":
            depth += 1
            buf.append(c)
        elif c in ")]":
            depth -= 1
            buf.append(c)
        elif c == "," and depth == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(c)
        i += 1
    parts.append("".join(buf))
    return parts


_TEXT_PSEUDO = re.compile(r"^(.*?)(\s*)::text\s*$", re.S)


def css_to_xpath(query):
    """Translate a CSS query (with optional ::text) into an XPath expression."""
    from cssselect import GenericTranslator, SelectorError
    from cssselect.xpath import ExpressionError

    def bad(e):
        fail("Error: invalid css selector %r: %s" % (query, e))

    translator = GenericTranslator()
    parts = split_selectors(query)
    modes = set()
    xpaths = []
    for part in parts:
        m = _TEXT_PSEUDO.match(part)
        mode = None
        sel = part
        if m:
            sel = m.group(1)
            mode = "all" if (m.group(2) or not sel.strip()) else "direct"
        modes.add(mode)
        if not sel.strip():
            if mode is None:
                bad("empty selector")
            xpaths.append("/*")
            continue
        try:
            xpaths.append(translator.css_to_xpath(sel.strip()))
        except (SelectorError, ExpressionError) as e:
            bad(e)
        except Exception as e:  # pragma: no cover - defensive
            bad(e)
    if len(modes) > 1:
        fail("Error: invalid css selector %r: cannot mix direct and descendant ::text "
             "modes (or text and non-text selectors) in one query" % query)
    mode = modes.pop()
    union = " | ".join(xpaths)
    if mode == "direct":
        return "(%s)/text()" % union, True
    if mode == "all":
        return "(%s)/descendant::text()" % union, True
    return union, False


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    query = args.query
    if args.css:
        query, _ = css_to_xpath(args.query)
    try:
        xpath = etree.XPath(query)
    except etree.XPathSyntaxError as e:
        fail("Error: invalid xpath expression %r: %s" % (args.query, e))
    except etree.XPathError as e:
        fail("Error: invalid xpath expression %r: %s" % (args.query, e))

    doc = read_document(args.infile)

    try:
        result = xpath(doc)
    except etree.XPathError as e:
        fail("Error: xpath evaluation failed for %r: %s" % (args.query, e))

    lines = []
    if isinstance(result, bool):
        lines.append("true" if result else "false")
    elif isinstance(result, float):
        lines.append(format_number(result))
    elif isinstance(result, (str, bytes)):
        s = result.decode() if isinstance(result, bytes) else result
        s = normalize(s)
        if s:
            lines.append(s)
    elif isinstance(result, list):
        if not result:
            return 0
        text_mode = "all" if args.text_all else ("direct" if args.text else None)
        if text_mode is not None and any(isinstance(r, etree._Element) for r in result):
            for r in result:
                if isinstance(r, etree._Element):
                    if text_mode == "all":
                        s = r.xpath("string(.)")
                    else:
                        s = "".join(r.xpath("text()"))
                else:
                    s = str(r)
                s = normalize(s)
                if s:
                    lines.append(s)
            result = []
        first_el = next((r for r in result if isinstance(r, etree._Element)), None)
        if first_el is not None:
            lines.append(serialize_node(first_el, args.compact))
        else:
            for r in result:
                s = normalize(str(r))
                if s:
                    lines.append(s)
    if args.first:
        lines = lines[:1]
    if lines:
        sys.stdout.write("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
