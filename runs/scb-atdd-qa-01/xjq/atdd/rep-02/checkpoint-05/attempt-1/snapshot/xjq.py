#!/usr/bin/env python3
"""xjq: query XML from a file or stdin with XPath 1.0 or CSS selectors."""
import argparse
import copy
import json
from decimal import Decimal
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


_JSON_INPUT = False


def _mark_empty_json_strings(node):
    # JSON empty strings carry empty (not absent) text: serialize them with an
    # explicit end tag, e.g. <key type="str"></key>.
    for el in node.iter(tag=etree.Element):
        if el.get("type") == "str" and el.text is None and len(el) == 0:
            el.text = ""


def _serialize(node, compact=False):
    if isinstance(node, etree._Element) and not isinstance(
        node, (etree._Comment, etree._ProcessingInstruction, etree._Entity)
    ):
        node = copy.deepcopy(node)
        node.tail = None
        if not compact:
            etree.indent(node, space="  ")
        if _JSON_INPUT:
            _mark_empty_json_strings(node)
        return etree.tostring(node, pretty_print=not compact, encoding="unicode").rstrip("\n")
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


class JsonKeyError(Exception):
    pass


def _json_number(value):
    if isinstance(value, int):
        return str(value)
    if value != value or value in (float("inf"), float("-inf")):
        return repr(value)
    if value.is_integer():
        return str(int(value))
    text = format(Decimal(repr(value)).normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _json_fill(el, value):
    if isinstance(value, bool):
        el.set("type", "bool")
        el.text = "true" if value else "false"
    elif value is None:
        el.set("type", "null")
    elif isinstance(value, int):
        el.set("type", "int")
        el.text = _json_number(value)
    elif isinstance(value, float):
        el.set("type", "float")
        el.text = _json_number(value)
    elif isinstance(value, str):
        el.set("type", "str")
        # An empty string has no text node (same as XML <x></x>).
        el.text = value if value else None
    elif isinstance(value, dict):
        el.set("type", "dict")
        _json_children(el, value)
    elif isinstance(value, list):
        el.set("type", "list")
        _json_children(el, value)


def _json_child(parent, tag):
    if not isinstance(tag, str) or not tag or ":" in tag:
        raise JsonKeyError(tag)
    try:
        return etree.SubElement(parent, tag)
    except ValueError as exc:
        raise JsonKeyError(tag) from exc


def _json_children(el, value):
    if isinstance(value, dict):
        for key, item in value.items():
            _json_fill(_json_child(el, key), item)
    else:
        for item in value:
            _json_fill(etree.SubElement(el, "item"), item)


def _try_json(data):
    """Return parsed JSON object/array, or None if input is not such JSON."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    stripped = text.strip()
    if not stripped or stripped[0] not in "{[":
        return None
    try:
        value = json.loads(stripped)
    except (ValueError, RecursionError):
        return None
    if not isinstance(value, (dict, list)):
        return None
    return value


def _json_to_xml(value):
    root = etree.Element("root")
    _json_children(root, value)
    return root


def _split_union(query):
    """Split an XPath expression on top-level '|' operators."""
    parts, buf, depth, quote = [], [], 0, None
    for ch in query:
        if quote:
            buf.append(ch)
            if ch == quote:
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
        elif ch == "|" and depth <= 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))
    return [p.strip() for p in parts]


_TEXT_STEP = re.compile(
    r"(?:text\(\s*\)|@[\w.:*-]+|attribute::[\w.:*-]+|comment\(\s*\)"
    r"|processing-instruction\([^)]*\))\s*$"
)


def _subpath_extracts_text(path):
    return bool(_TEXT_STEP.search(path)) or bool(re.match(r"^\s*(string|normalize-space|concat|substring\w*)\s*\(", path))


def _tag_name(el):
    q = etree.QName(el)
    return f"{el.prefix}:{q.localname}" if el.prefix else q.localname


def main(argv=None):
    parser = argparse.ArgumentParser(description="XPath query of XML read from stdin")
    parser.add_argument("query", help="XPath 1.0 expression (or CSS selector with --css)")
    parser.add_argument("infile", nargs="?", help="input file (takes precedence over stdin)")
    parser.add_argument("extra", nargs="*", help=argparse.SUPPRESS)
    parser.add_argument("-f", "--first", action="store_true", help="return only the first result")
    parser.add_argument("-c", "--compact", action="store_true", help="compact XML output")
    parser.add_argument("--css", action="store_true", help="interpret QUERY as a CSS selector")
    parser.add_argument("-t", "--text", action="store_true", help="extract direct text of matched elements")
    parser.add_argument("--text-all", action="store_true", help="extract all descendant text of matched elements")
    parser.add_argument("-j", "--json", action="store_true", help="export matched elements as JSON")
    args = parser.parse_args(argv)

    union_parts = [] if args.css else _split_union(args.query)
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

    if args.infile is not None:
        try:
            with open(args.infile, "rb") as fh:
                raw = fh.read()
            data = raw.decode("utf-8-sig").encode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            return _err(f"Error: cannot read file {args.infile!r}: {exc}")
    else:
        data = sys.stdin.buffer.read()
    if not data.strip():
        return _err("Error: failed to parse xml: empty input")
    json_value = _try_json(data)
    if json_value is not None:
        try:
            root = _json_to_xml(json_value)
            global _JSON_INPUT
            _JSON_INPUT = True
        except JsonKeyError as exc:
            return _err(f"Error: invalid json key {exc.args[0]!r}: not a valid XML element name")
        except RecursionError:
            return _err("Error: invalid json input: nesting too deep")
    else:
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
        if args.css:
            return _err(f"Error: invalid css selector {args.query!r}: {exc}")
        return _err(f"Error: xpath evaluation failed for {args.query!r}: {exc}")

    def emit(lines, drop_empty=True):
        if drop_empty:
            lines = [line for line in lines if line]
        if args.first:
            lines = lines[:1]
        if lines:
            sys.stdout.write("\n".join(lines) + "\n")
        return 0

    if isinstance(result, list):
        if not result:
            return 0
        if query_text:
            return emit([_norm(str(item)) for item in result if not _is_element(item)])
        is_union = len(union_parts) > 1
        if is_union and text_mode is not None and (
            any(_subpath_extracts_text(p) for p in union_parts)
            or any(not _is_element(item) for item in result)
        ):
            text_mode = None
        if is_union and text_mode == "all":
            nodes = result[:1] if args.first else result
            out = _norm(" ".join("".join(el.itertext()) for el in nodes))
            if out:
                sys.stdout.write(out + "\n")
            return 0
        if text_mode is not None and any(_is_element(item) for item in result):
            lines = []
            for item in result:
                if _is_element(item):
                    lines.append(_norm(_element_text(item, text_mode)))
                elif not isinstance(item, etree._Element):
                    lines.append(_norm(str(item)))
            return emit(lines)
        first = result[0]
        if args.json and not args.css and _is_element(first):
            elems = [item for item in result if _is_element(item)]
            if args.first:
                elems = elems[:1]
            data = [{_tag_name(el): _norm(_element_text(el, "direct"))} for el in elems]
            sys.stdout.write(json.dumps(data, indent=0 if args.compact else 2, ensure_ascii=False) + "\n")
            return 0
        if isinstance(first, etree._Element):
            out = _serialize(first, compact=args.compact)
            if out:
                sys.stdout.write(out + "\n")
            return 0
        return emit(
            [_norm(str(item)) for item in result if not isinstance(item, etree._Element)],
            drop_empty=False,
        )

    out = _format_scalar(result)
    sys.stdout.write(out + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
