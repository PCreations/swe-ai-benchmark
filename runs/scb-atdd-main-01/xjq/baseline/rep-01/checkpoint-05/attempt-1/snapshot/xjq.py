#!/usr/bin/env python3
"""xjq: XPath querying of XML read from stdin."""
import argparse
import copy
import json
import math
import re
import sys
from decimal import Decimal

from lxml import etree

_WS = re.compile(r"\s+")


def normalize(text):
    return _WS.sub(" ", text).strip()


class JSONKeyError(Exception):
    pass


def _try_json(data):
    """Return parsed JSON object/array, or None if input is not JSON."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    stripped = text.strip()
    if not stripped or stripped[0] not in "{[":
        return None
    try:
        value = json.loads(stripped, parse_float=Decimal)
    except ValueError:
        return None
    if isinstance(value, (dict, list)):
        return value
    return None


def _json_number(value):
    if isinstance(value, int):
        return str(value)
    if not value.is_finite():
        return str(value)
    d = value.normalize()
    if d == d.to_integral_value():
        return str(int(d))
    return format(d, "f")


def _json_type(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, Decimal):
        return "float"
    if isinstance(value, str):
        return "str"
    if isinstance(value, dict):
        return "dict"
    return "list"


def _fill_json(el, value):
    if isinstance(value, dict):
        for key, sub in value.items():
            try:
                child = etree.SubElement(el, key)
            except (ValueError, TypeError) as exc:
                raise JSONKeyError("invalid json key %r: %s" % (key, exc))
            _set_json(child, sub)
    elif isinstance(value, list):
        for sub in value:
            _set_json(etree.SubElement(el, "item"), sub)
    elif value is None:
        pass
    elif isinstance(value, bool):
        el.text = "true" if value else "false"
    elif isinstance(value, (int, Decimal)):
        el.text = _json_number(value)
    else:
        try:
            el.text = value
        except ValueError as exc:
            raise JSONKeyError("invalid json value: %s" % exc)


def _set_json(el, value):
    el.set("type", _json_type(value))
    _fill_json(el, value)


def json_to_tree(value):
    root = etree.Element("root")
    _fill_json(root, value)
    return root.getroottree()


def parse_input(data):
    if not data.strip():
        raise ValueError("empty input")
    value = _try_json(data)
    if value is not None:
        return json_to_tree(value)
    parser = etree.XMLParser(remove_blank_text=False, resolve_entities=False,
                             huge_tree=True)
    return etree.fromstring(data, parser).getroottree()


def _strip_blank(node):
    for el in node.iter():
        if el.text is not None and not el.text.strip() and len(el):
            el.text = None
        for child in el:
            if child.tail is not None and not child.tail.strip():
                child.tail = None


COMPACT = False


def pretty(node):
    node = copy.deepcopy(node)
    if COMPACT:
        if isinstance(node.tag, str):
            _strip_blank(node)
        node.tail = None
        return etree.tostring(node, encoding="unicode", with_tail=False)
    if isinstance(node.tag, str):
        _strip_blank(node)
        etree.indent(node, space="  ")
    node.tail = None
    out = etree.tostring(node, encoding="unicode", pretty_print=True,
                         with_tail=False)
    return out.rstrip("\n")


def format_number(value):
    if math.isnan(value):
        return "NaN"
    if math.isinf(value):
        return "Infinity" if value > 0 else "-Infinity"
    if value == int(value):
        return str(int(value))
    return repr(value)


def is_node(item):
    return isinstance(item, etree._Element) and not isinstance(
        item, etree._ElementUnicodeResult)


def render(result):
    if isinstance(result, bool):
        return "true" if result else "false"
    if isinstance(result, float):
        return format_number(result)
    if isinstance(result, (str, bytes)):
        if isinstance(result, bytes):
            result = result.decode("utf-8", "replace")
        text = normalize(result)
        return text or None
    if isinstance(result, list):
        if not result:
            return None
        first = result[0]
        if is_node(first):
            return [pretty(first)]
        lines = []
        for item in result:
            if is_node(item):
                text = normalize("".join(item.itertext()))
            else:
                text = normalize(str(item))
            if text:
                lines.append(text)
        return lines
    return normalize(str(result)) or None


class CSSError(Exception):
    pass


def css_to_xpath(query):
    """Translate a CSS selector (with optional ::text) into XPath.

    Returns (xpath_string, text_mode) where text_mode is None, "direct"
    or "all".
    """
    try:
        from cssselect import GenericTranslator, parse
        from cssselect.parser import CombinedSelector, Element
        from cssselect import SelectorError
        from cssselect.xpath import ExpressionError
    except ImportError as exc:  # pragma: no cover
        raise CSSError("cssselect is not installed: %s" % exc)
    translator = GenericTranslator()
    try:
        selectors = parse(query)
    except SelectorError as exc:
        raise CSSError(str(exc))
    if not selectors:
        raise CSSError("empty selector")
    parts = []
    modes = set()
    try:
        for sel in selectors:
            pe = sel.pseudo_element
            tree = sel.parsed_tree
            if pe is None:
                mode = None
                expr = "descendant-or-self::" + str(translator.xpath(tree))
            elif isinstance(pe, str) and pe.lower() == "text":
                if (isinstance(tree, CombinedSelector)
                        and tree.combinator == " "
                        and isinstance(tree.subselector, Element)
                        and tree.subselector.element is None
                        and tree.subselector.namespace is None):
                    mode = "all"
                    base = "descendant-or-self::" + str(translator.xpath(tree.selector))
                    expr = base + "/descendant-or-self::text()"
                elif isinstance(tree, Element) and tree.element is None \
                        and tree.namespace is None:
                    # bare "::text": direct text of every element
                    mode = "direct"
                    expr = "descendant-or-self::*/text()"
                else:
                    mode = "direct"
                    base = "descendant-or-self::" + str(translator.xpath(tree))
                    expr = base + "/text()"
            else:
                raise CSSError("unsupported pseudo-element: ::%s" % pe)
            modes.add(mode)
            parts.append(expr)
    except ExpressionError as exc:
        raise CSSError(str(exc))
    if len(modes) > 1:
        raise CSSError("cannot mix different ::text modes in one query")
    return " | ".join(parts), modes.pop()


def direct_text(el):
    if not isinstance(el.tag, str):
        return el.text or ""
    return "".join(t for t in el.xpath("text()"))


def extract_text(result, mode):
    """Apply --text / --text-all extraction to element results."""
    if not isinstance(result, list):
        return render(result)
    lines = []
    for item in result:
        if is_node(item):
            if mode == "all":
                text = "".join(item.itertext())
            else:
                text = direct_text(item)
        else:
            text = str(item)
        text = normalize(text)
        if text:
            lines.append(text)
    return lines


def render_nodes(result):
    """CSS-mode output: every matched node pretty-printed."""
    if not isinstance(result, list):
        return render(result)
    out = []
    for item in result:
        if is_node(item):
            out.append(pretty(item))
        else:
            text = normalize(str(item))
            if text:
                out.append(text)
    return out


def split_union(query):
    """Split an XPath query on top-level '|' operators."""
    parts = []
    depth = 0
    quote = None
    start = 0
    for i, ch in enumerate(query):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        elif ch == "|" and depth == 0:
            parts.append(query[start:i])
            start = i + 1
    parts.append(query[start:])
    return [p.strip() for p in parts]


_TEXT_TAIL = re.compile(
    r"(text\(\s*\)|@[\w:.*-]+|attribute::[\w:.*-]+)\s*$")


def _subpath_extracts_text(sub, tree):
    if _TEXT_TAIL.search(sub):
        return True
    try:
        res = etree.XPath(sub)(tree)
    except etree.XPathError:
        return False
    if not isinstance(res, list):
        return True
    return any(not is_node(item) for item in res)


def _tag_name(el):
    qn = etree.QName(el)
    if el.prefix:
        return "%s:%s" % (el.prefix, qn.localname)
    return qn.localname


def export_json(result, first, compact):
    items = []
    for item in result:
        if is_node(item) and isinstance(item.tag, str):
            items.append({_tag_name(item): normalize(direct_text(item))})
            if first:
                break
    return json.dumps(items, indent=0 if compact else 2, ensure_ascii=False)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="xjq",
                                 description="XPath query XML from stdin")
    ap.add_argument("query", metavar="QUERY")
    ap.add_argument("infile", metavar="INFILE", nargs="?")
    ap.add_argument("extra", nargs="*", help=argparse.SUPPRESS)
    ap.add_argument("--css", action="store_true",
                    help="interpret QUERY as a CSS selector")
    ap.add_argument("-t", "--text", action="store_true",
                    help="extract direct text of matched elements")
    ap.add_argument("--text-all", action="store_true",
                    help="extract all descendant text of matched elements")
    ap.add_argument("-f", "--first", action="store_true",
                    help="return only the first result")
    ap.add_argument("-c", "--compact", action="store_true",
                    help="compact XML output")
    ap.add_argument("-j", "--json", action="store_true",
                    help="export element results as JSON")
    args = ap.parse_args(argv)
    global COMPACT
    COMPACT = args.compact

    text_mode = None
    if args.text:
        text_mode = "direct"
    if args.text_all:
        text_mode = "all"

    css_text = None
    if args.css:
        try:
            expr, css_text = css_to_xpath(args.query)
            xpath = etree.XPath(expr)
        except (CSSError, etree.XPathError) as exc:
            sys.stderr.write("Error: invalid css selector: %s\n" % exc)
            return 1
    else:
        try:
            xpath = etree.XPath(args.query)
        except etree.XPathError as exc:
            sys.stderr.write("Error: invalid xpath expression: %s\n" % exc)
            return 1

    if args.infile is not None:
        try:
            with open(args.infile, "rb") as fh:
                raw = fh.read()
            data = raw.decode("utf-8-sig").encode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            sys.stderr.write("Error: cannot read input file %s: %s\n"
                             % (args.infile, exc))
            return 1
    else:
        data = sys.stdin.buffer.read()
    try:
        tree = parse_input(data)
    except JSONKeyError as exc:
        sys.stderr.write("Error: invalid json input: %s\n" % exc)
        return 1
    except (etree.XMLSyntaxError, ValueError) as exc:
        sys.stderr.write("Error: failed to parse xml input: %s\n" % exc)
        return 1

    try:
        result = xpath(tree)
    except etree.XPathError as exc:
        if args.css:
            sys.stderr.write("Error: invalid css selector: %s\n" % exc)
        else:
            sys.stderr.write("Error: invalid xpath expression: %s\n" % exc)
        return 1

    union = None
    if not args.css:
        parts = split_union(args.query)
        if len(parts) > 1:
            union = parts
    union_text_noop = union is not None and any(
        _subpath_extracts_text(p, tree) for p in union)

    if args.css and css_text is not None:
        out = extract_text(result, "all")
    elif text_mode is not None and union_text_noop:
        out = render(result)
    elif text_mode == "all" and union is not None:
        nodes = result if isinstance(result, list) else []
        if args.first:
            nodes = nodes[:1]
        texts = []
        for item in nodes:
            texts.append("".join(item.itertext()) if is_node(item)
                         else str(item))
        out = normalize(" ".join(texts)) or None
    elif text_mode is not None:
        out = extract_text(result, text_mode)
    elif (args.json and not args.css and isinstance(result, list) and result
          and is_node(result[0])):
        out = export_json(result, args.first, args.compact)
    elif args.css:
        out = render_nodes(result)
    else:
        out = render(result)
    if isinstance(out, list):
        if args.first:
            out = out[:1]
        out = "\n".join(out)
    if out:
        sys.stdout.write(out + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
