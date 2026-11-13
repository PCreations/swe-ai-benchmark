#!/usr/bin/env python3
"""xjq: query XML from stdin with XPath 1.0."""
import argparse
import re
import sys

from lxml import etree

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
    ap.add_argument("query", metavar="QUERY", help="XPath expression")
    ap.add_argument("infile", metavar="INFILE", nargs="?", help="accepted but unused; input is read from stdin")
    args = ap.parse_args(argv)

    try:
        xpath = etree.XPath(args.query)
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

    text = render(result)
    if text:
        sys.stdout.write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
