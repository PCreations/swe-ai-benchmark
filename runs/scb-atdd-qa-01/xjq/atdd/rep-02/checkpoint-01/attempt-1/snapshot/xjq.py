#!/usr/bin/env python3
"""xjq: query XML from stdin with XPath 1.0."""
import argparse
import copy
import re
import sys

from lxml import etree

_WS = re.compile(r"\s+")


def _err(msg):
    sys.stderr.write(msg.rstrip("\n") + "\n")
    return 1


def _norm(text):
    return _WS.sub(" ", text.strip())


def _serialize(node):
    if isinstance(node, etree._Element) and not isinstance(
        node, (etree._Comment, etree._ProcessingInstruction, etree._Entity)
    ):
        node = copy.deepcopy(node)
        node.tail = None
        etree.indent(node, space="  ")
        return etree.tostring(node, pretty_print=True, encoding="unicode").rstrip("\n")
    node = copy.copy(node)
    node.tail = None
    return etree.tostring(node, encoding="unicode").rstrip("\n")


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
    return _norm(str(value))


def main(argv=None):
    parser = argparse.ArgumentParser(description="XPath query of XML read from stdin")
    parser.add_argument("query", help="XPath 1.0 expression")
    parser.add_argument("infile", nargs="?", help="accepted but unused; input is read from stdin")
    args = parser.parse_args(argv)

    try:
        xpath = etree.XPath(args.query)
    except etree.XPathError as exc:
        return _err(f"Error: invalid xpath expression {args.query!r}: {exc}")

    data = sys.stdin.buffer.read()
    if not data.strip():
        return _err("Error: failed to parse xml: empty input")
    try:
        parser_ = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True)
        root = etree.fromstring(data, parser_)
    except (etree.XMLSyntaxError, ValueError) as exc:
        return _err(f"Error: failed to parse xml: {exc}")
    if root is None:
        return _err("Error: failed to parse xml: no document element")

    try:
        result = xpath(root)
    except etree.XPathError as exc:
        return _err(f"Error: xpath evaluation failed for {args.query!r}: {exc}")

    if isinstance(result, list):
        if not result:
            return 0
        first = result[0]
        if isinstance(first, etree._Element):
            out = _serialize(first)
            if out:
                sys.stdout.write(out + "\n")
            return 0
        lines = [_norm(str(item)) for item in result if not isinstance(item, etree._Element)]
        if lines:
            sys.stdout.write("\n".join(lines) + "\n")
        return 0

    out = _format_scalar(result)
    sys.stdout.write(out + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
