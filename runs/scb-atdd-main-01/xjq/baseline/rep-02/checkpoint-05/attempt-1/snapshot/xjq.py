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


class JsonKeyError(ValueError):
    pass


def _json_number(value):
    if isinstance(value, int):
        return str(value)
    if value != value or value in (float("inf"), float("-inf")):
        raise ValueError("invalid json number")
    if value.is_integer():
        return str(int(value))
    text = repr(value)
    if "e" in text or "E" in text:
        from decimal import Decimal
        text = format(Decimal(text), "f")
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
        el.text = value
    elif isinstance(value, dict):
        el.set("type", "dict")
        _json_children(el, value)
    elif isinstance(value, list):
        el.set("type", "list")
        _json_children(el, value)


def _json_children(parent, value):
    if isinstance(value, dict):
        for key, sub in value.items():
            try:
                child = etree.SubElement(parent, key)
            except (ValueError, TypeError):
                raise JsonKeyError("Invalid json input: key %r is not a valid XML element name" % key)
            _json_fill(child, sub)
    else:
        for sub in value:
            child = etree.SubElement(parent, "item")
            _json_fill(child, sub)


def _reject_constant(name):
    raise ValueError("invalid json constant %s" % name)


def try_parse_json(data):
    """Return an lxml tree if data is a JSON object/array, else None."""
    import json
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    stripped = text.strip()
    if not stripped or stripped[0] not in "{[":
        return None
    try:
        value = json.loads(stripped, parse_constant=_reject_constant)
    except ValueError:
        return None
    if not isinstance(value, (dict, list)):
        return None
    root = etree.Element("root")
    _json_children(root, value)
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


def serialize_node(node, compact=False):
    if isinstance(node, etree._Element):
        node = copy.deepcopy(node)
        node.tail = None
        if compact:
            return etree.tostring(node, encoding="unicode", with_tail=False) + "\n"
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


def render(result, first=False, compact=False):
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
                return serialize_node(item, compact)
        lines = []
        for item in result:
            if isinstance(item, tuple):  # namespace nodes: (prefix, uri)
                item = item[1]
            text = normalize_text(item)
            if text:
                lines.append(text)
                if first:
                    break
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


def split_union(query):
    """Split an XPath expression on top-level '|' operators."""
    parts, buf, depth, quote = [], [], 0, None
    for ch in query:
        if quote:
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        elif ch == "|" and depth == 0:
            parts.append("".join(buf))
            buf = []
            continue
        buf.append(ch)
    parts.append("".join(buf))
    return [x.strip() for x in parts]


_TEXT_TAIL_RE = re.compile(
    r"(?:text\(\s*\)|@[\w.:*-]+|attribute::[\w.:*-]+|"
    r"(?:string|normalize-space|concat|substring(?:-before|-after)?|name|local-name|"
    r"namespace-uri|translate|count|sum|number|string-length)\s*\(.*\))\s*$",
    re.S)


def subpath_extracts_text(tree, sub, namespaces):
    if _TEXT_TAIL_RE.search(sub):
        return True
    try:
        res = tree.xpath(sub, namespaces=namespaces)
    except etree.XPathError:
        return False
    if not isinstance(res, list):
        return True
    return any(not isinstance(item, etree._Element) for item in res)


def _json_tag(el):
    qn = etree.QName(el)
    if el.prefix:
        return "%s:%s" % (el.prefix, qn.localname)
    return qn.localname


def render_json(result, first=False, compact=False):
    import json
    elements = [item for item in result if isinstance(item, etree._Element)
                and isinstance(item.tag, str)]
    if first:
        elements = elements[:1]
    data = [{_json_tag(el): normalize_text("".join(el.xpath("text()")))} for el in elements]
    return json.dumps(data, indent=0 if compact else 2, ensure_ascii=False) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(prog="xjq", description="Apply XPath to XML from stdin.")
    ap.add_argument("query", metavar="QUERY", help="XPath expression")
    ap.add_argument("infile", metavar="INFILE", nargs="?", help="input file (defaults to stdin)")
    ap.add_argument("extra", nargs="*", help=argparse.SUPPRESS)
    ap.add_argument("-f", "--first", action="store_true", help="return only first result")
    ap.add_argument("-c", "--compact", action="store_true", help="compact XML output")
    ap.add_argument("--css", action="store_true", help="interpret QUERY as a CSS selector")
    ap.add_argument("-t", "--text", action="store_true", help="extract direct text of matched elements")
    ap.add_argument("--text-all", action="store_true", help="extract all descendant text of matched elements")
    ap.add_argument("-j", "--json", action="store_true", help="export matched elements as JSON")
    try:
        args = ap.parse_intermixed_args(argv)
    except TypeError:  # pragma: no cover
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

    if args.infile is not None:
        try:
            with open(args.infile, "rb") as fh:
                data = fh.read()
        except (OSError, IOError) as exc:
            return _err("Cannot read file %r: %s" % (args.infile, exc.strerror or exc))
        try:
            data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            return _err("Cannot decode file %r as UTF-8: %s" % (args.infile, exc))
        if data.startswith(b"\xef\xbb\xbf"):
            data = data[3:]
    else:
        data = sys.stdin.buffer.read()
    try:
        tree = try_parse_json(data)
        if tree is None:
            tree = parse_xml(data)
    except ValueError as exc:
        return _err(str(exc))

    try:
        result = tree.xpath(query, namespaces=_namespaces(tree))
    except etree.XPathError as exc:
        if args.css:
            return _err("Invalid CSS selector %r: %s" % (args.query, exc))
        return _err("Invalid xpath expression %r: %s" % (args.query, exc))

    union_parts = [] if args.css else split_union(query)
    is_union = len(union_parts) > 1
    if is_union and text_mode is not None:
        ns = _namespaces(tree)
        if any(subpath_extracts_text(tree, sub, ns) for sub in union_parts):
            text_mode = None

    if (is_union and text_mode == "all" and isinstance(result, list)
            and any(isinstance(item, etree._Element) for item in result)):
        items = result[:1] if args.first else result
        pieces = []
        for item in items:
            if isinstance(item, etree._Element):
                text = normalize_text("".join(item.xpath("descendant::text()")))
            elif isinstance(item, tuple):
                text = normalize_text(item[1])
            else:
                text = normalize_text(item)
            if text:
                pieces.append(text)
        joined = normalize_text(" ".join(pieces))
        if joined:
            sys.stdout.write(joined + "\n")
        return 0

    result = extract_text(result, text_mode)

    if (args.json and not args.css and text_mode is None and isinstance(result, list)
            and (not result or any(isinstance(item, etree._Element) for item in result))):
        sys.stdout.write(render_json(result, first=args.first, compact=args.compact))
        return 0

    out = render(result, first=args.first, compact=args.compact)
    if out:
        sys.stdout.write(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
