#!/usr/bin/env python3
"""xjq: evaluate an XPath 1.0 query against XML read from stdin."""
import argparse
import copy
import math
import sys

from lxml import etree


def collapse(text):
    return " ".join(str(text).split())


def format_number(value):
    if math.isnan(value):
        return "NaN"
    if math.isinf(value):
        return "Infinity" if value > 0 else "-Infinity"
    if value == int(value):
        return str(int(value))
    return repr(value)


def serialize_node(node):
    if isinstance(node, etree._Element) and isinstance(node.tag, str):
        node = copy.deepcopy(node)
        node.tail = None
        etree.indent(node, space="  ")
        out = etree.tostring(node, pretty_print=True, encoding="unicode", with_tail=False)
    else:
        out = etree.tostring(node, encoding="unicode", with_tail=False)
    return out.rstrip("\n") + "\n"


def render(result):
    """Return output text for an XPath result (may be empty string)."""
    if isinstance(result, bool):
        return "true\n" if result else "false\n"
    if isinstance(result, float):
        return format_number(result) + "\n"
    if isinstance(result, (str, bytes)):
        if isinstance(result, bytes):
            result = result.decode("utf-8", "replace")
        text = collapse(result)
        return text + "\n" if text else ""
    if isinstance(result, list):
        if not result:
            return ""
        first = result[0]
        if isinstance(first, etree._Element):
            return serialize_node(first)
        lines = []
        for item in result:
            if isinstance(item, etree._Element):
                text = collapse("".join(item.itertext()))
            else:
                text = collapse(item)
            if text:
                lines.append(text)
        return "\n".join(lines) + "\n" if lines else ""
    return collapse(result) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(prog="xjq.py", description="XPath querying of XML from stdin")
    ap.add_argument("query", metavar="QUERY", help="XPath expression")
    ap.add_argument("infile", metavar="INFILE", nargs="?", help="accepted but unused; input is read from stdin")
    args = ap.parse_args(argv)

    try:
        xpath = etree.XPath(args.query)
    except etree.XPathError as exc:
        sys.stderr.write("Error: invalid xpath expression %r: %s\n" % (args.query, exc))
        return 1

    data = sys.stdin.buffer.read()
    if not data.strip():
        sys.stderr.write("Error: failed to parse xml: empty input\n")
        return 1
    parser = etree.XMLParser(remove_blank_text=True, resolve_entities=False,
                             no_network=True, huge_tree=True)
    try:
        root = etree.fromstring(data, parser)
    except (etree.XMLSyntaxError, ValueError) as exc:
        sys.stderr.write("Error: failed to parse xml input: %s\n" % exc)
        return 1

    try:
        result = xpath(root)
    except etree.XPathError as exc:
        sys.stderr.write("Error: invalid xpath expression %r: %s\n" % (args.query, exc))
        return 1

    out = render(result)
    if out:
        sys.stdout.write(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
