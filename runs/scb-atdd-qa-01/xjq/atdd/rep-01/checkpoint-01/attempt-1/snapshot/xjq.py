#!/usr/bin/env python3
"""xjq: query XML from stdin with XPath 1.0."""
import argparse
import re
import sys

from lxml import etree

_WS = re.compile(r"\s+")


def normalize(text):
    return _WS.sub(" ", text).strip()


def format_number(value):
    if value != value or value in (float("inf"), float("-inf")):
        return str(value)
    if value == int(value):
        return str(int(value))
    return repr(value)


def serialize_node(node):
    return etree.tostring(
        node, pretty_print=True, encoding="unicode", with_tail=False
    ).rstrip("\n")


def render(result):
    """Return list of output lines for an XPath result."""
    if isinstance(result, bool):
        return ["true" if result else "false"]
    if isinstance(result, float):
        return [format_number(result)]
    if isinstance(result, (str, bytes)):
        text = normalize(result if isinstance(result, str) else result.decode())
        return [text] if text else []
    if not isinstance(result, list) or not result:
        return []

    first = result[0]
    if isinstance(first, etree._Element) and not isinstance(first, str):
        return [serialize_node(first)]

    lines = []
    for item in result:
        if isinstance(item, etree._Element):
            if isinstance(item, (etree._Comment, etree._ProcessingInstruction)):
                text = normalize(item.text or "")
            else:
                text = normalize("".join(item.itertext()))
        else:
            text = normalize(str(item))
        if text:
            lines.append(text)
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="xjq", description="Query XML from stdin with XPath 1.0."
    )
    parser.add_argument("query", metavar="QUERY", help="XPath expression")
    parser.add_argument("infile", metavar="INFILE", nargs="?", help="ignored")
    args = parser.parse_args(argv)

    try:
        xpath = etree.XPath(args.query)
    except etree.XPathError as exc:
        print(f"Error: invalid xpath expression: {exc}", file=sys.stderr)
        return 1

    data = sys.stdin.buffer.read().lstrip()
    if not data:
        print("Error: failed to parse xml: empty input", file=sys.stderr)
        return 1
    try:
        root = etree.fromstring(
            data, etree.XMLParser(remove_blank_text=True, resolve_entities=False)
        )
    except (etree.XMLSyntaxError, ValueError) as exc:
        print(f"Error: failed to parse xml: {exc}", file=sys.stderr)
        return 1

    try:
        result = xpath(root)
    except etree.XPathError as exc:
        print(f"Error: xpath evaluation failed: {exc}", file=sys.stderr)
        return 1

    lines = render(result)
    if lines:
        out = "\n".join(lines) + "\n"
        sys.stdout.buffer.write(out.encode("utf-8"))
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
