#!/usr/bin/env python3
"""xjq: query XML from stdin with XPath 1.0."""
import argparse
import copy
import re
import sys

from lxml import etree

_WS = re.compile(r"\s+")


def normalize(text):
    return _WS.sub(" ", text).strip()


def format_number(value):
    if value != value:  # NaN
        return "NaN"
    if value in (float("inf"), float("-inf")):
        return "Infinity" if value > 0 else "-Infinity"
    if value == int(value):
        return str(int(value))
    return repr(value)


def serialize_element(node):
    node = copy.deepcopy(node)
    node.tail = None
    etree.indent(node, space="  ")
    return etree.tostring(node, encoding="unicode", pretty_print=True,
                          with_tail=False).rstrip("\n")


def render(result):
    """Return list of output lines for an XPath result."""
    if isinstance(result, bool):
        return ["true" if result else "false"]
    if isinstance(result, float):
        return [format_number(result)]
    if isinstance(result, str):
        return [normalize(result)]
    if not isinstance(result, list):
        return [normalize(str(result))]
    if not result:
        return []

    # Element-type results: output only the first one, pretty-printed.
    first = result[0]
    if etree.iselement(first) and not isinstance(first, str):
        if isinstance(first, (etree._Comment, etree._ProcessingInstruction)):
            return [etree.tostring(first, encoding="unicode", with_tail=False)]
        return [serialize_element(first)]
    if isinstance(first, etree._ElementTree):
        return [serialize_element(first.getroot())]

    out = []
    for item in result:
        if isinstance(item, str):
            out.append(normalize(str(item)))
        elif etree.iselement(item):
            out.append(serialize_element(item))
        else:
            out.append(normalize(str(item)))
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(prog="xjq",
                                     description="XPath querying of XML from stdin")
    parser.add_argument("query", help="XPath expression")
    parser.add_argument("infile", nargs="?", help="accepted but unused; input is read from stdin")
    args = parser.parse_args(argv)

    try:
        xpath = etree.XPath(args.query)
    except etree.XPathError as exc:
        sys.stderr.write(f"error: invalid xpath expression: {exc}\n")
        return 1

    data = sys.stdin.buffer.read()
    if not data.strip():
        sys.stderr.write("error: failed to parse xml: empty input\n")
        return 1
    try:
        parser_ = etree.XMLParser(resolve_entities=False, no_network=True,
                                  huge_tree=True)
        root = etree.fromstring(data, parser_)
    except etree.XMLSyntaxError as exc:
        sys.stderr.write(f"error: failed to parse xml: {exc}\n")
        return 1

    try:
        result = xpath(root.getroottree())
    except etree.XPathError as exc:
        sys.stderr.write(f"error: xpath evaluation failed: {exc}\n")
        return 1

    lines = render(result)
    if lines:
        sys.stdout.buffer.write(("\n".join(lines) + "\n").encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
