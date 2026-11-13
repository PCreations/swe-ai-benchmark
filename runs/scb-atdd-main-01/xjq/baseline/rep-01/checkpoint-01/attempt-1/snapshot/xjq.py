#!/usr/bin/env python3
"""xjq: XPath querying of XML read from stdin."""
import argparse
import copy
import math
import re
import sys

from lxml import etree

_WS = re.compile(r"\s+")


def normalize(text):
    return _WS.sub(" ", text).strip()


def parse_input(data):
    if not data.strip():
        raise ValueError("empty input")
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


def pretty(node):
    node = copy.deepcopy(node)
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
            return pretty(first)
        lines = []
        for item in result:
            if is_node(item):
                text = normalize("".join(item.itertext()))
            else:
                text = normalize(str(item))
            if text:
                lines.append(text)
        return "\n".join(lines) if lines else None
    return normalize(str(result)) or None


def main(argv=None):
    ap = argparse.ArgumentParser(prog="xjq",
                                 description="XPath query XML from stdin")
    ap.add_argument("query", metavar="QUERY")
    ap.add_argument("infile", metavar="INFILE", nargs="?")
    args = ap.parse_args(argv)

    try:
        xpath = etree.XPath(args.query)
    except etree.XPathError as exc:
        sys.stderr.write("Error: invalid xpath expression: %s\n" % exc)
        return 1

    data = sys.stdin.buffer.read()
    try:
        tree = parse_input(data)
    except (etree.XMLSyntaxError, ValueError) as exc:
        sys.stderr.write("Error: failed to parse xml input: %s\n" % exc)
        return 1

    try:
        result = xpath(tree)
    except etree.XPathError as exc:
        sys.stderr.write("Error: invalid xpath expression: %s\n" % exc)
        return 1

    out = render(result)
    if out:
        sys.stdout.write(out + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
