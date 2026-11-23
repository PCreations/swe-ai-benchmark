#!/usr/bin/env python3
"""xjq: evaluate an XPath 1.0 query against XML read from stdin."""
import argparse
import copy
import re
import sys

from lxml import etree

_WS = re.compile(r"\s+")


def fail(msg):
    sys.stderr.write(msg.rstrip("\n") + "\n")
    sys.exit(1)


def parse_args(argv):
    p = argparse.ArgumentParser(prog="xjq.py", description="XPath query of XML from stdin")
    p.add_argument("query", metavar="QUERY", help="XPath expression")
    p.add_argument("infile", metavar="INFILE", nargs="?", help="ignored; input is read from stdin")
    args, _unknown = p.parse_known_args(argv)
    return args


def read_document():
    data = sys.stdin.buffer.read()
    if not data.strip():
        fail("Error: failed to parse xml input: empty document")
    parser = etree.XMLParser(remove_blank_text=False, resolve_entities=False, huge_tree=True)
    try:
        return etree.fromstring(data, parser).getroottree()
    except etree.XMLSyntaxError as e:
        fail("Error: failed to parse xml input: %s" % e)
    except ValueError as e:
        fail("Error: failed to parse xml input: %s" % e)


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


def serialize_node(node):
    if isinstance(node, etree._Element):
        el = copy.deepcopy(node)
        el.tail = None
        strip_blank(el)
        out = etree.tostring(el, pretty_print=True, encoding="unicode", with_tail=False)
        return out.rstrip("\n")
    return str(node)


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        xpath = etree.XPath(args.query)
    except etree.XPathSyntaxError as e:
        fail("Error: invalid xpath expression %r: %s" % (args.query, e))
    except etree.XPathError as e:
        fail("Error: invalid xpath expression %r: %s" % (args.query, e))

    doc = read_document()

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
        first_el = next((r for r in result if isinstance(r, etree._Element)), None)
        if first_el is not None:
            lines.append(serialize_node(first_el))
        else:
            for r in result:
                s = normalize(str(r))
                if s:
                    lines.append(s)
    if lines:
        sys.stdout.write("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
