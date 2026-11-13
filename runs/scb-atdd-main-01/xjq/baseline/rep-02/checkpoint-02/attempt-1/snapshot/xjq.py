#!/usr/bin/env python3
"""xjq - apply XPath 1.0 expressions to XML read from stdin."""

import argparse
import copy
import re
import sys

from lxml import etree

try:
    import cssselect
    from cssselect.parser import CombinedSelector, Element as _CssElement
except ImportError:  # pragma: no cover
    cssselect = None

_WS_RE = re.compile(r"\s+")


def _err(msg):
    sys.stderr.write(msg.rstrip("\n") + "\n")
    return 1


def parse_xml(data):
    if not data.strip():
        raise ValueError("XML parse error: empty input")
    parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True)
    try:
        root = etree.fromstring(data.lstrip(), parser)
    except etree.XMLSyntaxError as exc:
        raise ValueError("XML parse error: %s" % exc)
    if root is None:
        raise ValueError("XML parse error: no root element")
    return root.getroottree()


def _namespaces(tree):
    ns = {}
    for el in tree.getroot().iter():
        if not isinstance(el.tag, str):
            continue
        for prefix, uri in (el.nsmap or {}).items():
            if prefix and prefix not in ns:
                ns[prefix] = uri
    return ns


def _clean_ws(el):
    """Drop whitespace-only text/tails so pretty-printing re-indents cleanly."""
    for node in el.iter():
        if node.text is not None and isinstance(node.tag, str) and not node.text.strip() and len(node):
            node.text = None
        if node is not el and node.tail is not None and not node.tail.strip():
            node.tail = None


def serialize_node(node):
    if isinstance(node, etree._Element):
        node = copy.deepcopy(node)
        node.tail = None
        if isinstance(node.tag, str):
            _clean_ws(node)
            try:
                etree.indent(node, space="  ")
            except AttributeError:
                pass
        out = etree.tostring(node, pretty_print=True, encoding="unicode", with_tail=False)
        if not out.endswith("\n"):
            out += "\n"
        return out
    return None


def normalize_text(value):
    return _WS_RE.sub(" ", str(value).strip())


def format_number(value):
    if value != value:
        return "NaN"
    if value in (float("inf"), float("-inf")):
        return "Infinity" if value > 0 else "-Infinity"
    if float(value).is_integer():
        return str(int(value))
    return repr(float(value))


def render(result):
    """Return output string (possibly empty) for an XPath result."""
    if isinstance(result, bool):
        return "true\n" if result else "false\n"
    if isinstance(result, (int, float)):
        return format_number(result) + "\n"
    if isinstance(result, str):
        text = normalize_text(result)
        return text + "\n" if text else ""
    if isinstance(result, list):
        if not result:
            return ""
        for item in result:
            if isinstance(item, etree._Element):
                return serialize_node(item)
        lines = []
        for item in result:
            if isinstance(item, tuple):  # namespace nodes: (prefix, uri)
                item = item[1]
            text = normalize_text(item)
            if text:
                lines.append(text)
        return "\n".join(lines) + "\n" if lines else ""
    text = normalize_text(result)
    return text + "\n" if text else ""


class CssError(ValueError):
    pass


def css_to_xpath(css):
    """Translate a CSS selector (with optional ::text pseudo-element) to XPath.

    Returns (xpath, text_mode) where text_mode is None, "direct" or "all".
    """
    if cssselect is None:
        raise CssError("Invalid CSS selector %r: cssselect is not installed" % css)
    try:
        selectors = cssselect.parse(css)
    except cssselect.SelectorError as exc:
        raise CssError("Invalid CSS selector %r: %s" % (css, exc))
    if not selectors:
        raise CssError("Invalid CSS selector %r: empty selector" % css)
    translator = cssselect.GenericTranslator()
    parts = []
    modes = set()
    for sel in selectors:
        pseudo = sel.pseudo_element
        tree = sel.parsed_tree
        mode = None
        if pseudo is not None:
            if not isinstance(pseudo, str) or pseudo.lower() != "text":
                raise CssError("Invalid CSS selector %r: unsupported pseudo-element %r" % (css, str(pseudo)))
            if (isinstance(tree, CombinedSelector) and tree.combinator == " "
                    and isinstance(tree.subselector, _CssElement)
                    and tree.subselector.element is None
                    and tree.subselector.namespace is None):
                mode = "all"
                tree = tree.selector
            else:
                mode = "direct"
        modes.add(mode)
        try:
            expr = translator.xpath(tree)
        except cssselect.SelectorError as exc:
            raise CssError("Invalid CSS selector %r: %s" % (css, exc))
        xp = "descendant-or-self::" + str(expr)
        if mode == "direct":
            xp += "/text()"
        elif mode == "all":
            xp += "/descendant::text()"
        parts.append(xp)
    if len(modes) > 1:
        if None in modes:
            raise CssError("Invalid CSS selector %r: cannot mix ::text and element selectors" % css)
        raise CssError("Invalid CSS selector %r: cannot mix direct (::text) and descendant ( ::text) text modes" % css)
    return " | ".join(parts), modes.pop()


def extract_text(result, mode):
    """Replace matched elements with their direct ("direct") or descendant ("all") text nodes."""
    if mode is None or not isinstance(result, list):
        return result
    if not any(isinstance(item, etree._Element) for item in result):
        return result
    path = "text()" if mode == "direct" else "descendant::text()"
    out = []
    for item in result:
        if isinstance(item, etree._Element):
            out.extend(item.xpath(path))
        else:
            out.append(item)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="xjq", description="Apply XPath to XML from stdin.")
    ap.add_argument("query", metavar="QUERY", help="XPath expression")
    ap.add_argument("infile", metavar="INFILE", nargs="?", help="accepted but unused; input is read from stdin")
    ap.add_argument("--css", action="store_true", help="interpret QUERY as a CSS selector")
    ap.add_argument("-t", "--text", action="store_true", help="extract direct text of matched elements")
    ap.add_argument("--text-all", action="store_true", help="extract all descendant text of matched elements")
    args = ap.parse_args(argv)

    text_mode = "all" if args.text_all else ("direct" if args.text else None)
    query = args.query
    if args.css:
        try:
            query, _css_text = css_to_xpath(args.query)
        except CssError as exc:
            return _err(str(exc))

    try:
        xpath = etree.XPath(query)
    except etree.XPathSyntaxError as exc:
        if args.css:
            return _err("Invalid CSS selector %r: %s" % (args.query, exc))
        return _err("Invalid xpath expression %r: %s" % (args.query, exc))
    except etree.XPathError as exc:
        return _err("Invalid xpath expression %r: %s" % (args.query, exc))

    data = sys.stdin.buffer.read()
    try:
        tree = parse_xml(data)
    except ValueError as exc:
        return _err(str(exc))

    try:
        result = tree.xpath(query, namespaces=_namespaces(tree))
    except etree.XPathError as exc:
        if args.css:
            return _err("Invalid CSS selector %r: %s" % (args.query, exc))
        return _err("Invalid xpath expression %r: %s" % (args.query, exc))

    result = extract_text(result, text_mode)

    out = render(result)
    if out:
        sys.stdout.write(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
