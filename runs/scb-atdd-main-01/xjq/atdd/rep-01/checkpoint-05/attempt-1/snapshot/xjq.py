#!/usr/bin/env python3
"""xjq: query XML/JSON from a file or stdin with XPath 1.0 or CSS selectors."""
import argparse
import copy
import json
import re
import sys

from lxml import etree
from cssselect import GenericTranslator, SelectorError

_WS = re.compile(r"\s+")


def normalize(text):
    return _WS.sub(" ", text).strip()


def format_number(value):
    if value != value:  # NaN
        return "NaN"
    if value in (float("inf"), float("-inf")):
        return "Infinity" if value > 0 else "-Infinity"
    if value == int(value):
        return str(int(value))
    return repr(value)


COMPACT = False


def serialize_element(node):
    if COMPACT:
        return etree.tostring(node, encoding="unicode", with_tail=False)
    node = copy.deepcopy(node)
    node.tail = None
    etree.indent(node, space="  ")
    return etree.tostring(node, encoding="unicode", pretty_print=True,
                          with_tail=False).rstrip("\n")


def direct_text(elem):
    parts = [elem.text or ""]
    parts.extend(child.tail or "" for child in elem)
    return normalize("".join(parts))


def all_text(elem):
    return normalize("".join(elem.itertext()))


def is_plain_element(node):
    return (etree.iselement(node)
            and not isinstance(node, (etree._Comment,
                                      etree._ProcessingInstruction)))


def split_selector_group(query):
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
        elif ch == "\\" and i + 1 < len(query):
            buf.append(ch)
            buf.append(query[i + 1])
            i += 1
        elif ch in "([":
            depth += 1
            buf.append(ch)
        elif ch in ")]":
            depth -= 1
            buf.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return parts


_TEXT_PSEUDO = re.compile(r"^(.*?)(\s*)::text\s*$", re.S)


class QueryError(Exception):
    pass


def compile_css(query):
    """Return (xpath_string, text_mode) where text_mode is None,
    'direct' or 'all'."""
    translator = GenericTranslator()
    parts = split_selector_group(query)
    modes = set()
    xpaths = []
    for part in parts:
        m = _TEXT_PSEUDO.match(part)
        if m:
            sel = m.group(1).strip()
            mode = "all" if (m.group(2) or not sel) else "direct"
            if not sel:
                sel = "*" if mode == "direct" else ":root"
        else:
            sel, mode = part.strip(), None
        modes.add(mode)
        if not sel:
            raise QueryError("invalid css selector: empty selector")
        try:
            xpaths.append(translator.css_to_xpath(sel))
        except SelectorError as exc:
            raise QueryError(f"invalid css selector: {exc}")
    if len(modes) > 1:
        raise QueryError("invalid css selector: cannot mix direct (::text) "
                         "and descendant ( ::text) text modes or mix "
                         "::text with plain selectors")
    mode = modes.pop()
    union = " | ".join(xpaths)
    if mode == "direct":
        return f"({union})/text()", mode
    if mode == "all":
        return f"({union})/descendant::text()", mode
    return union, None


def render_text_nodes(result):
    return [t for t in (normalize(str(s)) for s in result) if t]


def render_extracted(result, mode):
    """Apply --text/--text-all extraction to an XPath result list."""
    extract = all_text if mode == "all" else direct_text
    out = []
    for item in result:
        if isinstance(item, etree._ElementTree):
            item = item.getroot()
        if is_plain_element(item):
            text = extract(item)
            if text:
                out.append(text)
        elif isinstance(item, str):
            out.append(normalize(str(item)))
        else:
            out.extend(render([item]))
    return out


def has_top_level_union(query):
    """True if the XPath query contains a '|' outside quotes/brackets."""
    depth, quote = 0, None
    for ch in query:
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        elif ch == "|" and depth == 0:
            return True
    return False


def _as_element(item):
    if isinstance(item, etree._ElementTree):
        return item.getroot()
    return item


def render_json(result, first):
    """Export element results as a JSON array, or None if not applicable."""
    if not isinstance(result, list) or not result:
        return None
    if not is_plain_element(_as_element(result[0])):
        return None
    elems = [e for e in map(_as_element, result) if is_plain_element(e)]
    if first:
        elems = elems[:1]
    data = [{e.tag if isinstance(e.tag, str) else str(e.tag): direct_text(e)}
            for e in elems]
    return json.dumps(data, indent=0 if COMPACT else 2, ensure_ascii=False)


def render(result):
    """Return list of output lines for an XPath result."""
    if isinstance(result, bool):
        return ["true" if result else "false"]
    if isinstance(result, float):
        return [format_number(result)]
    if isinstance(result, str):
        return [normalize(result)]
    if not isinstance(result, list):
        return [normalize(str(result))]
    if not result:
        return []

    # Element-type results: output only the first one, pretty-printed.
    first = result[0]
    if etree.iselement(first) and not isinstance(first, str):
        if isinstance(first, (etree._Comment, etree._ProcessingInstruction)):
            return [etree.tostring(first, encoding="unicode", with_tail=False)]
        return [serialize_element(first)]
    if isinstance(first, etree._ElementTree):
        return [serialize_element(first.getroot())]

    out = []
    for item in result:
        if isinstance(item, str):
            out.append(normalize(str(item)))
        elif etree.iselement(item):
            out.append(serialize_element(item))
        else:
            out.append(normalize(str(item)))
    return out


# ---------- JSON input ----------

class JSONKeyError(Exception):
    pass


class _Pairs(list):
    """Ordered JSON object as a list of (key, value) pairs."""


# XML 1.0 Name production, without ':' (namespace prefixes are not allowed).
_NAME_START = ("A-Z_a-z\u00C0-\u00D6\u00D8-\u00F6\u00F8-\u02FF\u0370-\u037D"
               "\u037F-\u1FFF\u200C-\u200D\u2070-\u218F\u2C00-\u2FEF"
               "\u3001-\uD7FF\uF900-\uFDCF\uFDF0-\uFFFD"
               "\U00010000-\U000EFFFF")
_NAME_CHARS = _NAME_START + "\\-.0-9\u00B7\u0300-\u036F\u203F-\u2040"
_XML_NAME = re.compile(f"[{_NAME_START}][{_NAME_CHARS}]*\\Z")


def _json_type(value):
    if isinstance(value, _Pairs):
        return "dict"
    if isinstance(value, list):
        return "list"
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    return "str"


def _json_scalar_text(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return format_number(value)
    return str(value)


def _fill_json(elem, value):
    if isinstance(value, _Pairs):
        children = value
    elif isinstance(value, list):
        children = [("item", v) for v in value]
    else:
        text = _json_scalar_text(value)
        if text:
            elem.text = text
        return
    for key, child in children:
        if not _XML_NAME.match(key):
            raise JSONKeyError(f"invalid json key {key!r}: not a valid "
                               f"xml element name")
        sub = etree.SubElement(elem, key)
        sub.set("type", _json_type(child))
        _fill_json(sub, child)


def try_parse_json(data):
    """Return the parsed JSON object/array, or None if the input is not
    a JSON object or array (top-level primitives are rejected)."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    text = text.strip()
    if not text or text[0] not in "{[":
        return None
    try:
        value = json.loads(text, object_pairs_hook=_Pairs)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, list) else None


def json_to_xml(value):
    root = etree.Element("root")
    _fill_json(root, value)
    return root


def main(argv=None):
    parser = argparse.ArgumentParser(prog="xjq",
                                     description="XPath/CSS querying of XML/JSON from a file or stdin")
    parser.add_argument("query", help="XPath expression (or CSS selector with --css)")
    parser.add_argument("infile", nargs="?",
                        help="input file (defaults to stdin)")
    parser.add_argument("extra", nargs="*", help=argparse.SUPPRESS)
    parser.add_argument("-f", "--first", action="store_true",
                        help="return only the first result")
    parser.add_argument("-c", "--compact", action="store_true",
                        help="compact XML output")
    parser.add_argument("--css", action="store_true",
                        help="interpret QUERY as a CSS selector")
    parser.add_argument("-t", "--text", action="store_true",
                        help="extract direct text of matched elements")
    parser.add_argument("--text-all", action="store_true",
                        help="extract all descendant text of matched elements")
    parser.add_argument("-j", "--json", action="store_true",
                        help="export matched elements as a JSON array")
    args = parser.parse_intermixed_args(argv)
    global COMPACT
    COMPACT = args.compact

    extract_mode = "all" if args.text_all else ("direct" if args.text else None)
    css_text_mode = None
    if args.css:
        try:
            xpath_src, css_text_mode = compile_css(args.query)
        except QueryError as exc:
            sys.stderr.write(f"error: {exc}\n")
            return 1
    else:
        xpath_src = args.query

    try:
        xpath = etree.XPath(xpath_src)
    except etree.XPathError as exc:
        kind = "css selector" if args.css else "xpath expression"
        sys.stderr.write(f"error: invalid {kind}: {exc}\n")
        return 1

    from_file = args.infile is not None
    if from_file:
        try:
            with open(args.infile, "rb") as fh:
                raw = fh.read()
            data = raw.decode("utf-8-sig").encode("utf-8")
        except OSError as exc:
            sys.stderr.write(f"error: cannot read file {args.infile!r}: "
                             f"{exc.strerror or exc}\n")
            return 1
        except UnicodeDecodeError as exc:
            sys.stderr.write(f"error: cannot decode file {args.infile!r} "
                             f"as utf-8: {exc}\n")
            return 1
    else:
        data = sys.stdin.buffer.read()
    if not data.strip():
        sys.stderr.write("error: failed to parse xml: empty input\n")
        return 1
    json_value = try_parse_json(data)
    if json_value is not None:
        try:
            root = json_to_xml(json_value)
        except (JSONKeyError, ValueError) as exc:
            sys.stderr.write(f"error: invalid json input: {exc}\n")
            return 1
    else:
        try:
            parser_ = etree.XMLParser(resolve_entities=False, no_network=True,
                                      huge_tree=True,
                                      encoding="utf-8" if from_file else None)
            root = etree.fromstring(data, parser_)
        except etree.XMLSyntaxError as exc:
            sys.stderr.write(f"error: failed to parse xml: {exc}\n")
            return 1

    try:
        result = xpath(root.getroottree())
    except etree.XPathError as exc:
        sys.stderr.write(f"error: xpath evaluation failed: {exc}\n")
        return 1

    json_out = None
    if not args.css and extract_mode is None and args.json:
        json_out = render_json(result, args.first)
    if json_out is not None:
        sys.stdout.buffer.write((json_out + "\n").encode("utf-8"))
        return 0

    if css_text_mode is not None:
        lines = render_text_nodes(result)
    elif (extract_mode == "all" and not args.css and isinstance(result, list)
          and result and has_top_level_union(args.query)
          and all(is_plain_element(_as_element(i)) for i in result)):
        # Union + --text-all: concatenate text across all union matches.
        nodes = result[:1] if args.first else result
        text = normalize(" ".join(all_text(_as_element(n)) for n in nodes))
        lines = [text] if text else []
    elif extract_mode is not None and isinstance(result, list):
        # No-op when the query already yields text nodes/strings.
        lines = render_extracted(result, extract_mode)
    else:
        lines = render(result)
    if args.first:
        lines = lines[:1]
    if lines:
        sys.stdout.buffer.write(("\n".join(lines) + "\n").encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
