#!/usr/bin/env python3
"""xjq: query XML from stdin with XPath 1.0 or CSS selectors."""
import argparse
import copy
import re
import sys

from cssselect import GenericTranslator, SelectorError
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


_TEXT_SUFFIX = "::text"


def _split_selectors(query):
    """Split a CSS selector group on top-level commas."""
    parts, buf, depth, quote = [], [], 0, None
    i = 0
    while i < len(query):
        ch = query[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and i + 1 < len(query):
                buf.append(query[i + 1])
                i += 1
            elif ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            buf.append(ch)
        elif ch in "([":
            depth += 1
            buf.append(ch)
        elif ch in ")]":
            depth -= 1
            buf.append(ch)
        elif ch == "," and depth <= 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return parts


class CssQueryError(Exception):
    pass


def _css_to_xpath(query):
    """Translate a CSS query to (xpath, text_mode).

    text_mode is None (element output), "direct" (sel::text) or
    "all" (sel ::text).
    """
    translator = GenericTranslator()
    modes = set()
    paths = []
    for raw in _split_selectors(query):
        part = raw.strip()
        if not part:
            raise CssQueryError("empty selector")
        mode = None
        if part.endswith(_TEXT_SUFFIX):
            base = part[: -len(_TEXT_SUFFIX)]
            if not base.strip():
                mode = "all" if base else "direct"
                base = "*"
            elif base[-1].isspace():
                mode = "all"
            else:
                mode = "direct"
            part = base.strip()
        modes.add(mode)
        try:
            xp = translator.css_to_xpath(part)
        except SelectorError as exc:
            raise CssQueryError(str(exc)) from exc
        if mode == "direct":
            xp = f"{xp}/text()"
        elif mode == "all":
            xp = f"{xp}/descendant::text()"
        paths.append(xp)
    if len(modes) > 1:
        raise CssQueryError("cannot mix '::text' modes (or text and element selectors) in one query")
    return " | ".join(paths), modes.pop()


def _is_element(node):
    return isinstance(node, etree._Element) and not isinstance(
        node, (etree._Comment, etree._ProcessingInstruction, etree._Entity)
    )


def _element_text(el, mode):
    if mode == "all":
        return "".join(el.itertext())
    return "".join(el.xpath("text()"))


def main(argv=None):
    parser = argparse.ArgumentParser(description="XPath query of XML read from stdin")
    parser.add_argument("query", help="XPath 1.0 expression (or CSS selector with --css)")
    parser.add_argument("infile", nargs="?", help="accepted but unused; input is read from stdin")
    parser.add_argument("--css", action="store_true", help="interpret QUERY as a CSS selector")
    parser.add_argument("-t", "--text", action="store_true", help="extract direct text of matched elements")
    parser.add_argument("--text-all", action="store_true", help="extract all descendant text of matched elements")
    args = parser.parse_args(argv)

    text_mode = "all" if args.text_all else ("direct" if args.text else None)
    query_text = False
    if args.css:
        try:
            expr, css_mode = _css_to_xpath(args.query)
        except CssQueryError as exc:
            return _err(f"Error: invalid css selector {args.query!r}: {exc}")
        query_text = css_mode is not None
        try:
            xpath = etree.XPath(expr)
        except etree.XPathError as exc:
            return _err(f"Error: invalid css selector {args.query!r}: {exc}")
    else:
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
        if query_text:
            lines = [_norm(str(item)) for item in result if not _is_element(item)]
            lines = [line for line in lines if line]
            if lines:
                sys.stdout.write("\n".join(lines) + "\n")
            return 0
        if text_mode is not None and any(_is_element(item) for item in result):
            lines = []
            for item in result:
                if _is_element(item):
                    lines.append(_norm(_element_text(item, text_mode)))
                elif not isinstance(item, etree._Element):
                    lines.append(_norm(str(item)))
            lines = [line for line in lines if line]
            if lines:
                sys.stdout.write("\n".join(lines) + "\n")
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
