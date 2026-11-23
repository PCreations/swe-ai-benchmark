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
    p.add_argument("--css", action="store_true", help="interpret QUERY as a CSS selector")
    p.add_argument("-t", "--text", action="store_true", help="extract direct text of matched elements")
    p.add_argument("--text-all", dest="text_all", action="store_true",
                   help="extract all descendant text of matched elements")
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


def split_selectors(query):
    """Split a CSS selector group on top-level commas."""
    parts, buf, depth, quote = [], [], 0, None
    i = 0
    while i < len(query):
        c = query[i]
        if quote:
            buf.append(c)
            if c == "\\" and i + 1 < len(query):
                buf.append(query[i + 1])
                i += 1
            elif c == quote:
                quote = None
        elif c in "\"'":
            quote = c
            buf.append(c)
        elif c == "\\" and i + 1 < len(query):
            buf.append(c)
            buf.append(query[i + 1])
            i += 1
        elif c in "([":
            depth += 1
            buf.append(c)
        elif c in ")]":
            depth -= 1
            buf.append(c)
        elif c == "," and depth == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(c)
        i += 1
    parts.append("".join(buf))
    return parts


_TEXT_PSEUDO = re.compile(r"^(.*?)(\s*)::text\s*$", re.S)


def css_to_xpath(query):
    """Translate a CSS query (with optional ::text) into an XPath expression."""
    from cssselect import GenericTranslator, SelectorError
    from cssselect.xpath import ExpressionError

    def bad(e):
        fail("Error: invalid css selector %r: %s" % (query, e))

    translator = GenericTranslator()
    parts = split_selectors(query)
    modes = set()
    xpaths = []
    for part in parts:
        m = _TEXT_PSEUDO.match(part)
        mode = None
        sel = part
        if m:
            sel = m.group(1)
            mode = "all" if (m.group(2) or not sel.strip()) else "direct"
        modes.add(mode)
        if not sel.strip():
            if mode is None:
                bad("empty selector")
            xpaths.append("/*")
            continue
        try:
            xpaths.append(translator.css_to_xpath(sel.strip()))
        except (SelectorError, ExpressionError) as e:
            bad(e)
        except Exception as e:  # pragma: no cover - defensive
            bad(e)
    if len(modes) > 1:
        fail("Error: invalid css selector %r: cannot mix direct and descendant ::text "
             "modes (or text and non-text selectors) in one query" % query)
    mode = modes.pop()
    union = " | ".join(xpaths)
    if mode == "direct":
        return "(%s)/text()" % union, True
    if mode == "all":
        return "(%s)/descendant::text()" % union, True
    return union, False


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    query = args.query
    if args.css:
        query, _ = css_to_xpath(args.query)
    try:
        xpath = etree.XPath(query)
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
        text_mode = "all" if args.text_all else ("direct" if args.text else None)
        if text_mode is not None and any(isinstance(r, etree._Element) for r in result):
            for r in result:
                if isinstance(r, etree._Element):
                    if text_mode == "all":
                        s = r.xpath("string(.)")
                    else:
                        s = "".join(r.xpath("text()"))
                else:
                    s = str(r)
                s = normalize(s)
                if s:
                    lines.append(s)
            result = []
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
