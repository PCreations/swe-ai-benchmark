#!/usr/bin/env python3
"""xjq: query XML from stdin with XPath 1.0 or CSS selectors."""
import argparse
import re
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


def _serialize_node(node):
    data = etree.tostring(node, pretty_print=True, with_tail=False, encoding="unicode")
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


def render(result):
    """Return output text (without trailing newline), or None for no output."""
    if not isinstance(result, list):
        text = _format_scalar(result)
        return text
    if not result:
        return None
    first = result[0]
    if isinstance(first, etree._Element):
        return _serialize_node(first)
    out = []
    for item in result:
        if isinstance(item, etree._Element):
            out.append(_clean(item.xpath("string()")))
        else:
            out.append(_format_scalar(item))
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="xjq", description="XPath query of XML from stdin")
    ap.add_argument("query", metavar="QUERY", help="XPath expression (or CSS selector with --css)")
    ap.add_argument("--css", action="store_true", help="interpret QUERY as a CSS selector")
    ap.add_argument("-t", "--text", action="store_true", help="extract direct text of matched elements")
    ap.add_argument("--text-all", action="store_true", help="extract all descendant text of matched elements")
    ap.add_argument("infile", metavar="INFILE", nargs="?", help="accepted but unused; input is read from stdin")
    args = ap.parse_args(argv)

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

    data = sys.stdin.buffer.read()
    if not data.strip():
        sys.stderr.write("error: failed to parse xml: empty input\n")
        return 1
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

    if css_text == DESCENDANT:
        lines = [_clean(str(t)) for t in result]
        text = "\n".join(line for line in lines if line)
    elif text_mode:
        text = extract_text(result, text_mode)
    else:
        text = render(result)
    if text:
        sys.stdout.write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
