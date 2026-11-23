#!/usr/bin/env python3
"""xjq: query XML from stdin with XPath 1.0."""
import argparse
import re
import sys

from lxml import etree

try:
    import cssselect
    from cssselect.parser import tokenize as _css_tokenize
except ImportError:  # pragma: no cover
    cssselect = None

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


class CSSQueryError(Exception):
    pass


def _split_css_groups(query):
    """Split a CSS query on top-level commas.

    Returns a list of (source, text_mode) where text_mode is None,
    "direct" (``sel::text``) or "all" (``sel ::text``) and source is the
    selector with any ``::text`` pseudo-element removed.
    """
    tokens = list(_css_tokenize(query))
    groups = []
    depth = 0
    start = 0
    current = []
    for tok in tokens:
        if tok.type == "EOF" or (
            tok.type == "DELIM" and tok.value == "," and depth == 0
        ):
            end = tok.pos
            groups.append((start, end, current))
            start = end + 1
            current = []
            continue
        if tok.type == "DELIM" and tok.value in "([":
            depth += 1
        elif tok.type == "DELIM" and tok.value in ")]":
            depth -= 1
        current.append(tok)

    result = []
    for gstart, gend, toks in groups:
        mode = None
        src = query[gstart:gend]
        for i in range(len(toks) - 2):
            a, b, c = toks[i], toks[i + 1], toks[i + 2]
            if (
                a.type == "DELIM" and a.value == ":"
                and b.type == "DELIM" and b.value == ":"
                and c.type == "IDENT" and c.value.lower() == "text"
            ):
                if any(t.type != "S" for t in toks[i + 3:]):
                    raise CSSQueryError("::text must end the selector")
                before = toks[:i]
                # "sel ::text" (whitespace before, with a real selector)
                # selects descendant text; "sel::text" selects direct text.
                if before and before[-1].type == "S" and any(
                    t.type != "S" for t in before
                ):
                    mode = "all"
                else:
                    mode = "direct"
                end_text = c.pos + len(c.value)
                src = query[gstart:a.pos] + query[end_text:gend]
                break
        src = src.strip()
        if not src:
            src = "*"
        result.append((src, mode))
    return result


def css_to_xpath(query):
    """Translate a CSS query into (xpath, extracts_text)."""
    if cssselect is None:
        raise CSSQueryError("cssselect is not installed")
    if not query.strip():
        raise CSSQueryError("empty selector")
    translator = cssselect.GenericTranslator()
    try:
        groups = _split_css_groups(query)
        modes = {mode for _, mode in groups}
        if len(modes) > 1:
            if None in modes:
                raise CSSQueryError(
                    "cannot mix ::text and non-text selectors"
                )
            raise CSSQueryError(
                "cannot mix direct (sel::text) and descendant (sel ::text) "
                "text modes"
            )
        mode = modes.pop()
        if mode is None:
            return translator.css_to_xpath(query), False
        parts = []
        for src, _ in groups:
            base = translator.css_to_xpath(src)
            axis = "child" if mode == "direct" else "descendant"
            parts.append(f"({base})/{axis}::text()")
        return " | ".join(parts), True
    except (cssselect.SelectorError, cssselect.xpath.ExpressionError) as exc:
        raise CSSQueryError(str(exc)) from exc


def extract_text(result, mode):
    """Replace element results by their direct or descendant text nodes."""
    if not isinstance(result, list):
        return result
    out = []
    for item in result:
        if isinstance(item, etree._Element) and not isinstance(
            item, (etree._Comment, etree._ProcessingInstruction)
        ):
            if mode == "all":
                text = normalize(" ".join(item.xpath("descendant::text()")))
                if text:
                    out.append(text)
            else:
                out.extend(item.xpath("text()"))
        else:
            out.append(item)
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="xjq", description="Query XML from stdin with XPath 1.0."
    )
    parser.add_argument("query", metavar="QUERY", help="XPath expression")
    parser.add_argument("infile", metavar="INFILE", nargs="?", help="ignored")
    parser.add_argument(
        "--css", action="store_true", help="interpret QUERY as a CSS selector"
    )
    parser.add_argument(
        "-t", "--text", action="store_true",
        help="extract direct text from matched elements",
    )
    parser.add_argument(
        "--text-all", action="store_true",
        help="extract all descendant text from matched elements",
    )
    args = parser.parse_args(argv)

    text_mode = "all" if args.text_all else ("direct" if args.text else None)

    query = args.query
    if args.css:
        try:
            query, _ = css_to_xpath(args.query)
        except CSSQueryError as exc:
            print(f"Error: invalid css selector: {exc}", file=sys.stderr)
            return 1

    try:
        xpath = etree.XPath(query)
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

    if text_mode:
        result = extract_text(result, text_mode)

    lines = render(result)
    if lines:
        out = "\n".join(lines) + "\n"
        sys.stdout.buffer.write(out.encode("utf-8"))
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
