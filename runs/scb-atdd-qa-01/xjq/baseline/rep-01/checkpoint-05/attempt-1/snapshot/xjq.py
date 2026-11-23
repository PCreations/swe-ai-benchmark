#!/usr/bin/env python3
"""xjq: evaluate an XPath 1.0 query against XML read from stdin."""
import argparse
import copy
import decimal
import json
import math
import sys

from lxml import etree


def collapse(text):
    return " ".join(str(text).split())


def format_number(value):
    if math.isnan(value):
        return "NaN"
    if math.isinf(value):
        return "Infinity" if value > 0 else "-Infinity"
    if value == int(value):
        return str(int(value))
    return repr(value)


def serialize_node(node, compact=False):
    if compact:
        out = etree.tostring(node, encoding="unicode", with_tail=False)
    elif isinstance(node, etree._Element) and isinstance(node.tag, str):
        node = copy.deepcopy(node)
        node.tail = None
        etree.indent(node, space="  ")
        out = etree.tostring(node, pretty_print=True, encoding="unicode", with_tail=False)
    else:
        out = etree.tostring(node, encoding="unicode", with_tail=False)
    return out.rstrip("\n") + "\n"


def render(result, compact=False):
    """Return output text for an XPath result (may be empty string)."""
    if isinstance(result, bool):
        return "true\n" if result else "false\n"
    if isinstance(result, float):
        return format_number(result) + "\n"
    if isinstance(result, (str, bytes)):
        if isinstance(result, bytes):
            result = result.decode("utf-8", "replace")
        text = collapse(result)
        return text + "\n" if text else ""
    if isinstance(result, list):
        if not result:
            return ""
        first = result[0]
        if isinstance(first, etree._Element):
            return serialize_node(first, compact)
        lines = []
        for item in result:
            if isinstance(item, etree._Element):
                text = collapse("".join(item.itertext()))
            else:
                text = collapse(item)
            if text:
                lines.append(text)
        return "\n".join(lines) + "\n" if lines else ""
    return collapse(result) + "\n"


class CSSQueryError(Exception):
    pass


def split_selectors(query):
    """Split a CSS selector group on top-level commas."""
    parts, buf, depth, quote, i = [], [], 0, None, 0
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
        elif ch == "," and depth <= 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return parts


def css_to_xpath(query):
    """Translate CSS (with ::text extension) to XPath. Returns (xpath, text_mode)."""
    from cssselect import GenericTranslator, SelectorError

    translator = GenericTranslator()
    modes = set()
    xpaths = []
    for raw in split_selectors(query):
        part = raw.strip()
        if not part:
            raise CSSQueryError("empty selector")
        mode = None
        if part.endswith("::text"):
            base = part[: -len("::text")]
            if not base or base[-1].isspace():
                mode = "all"
            else:
                mode = "direct"
            base = base.strip()
        else:
            base = part
        modes.add(mode)
        if len(modes) > 1:
            if None in modes:
                raise CSSQueryError("cannot mix ::text and non-text selectors")
            raise CSSQueryError("cannot mix direct (sel::text) and descendant (sel ::text) text selectors")
        try:
            if base:
                xp = translator.css_to_xpath(base, prefix="descendant-or-self::")
            else:
                xp = "descendant-or-self::*"
        except (SelectorError, Exception) as exc:
            raise CSSQueryError(str(exc) or exc.__class__.__name__)
        if mode == "direct":
            xp = "(%s)/text()" % xp
        elif mode == "all":
            xp = "(%s)/descendant::text()" % xp
        xpaths.append(xp)
    return " | ".join(xpaths), modes.pop()


def extract_text(result, mode):
    """Text extraction over a node-set result; mode is 'direct' or 'all'."""
    lines = []
    for item in result:
        if isinstance(item, etree._Element):
            if mode == "all":
                raw = "".join(t for t in item.itertext())
            else:
                raw = "".join(item.xpath("text()"))
        elif isinstance(item, bytes):
            raw = item.decode("utf-8", "replace")
        else:
            raw = str(item)
        text = collapse(raw)
        if text:
            lines.append(text)
    return "\n".join(lines) + "\n" if lines else ""


def _scan(query):
    """Yield (index, char, depth, in_quote) for each character of an XPath query."""
    quote, depth = None, 0
    for i, ch in enumerate(query):
        if quote:
            yield i, ch, depth, True
            if ch == quote:
                quote = None
            continue
        if ch in "\"'":
            quote = ch
            yield i, ch, depth, True
            continue
        if ch in ")]":
            depth -= 1
        yield i, ch, depth, False
        if ch in "([":
            depth += 1


def has_union(query):
    """True if the query contains an XPath '|' operator outside string literals."""
    return any(ch == "|" and not q for _, ch, _, q in _scan(query))


def split_union(query):
    """Split an XPath expression into its union sub-paths (at any nesting level)."""
    parts, start = [], 0
    for i, ch, _, q in _scan(query):
        if ch == "|" and not q:
            parts.append(query[start:i])
            start = i + 1
    parts.append(query[start:])
    # strip unbalanced grouping parens left over from nested unions
    cleaned = []
    for part in parts:
        p = part.strip()
        while p.startswith("(") and p.count("(") > p.count(")"):
            p = p[1:].strip()
        while p.endswith(")") and p.count(")") > p.count("("):
            p = p[:-1].strip()
        cleaned.append(p)
    return cleaned


_TEXT_FUNCS = ("string(", "normalize-space(", "concat(", "substring", "translate(",
               "name(", "local-name(", "namespace-uri(")


def extracts_text(subpath):
    """Heuristic: does this XPath sub-path already produce text/attribute values?"""
    s = "".join(subpath.split())
    while s.startswith("(") and s.endswith(")"):
        s = s[1:-1]
    if not s:
        return False
    if s.startswith(_TEXT_FUNCS):
        return True
    cut = -1
    for i, ch, depth, q in _scan(s):
        if ch == "/" and depth == 0 and not q:
            cut = i
    last = s[cut + 1:]
    # strip trailing predicates
    while last.endswith("]"):
        stripped = False
        for i, ch, depth, q in _scan(last):
            if ch == "[" and depth == 0 and not q:
                last = last[:i]
                stripped = True
                break
        if not stripped:
            break
    return (last.startswith("@") or last.startswith("attribute::")
            or last == "text()" or last.endswith("::text()")
            or last.startswith(_TEXT_FUNCS))


def export_json(result, compact=False, first=False):
    items = []
    for item in result:
        if isinstance(item, etree._Element) and isinstance(item.tag, str):
            tag = etree.QName(item).localname
            text = collapse("".join(item.xpath("text()")))
            items.append({tag: text})
            if first:
                break
    return json.dumps(items, indent=0 if compact else 2, ensure_ascii=False) + "\n"


class JSONKeyError(Exception):
    pass


def try_parse_json(data):
    """Return parsed JSON object/array, or None if input is not such JSON."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    stripped = text.strip()
    if not stripped or stripped[0] not in "{[":
        return None
    try:
        value = json.loads(stripped, parse_float=decimal.Decimal,
                           object_pairs_hook=lambda pairs: ("__dict__", pairs))
    except (ValueError, RecursionError):
        return None
    if isinstance(value, list) or (isinstance(value, tuple) and value[0] == "__dict__"):
        return value
    return None


def json_number_text(value):
    if isinstance(value, float):
        return format_number(value)
    if isinstance(value, decimal.Decimal):
        if not value.is_finite():
            return format_number(float(value))
        if value == value.to_integral_value():
            return str(int(value))
        return format(value.normalize(), "f")
    return str(value)


def make_element(parent, tag):
    try:
        if not isinstance(tag, str) or ":" in tag:
            raise ValueError
        return etree.SubElement(parent, tag)
    except ValueError:
        raise JSONKeyError("invalid json key %r: not a valid xml element name" % (tag,))


def fill_json(elem, value):
    if isinstance(value, tuple) and value and value[0] == "__dict__":
        elem.set("type", "dict")
        for key, sub in value[1]:
            fill_json(make_element(elem, key), sub)
    elif isinstance(value, list):
        elem.set("type", "list")
        for sub in value:
            fill_json(etree.SubElement(elem, "item"), sub)
    elif value is None:
        elem.set("type", "null")
    elif isinstance(value, bool):
        elem.set("type", "bool")
        elem.text = "true" if value else "false"
    elif isinstance(value, int):
        elem.set("type", "int")
        elem.text = str(value)
    elif isinstance(value, (float, decimal.Decimal)):
        elem.set("type", "float")
        elem.text = json_number_text(value)
    else:
        elem.set("type", "str")
        elem.text = value


def json_to_xml(value):
    root = etree.Element("root")
    if isinstance(value, list):
        for sub in value:
            fill_json(etree.SubElement(root, "item"), sub)
    else:
        for key, sub in value[1]:
            fill_json(make_element(root, key), sub)
    return root


def main(argv=None):
    ap = argparse.ArgumentParser(prog="xjq.py", description="XPath querying of XML from stdin")
    ap.add_argument("query", metavar="QUERY", help="XPath expression")
    ap.add_argument("infile", metavar="INFILE", nargs="?", help="input file (default: stdin)")
    ap.add_argument("extra", nargs="*", help=argparse.SUPPRESS)
    ap.add_argument("--css", action="store_true", help="interpret QUERY as a CSS selector")
    ap.add_argument("-t", "--text", action="store_true", help="extract direct text of matched elements")
    ap.add_argument("--text-all", action="store_true", help="extract all descendant text of matched elements")
    ap.add_argument("-f", "--first", action="store_true", help="return only the first result")
    ap.add_argument("-c", "--compact", action="store_true", help="compact XML output")
    ap.add_argument("-j", "--json", action="store_true", help="export element results as JSON")
    args = ap.parse_args(argv)

    text_mode = None
    if args.text_all:
        text_mode = "all"
    elif args.text:
        text_mode = "direct"

    if args.css:
        try:
            expr, css_text = css_to_xpath(args.query)
        except CSSQueryError as exc:
            sys.stderr.write("Error: invalid css selector %r: %s\n" % (args.query, exc))
            return 1
        if css_text:
            text_mode = None  # query already extracts text
        try:
            xpath = etree.XPath(expr)
        except etree.XPathError as exc:
            sys.stderr.write("Error: invalid css selector %r: %s\n" % (args.query, exc))
            return 1
    else:
        try:
            xpath = etree.XPath(args.query)
        except etree.XPathError as exc:
            sys.stderr.write("Error: invalid xpath expression %r: %s\n" % (args.query, exc))
            return 1

    if args.infile is not None:
        try:
            with open(args.infile, "rb") as fh:
                raw = fh.read()
            data = raw.decode("utf-8-sig").encode("utf-8")
        except OSError as exc:
            sys.stderr.write("Error: cannot read input file %r: %s\n"
                             % (args.infile, exc.strerror or exc))
            return 1
        except UnicodeDecodeError as exc:
            sys.stderr.write("Error: cannot decode input file %r as utf-8: %s\n" % (args.infile, exc))
            return 1
    else:
        data = sys.stdin.buffer.read()
    if not data.strip():
        sys.stderr.write("Error: failed to parse xml: empty input\n")
        return 1
    parsed_json = try_parse_json(data)
    if parsed_json is not None:
        try:
            root = json_to_xml(parsed_json)
        except JSONKeyError as exc:
            sys.stderr.write("Error: %s\n" % exc)
            return 1
        except RecursionError:
            sys.stderr.write("Error: invalid json input: nesting too deep\n")
            return 1
    else:
        root = None
    parser = etree.XMLParser(remove_blank_text=True, resolve_entities=False,
                             no_network=True, huge_tree=True)
    if root is None:
        try:
            root = etree.fromstring(data, parser)
        except (etree.XMLSyntaxError, ValueError) as exc:
            sys.stderr.write("Error: failed to parse xml input: %s\n" % exc)
            return 1

    union = False
    if not args.css and has_union(args.query):
        union = True
        if text_mode and any(extracts_text(p) for p in split_union(args.query)):
            text_mode = None  # query already extracts text

    try:
        result = xpath(root)
    except etree.XPathError as exc:
        if args.css:
            sys.stderr.write("Error: invalid css selector %r: %s\n" % (args.query, exc))
        else:
            sys.stderr.write("Error: invalid xpath expression %r: %s\n" % (args.query, exc))
        return 1

    if union and text_mode == "all" and isinstance(result, list):
        nodes = result[:1] if args.first else result
        parts = []
        for item in nodes:
            if isinstance(item, etree._Element):
                parts.append("".join(item.itertext()))
            elif isinstance(item, bytes):
                parts.append(item.decode("utf-8", "replace"))
            else:
                parts.append(str(item))
        text = collapse(" ".join(parts))
        if text:
            sys.stdout.write(text + "\n")
        return 0

    if (args.json and not text_mode and not args.css and isinstance(result, list)
            and (not result or isinstance(result[0], etree._Element))):
        sys.stdout.write(export_json(result, args.compact, args.first))
        return 0

    if text_mode and isinstance(result, list):
        out = extract_text(result, text_mode)
    else:
        out = render(result, args.compact)
    if out and args.first and isinstance(result, list):
        if not (result and isinstance(result[0], etree._Element) and not text_mode):
            out = out.split("\n", 1)[0] + "\n"
    if out:
        sys.stdout.write(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
