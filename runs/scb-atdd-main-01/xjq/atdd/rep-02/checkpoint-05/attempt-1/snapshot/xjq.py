#!/usr/bin/env python3
"""xjq: query XML from stdin with XPath 1.0 or CSS selectors."""
import argparse
import json
import re
from decimal import Decimal
import sys

from lxml import etree

from css import DESCENDANT, DIRECT, CSSError, translate

_WS = re.compile(r"\s+")


def _clean(text):
    return _WS.sub(" ", text).strip()


def _format_scalar(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        if value != value:
            return "NaN"
        if value in (float("inf"), float("-inf")):
            return "Infinity" if value > 0 else "-Infinity"
        if value.is_integer():
            return str(int(value))
        return repr(value)
    return _clean(str(value))


def _serialize_node(node, compact=False):
    data = etree.tostring(node, pretty_print=not compact, with_tail=False, encoding="unicode")
    return data.rstrip("\n")


def _direct_text(el):
    parts = [el.text or ""]
    parts.extend(child.tail or "" for child in el)
    return _clean("".join(parts))


def _all_text(el):
    return _clean(el.xpath("string()"))


def extract_text(result, mode):
    """Text extraction for --text / --text-all; returns output text or None."""
    if not isinstance(result, list) or not any(isinstance(i, etree._Element) for i in result):
        return render(result)
    func = _all_text if mode == "all" else _direct_text
    out = []
    for item in result:
        if isinstance(item, etree._Element):
            text = func(item)
        else:
            text = _format_scalar(item)
        if text:
            out.append(text)
    return "\n".join(out) or None


def render(result, compact=False):
    """Return output text (without trailing newline), or None for no output."""
    if not isinstance(result, list):
        text = _format_scalar(result)
        return text
    if not result:
        return None
    first = result[0]
    if isinstance(first, etree._Element):
        return _serialize_node(first, compact)
    out = []
    for item in result:
        if isinstance(item, etree._Element):
            out.append(_clean(item.xpath("string()")))
        else:
            out.append(_format_scalar(item))
    return "\n".join(out)


def split_union(query):
    """Split an XPath expression on top-level '|' operators."""
    parts, depth, quote, start = [], 0, None, 0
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


_TEXT_STEP = re.compile(r"(text\(\s*\)|@[\w:*.-]+|attribute::[\w:*.-]+)\s*(\[.*\])?\s*$", re.S)


def _subpath_extracts_text(sub, tree):
    if _TEXT_STEP.search(sub):
        return True
    try:
        res = etree.XPath(sub)(tree)
    except etree.XPathError:
        return False
    if not isinstance(res, list):
        return True
    return any(not isinstance(i, etree._Element) for i in res)


def export_json(result, first=False, compact=False):
    items = []
    for item in result:
        if isinstance(item, etree._Element) and isinstance(item.tag, str):
            items.append({etree.QName(item).localname: _direct_text(item)})
            if first:
                break
    return json.dumps(items, indent=0 if compact else 2, ensure_ascii=False)


class JSONKeyError(Exception):
    pass


def _try_json(data):
    """Return parsed JSON object/array, or None if input is not JSON of that shape."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    stripped = text.strip()
    if not stripped or stripped[0] not in "{[":
        return None
    try:
        value = json.loads(stripped, object_pairs_hook=lambda pairs: ("dict", pairs),
                           parse_float=Decimal)
    except (ValueError, RecursionError):
        return None
    if isinstance(value, (list, tuple)):
        return value
    return None


def _format_number(value):
    if not value.is_finite():
        return str(value)
    text = format(value.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if text in ("-0", ""):
        text = "0"
    return text


def _fill(el, value):
    if isinstance(value, tuple):
        el.set("type", "dict")
        for key, child in value[1]:
            if not key or ":" in key or "{" in key or "}" in key:
                raise JSONKeyError(key)
            try:
                sub = etree.SubElement(el, key)
            except ValueError:
                raise JSONKeyError(key) from None
            _fill(sub, child)
    elif isinstance(value, list):
        el.set("type", "list")
        for child in value:
            _fill(etree.SubElement(el, "item"), child)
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
        el.text = _format_number(value)
    else:
        el.set("type", "str")
        el.text = value


def json_to_xml(value):
    """Convert parsed JSON (object/array) into an lxml tree wrapped in <root>."""
    root = etree.Element("root")
    _fill(root, value)
    del root.attrib["type"]
    return root


def main(argv=None):
    ap = argparse.ArgumentParser(prog="xjq", description="XPath query of XML from stdin")
    ap.add_argument("query", metavar="QUERY", help="XPath expression (or CSS selector with --css)")
    ap.add_argument("--css", action="store_true", help="interpret QUERY as a CSS selector")
    ap.add_argument("-t", "--text", action="store_true", help="extract direct text of matched elements")
    ap.add_argument("--text-all", action="store_true", help="extract all descendant text of matched elements")
    ap.add_argument("-f", "--first", action="store_true", help="return only the first result")
    ap.add_argument("-j", "--json", action="store_true", help="export matched elements as JSON")
    ap.add_argument("-c", "--compact", action="store_true", help="compact XML output")
    ap.add_argument("infile", metavar="INFILE", nargs="?", help="input file (default: stdin)")
    ap.add_argument("extra", nargs="*", help=argparse.SUPPRESS)
    args = ap.parse_intermixed_args(argv)

    text_mode = "all" if args.text_all else ("direct" if args.text else None)
    query = args.query
    css_text = None
    if args.css:
        try:
            query, css_text = translate(args.query)
        except CSSError as exc:
            sys.stderr.write(f"error: invalid css selector: {exc}\n")
            return 1
        if css_text == DESCENDANT:
            query = f"({query})/descendant::text()"
        elif css_text == DIRECT:
            text_mode = "direct"

    try:
        xpath = etree.XPath(query)
    except etree.XPathError as exc:
        sys.stderr.write(f"error: invalid xpath expression: {exc}\n")
        return 1

    if args.infile is not None:
        try:
            with open(args.infile, "rb") as fh:
                data = fh.read()
        except OSError as exc:
            sys.stderr.write(f"error: cannot read input file {args.infile!r}: {exc.strerror or exc}\n")
            return 1
        try:
            data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            sys.stderr.write(f"error: input file is not valid utf-8: {exc}\n")
            return 1
    else:
        data = sys.stdin.buffer.read()
    if not data.strip():
        sys.stderr.write("error: failed to parse xml: empty input\n")
        return 1
    json_value = _try_json(data)
    if json_value is not None:
        try:
            root = json_to_xml(json_value)
        except JSONKeyError as exc:
            sys.stderr.write(f"error: invalid json key for xml element name: {exc.args[0]!r}\n")
            return 1
        except ValueError as exc:
            sys.stderr.write(f"error: invalid json value for xml conversion: {exc}\n")
            return 1
        except RecursionError:
            sys.stderr.write("error: invalid json input: nesting too deep\n")
            return 1
    else:
        parser = etree.XMLParser(remove_blank_text=True, resolve_entities=False, no_network=True)
        try:
            root = etree.fromstring(data, parser)
        except (etree.XMLSyntaxError, ValueError) as exc:
            sys.stderr.write(f"error: failed to parse xml: {exc}\n")
            return 1
    if root is None:
        sys.stderr.write("error: failed to parse xml: no root element\n")
        return 1

    try:
        result = xpath(root.getroottree())
    except etree.XPathError as exc:
        sys.stderr.write(f"error: xpath evaluation failed: {exc}\n")
        return 1

    union_parts = split_union(query) if not args.css else [query]
    is_union = len(union_parts) > 1
    if is_union and text_mode and any(_subpath_extracts_text(p, root.getroottree())
                                       for p in union_parts):
        text_mode = None

    elements = (isinstance(result, list) and bool(result)
                and isinstance(result[0], etree._Element))
    if is_union and text_mode == "all" and elements:
        items = result[:1] if args.first else result
        text = _clean(" ".join(_all_text(i) if isinstance(i, etree._Element) else _format_scalar(i)
                               for i in items))
        if text:
            sys.stdout.write(text + "\n")
        return 0
    if not text_mode and args.json and not args.css and elements:
        sys.stdout.write(export_json(result, args.first, args.compact) + "\n")
        return 0

    if css_text == DESCENDANT:
        lines = [_clean(str(t)) for t in result]
        text = "\n".join(line for line in lines if line)
    elif text_mode:
        text = extract_text(result, text_mode)
    else:
        text = render(result, args.compact)
    is_node = (not css_text == DESCENDANT and not text_mode and isinstance(result, list)
               and bool(result) and isinstance(result[0], etree._Element))
    if text and args.first and not is_node:
        text = text.split("\n", 1)[0]
    if text:
        sys.stdout.write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
